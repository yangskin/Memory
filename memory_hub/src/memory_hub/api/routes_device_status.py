"""设备状态独立模块：每台设备每个通道一行覆盖更新，不使用 Board 留言板。

状态只是 advisory 可见性信息：不表示设备在线，不承载任务生命周期，也不作为执行授权。
发布方身份由 Token 决定；同一凭据下的设备名数量有上限，表大小只随凭据与设备数增长。
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import aliased
from sqlalchemy.exc import IntegrityError

from memory_hub.api.dependencies import assert_project, effective_user_id, enforce_rate_limit as _enforce_rate_limit, require_principal
from memory_hub.auth.permissions import Principal, author_auth_id
from memory_hub.db.models import DeviceStatus
from memory_hub.domain.timestamps import with_timezone as _aware
from memory_hub.services.secret_scan import contains_secret

router = APIRouter()

# 已知的状态通道；未知通道一律拒绝，避免任意凭据无界创建新通道。
DEVICE_STATUS_CHANNELS = ("hub-health", "codex-execution")
# 旧的手工共享凭据可能被多台设备共用，上限留足余量；过期很久的行由 worker 清理，不长期占名额。
MAX_DEVICES_PER_CREDENTIAL = 64
STALE_RETENTION = timedelta(days=7)
MAX_READ_ITEMS = 20
MAX_CONTENT_CHARS = 65536
_DEVICE_NAME = r"^[^\W_][\w.:-]{0,95}$"


def purge_stale_device_status(session, *, now: datetime | None = None, batch: int = 500) -> int:
    """删除过期超过保留期的状态行（设备改名、换凭据或停用后遗留），保持表只随在用设备增长。"""
    cutoff = (now or datetime.now(UTC)) - STALE_RETENTION
    victims = list(session.execute(
        select(DeviceStatus.project_id, DeviceStatus.channel, DeviceStatus.author_auth_id, DeviceStatus.device_name)
        .where(DeviceStatus.expires_at < cutoff).limit(max(1, batch))))
    for key in victims:
        session.delete(session.get(DeviceStatus, tuple(key)))
    if victims:
        session.commit()
    return len(victims)


class DeviceStatusWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_name: str = Field(pattern=_DEVICE_NAME)
    content: str = Field(min_length=1, max_length=MAX_CONTENT_CHARS)
    ttl_seconds: int = Field(default=300, ge=30, le=3600)


def _assert_channel(channel: str) -> None:
    if channel not in DEVICE_STATUS_CHANNELS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown device status channel")


def _item(row: DeviceStatus) -> dict[str, object]:
    return {
        "project_id": row.project_id,
        "channel": row.channel,
        "device_name": row.device_name,
        "author_user_id": row.author_user_id,
        "author_auth_id": row.author_auth_id,
        "content": row.content,
        "updated_at": _aware(row.updated_at).isoformat(),
        "expires_at": _aware(row.expires_at).isoformat(),
    }


def _apply(row: DeviceStatus, payload: DeviceStatusWrite, user_id: str, now: datetime) -> None:
    row.author_user_id = user_id
    row.content = payload.content
    row.updated_at = now
    row.expires_at = now + timedelta(seconds=payload.ttl_seconds)


@router.post("/v1/projects/{project_id}/device-status/{channel}")
def put_device_status(project_id: str, channel: str, payload: DeviceStatusWrite, request: Request,
                      principal: Principal = Depends(require_principal("events:write"))) -> dict[str, object]:
    """覆盖写入本凭据下该设备在该通道的唯一状态行；重复发送天然幂等。"""
    assert_project(principal, project_id)
    _assert_channel(channel)
    if contains_secret(payload.content):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "device status appears to include secret material")
    _enforce_rate_limit(request, principal, "device_status_write", 60)
    author = author_auth_id(project_id, principal.token_id)
    user_id = effective_user_id(request, principal)
    key = (project_id, channel, author, payload.device_name)
    factory = request.app.state.session_factory
    with factory() as session:
        for attempt in (0, 1):
            now = datetime.now(UTC)
            row = session.get(DeviceStatus, key)
            if row is None:
                known = session.scalar(select(func.count()).select_from(DeviceStatus).where(
                    DeviceStatus.project_id == project_id, DeviceStatus.channel == channel,
                    DeviceStatus.author_auth_id == author, DeviceStatus.expires_at >= now - STALE_RETENTION))
                if known >= MAX_DEVICES_PER_CREDENTIAL:
                    raise HTTPException(status.HTTP_409_CONFLICT, "too many devices for this credential")
                row = DeviceStatus(project_id=project_id, channel=channel, author_auth_id=author,
                                   device_name=payload.device_name)
                session.add(row)
            _apply(row, payload, user_id, now)
            try:
                session.commit()
            except IntegrityError:
                # 同一行被并发首次写入：回滚后按已存在行覆盖一次。
                session.rollback()
                if attempt:
                    raise HTTPException(status.HTTP_409_CONFLICT, "device status write conflict") from None
                continue
            return {"ok": True, "status": _item(row)}
    raise HTTPException(status.HTTP_409_CONFLICT, "device status write conflict")


@router.get("/v1/projects/{project_id}/device-status")
def list_device_status(project_id: str, request: Request, channel: str = Query(...),
                       device_name: str | None = Query(None),
                       principal: Principal = Depends(require_principal("context:read"))) -> dict[str, object]:
    """返回该通道的状态行（含已过期行，由调用方判定新鲜度）；同名设备多行即身份冲突。"""
    assert_project(principal, project_id)
    _assert_channel(channel)
    if device_name is not None and not re.fullmatch(_DEVICE_NAME, device_name):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid device name")
    _enforce_rate_limit(request, principal, "device_status_read", 120)
    query = select(DeviceStatus).where(DeviceStatus.project_id == project_id, DeviceStatus.channel == channel)
    if device_name is not None:
        query = query.where(DeviceStatus.device_name == device_name)
    query = query.order_by(DeviceStatus.updated_at.desc(), DeviceStatus.device_name).limit(MAX_READ_ITEMS)
    with request.app.state.session_factory() as session:
        return {"ok": True, "items": [_item(row) for row in session.scalars(query)]}


# 监控仅投影设备自己发布的摘要。旧的共享状态接口保留原始消息和时间排序。
_PLATFORMS = ("codex", "harness", "codebuddy", "workbuddy")
_SERVICE_STATES = ("running", "stopped", "starting", "stale", "backoff", "needs_attention", "error")
_PLATFORM_STATES = ("idle", "checking", "ready", "executing", "waiting", "approval", "recovering")
_REASONS = frozenset("""
    windows_registered_core_package_identity_missing codex_local_approval_required codex_preflight_blocked
    codex_not_logged_in publisher_not_trusted python_dependency_missing test_preflight_error
    codebuddy_waiting_registration codebuddy_waiting_confirmation codebuddy_waiting_idle codebuddy_retry_pending
    codebuddy_not_sent codebuddy_delivery_stalled codebuddy_delivery_unknown
    workbuddy_waiting_claim workbuddy_waiting_registration workbuddy_focus_failed
    harness_verification_required harness_update_incomplete harness_readiness_unavailable
    harness_session_binding_unavailable harness_assignment_changed harness_mcp_patch_invalid
    harness_mcp_unavailable harness_mcp_tools_missing harness_model_probe_unsupported
    harness_model_override_unsupported harness_model_provider_unverified harness_model_auth_failed
    harness_model_route_unavailable harness_model_route_changed harness_model_rate_limited
    harness_model_timeout harness_model_connection_failed harness_model_response_invalid harness_model_probe_busy
    harness_desktop_starting harness_desktop_occupied harness_desktop_start_failed harness_desktop_not_ready
    harness_desktop_profile_required harness_gateway_unavailable harness_gateway_starting
    harness_desktop_identity_unconfirmed harness_sandbox_probe_timeout harness_sandbox_probe_failed
    harness_workspace_unavailable harness_desktop_extension_missing
""".split())


def _stamp(value: object) -> datetime | None:
    if isinstance(value, str) and len(value) <= 48:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                return parsed.astimezone(UTC)
        except (OverflowError, ValueError):
            pass
    return None


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


def _monitor_item(row: DeviceStatus, current: int, now: datetime) -> dict:
    received = _aware(row.updated_at)
    result = {"device_name": row.device_name, "updated_at": received.isoformat(), "freshness": "unknown"}
    if current > 1:
        return {**result, "freshness": "conflict"}
    if not current or not -60 <= (now - received).total_seconds() <= 180:
        return {**result, "freshness": "stale"}
    try:
        data = json.loads(row.content)
    except (ValueError, RecursionError):
        return result
    if (not isinstance(data, dict) or data.get("device") != row.device_name
            or not isinstance(data.get("protocol"), str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9][A-Za-z0-9_-]*)*\.hub-health/1", data["protocol"])
            or not isinstance(data.get("services"), dict)):
        return result
    observed = _stamp(data.get("observed_at"))
    if observed is None or not -60 <= (now - observed).total_seconds() <= 180:
        return {**result, "freshness": "stale"}
    result.update(freshness="fresh", services={}, platforms={})
    for role in ("bridge", "receiver", "replies", "watchdog"):
        service = data["services"].get(role)
        if not isinstance(service, dict):
            continue
        state = service.get("state")
        result["services"][role] = state if state in _SERVICE_STATES else "unknown"
        if state != "running":
            continue  # 停止的进程不能沿用上一轮任务、重试或投递状态。
        if role == "replies" and isinstance(service.get("deliveries"), dict):
            result["deliveries"] = {k: _count(service["deliveries"].get(k))
                                    for k in ("pending", "waiting", "attention", "delivered")}
        if role != "receiver":
            continue
        legacy = data.get("receiver") if isinstance(data.get("receiver"), dict) else {}
        result["last_poll_at"] = _stamp(service.get("last_poll_at") or legacy.get("last_poll_at"))
        # 仅返回执行占用、阻塞单数及采样时间。匹配清单的摘要和原始执行证据不进入共享页。
        capacity = legacy.get("capacity")
        if isinstance(capacity, dict):
            checked = _stamp(capacity.get("checked_at"))
            count = _count(capacity.get("blocked_count"))
            poll = result["last_poll_at"]
            occupied = capacity.get("state")
            if (checked and poll and count is not None and -60 <= (now - checked).total_seconds() <= 180
                    and -60 <= (now - poll).total_seconds() <= 180 and occupied in ("free", "busy", "unknown")
                    and service.get("runtime_signature") and service["runtime_signature"] == data.get("disk_signature")):
                if occupied == "free" and (legacy.get("state") != "idle" or legacy.get("workspace_state") != "ready"
                                           or capacity.get("reason") != ""):
                    occupied = "unknown"
                result["capacity"] = {"state": occupied, "blocked_count": count, "checked_at": checked}
        platforms = service.get("platforms", {})
        for name in _PLATFORMS:
            item = platforms.get(name) if isinstance(platforms, dict) else None
            if not isinstance(item, dict):
                if "platforms" in service:
                    continue
                # 旧接收器只发布阻塞码和复检时间，不推断任何平台具备接单能力。
                reason = legacy.get(name + "_execution_blocker")
                if not reason and not (isinstance(legacy.get("executors"), list) and name in legacy["executors"]):
                    continue
                item = {"state": "waiting" if reason else "unknown", "reason": reason,
                        "retry_at": legacy.get(name + "_retry_at")}
            reason, task_id = item.get("reason"), item.get("task_id")
            result["platforms"][name] = {
                "state": item.get("state") if item.get("state") in _PLATFORM_STATES else "unknown",
                "reason": reason if isinstance(reason, str) and reason in _REASONS else ("unknown" if reason else None),
                "retry_at": _stamp(item.get("retry_at")), "checked_at": _stamp(item.get("checked_at")),
                "failures": _count(item.get("failures")), "queued": _count(item.get("queued")),
                "task_id": task_id if isinstance(task_id, str) and re.fullmatch(r"[\w.:-]{1,128}", task_id) else None,
            }
    return result


def _monitor_page(session, project_id: str, now: datetime, cursor: str | None, limit: int) -> dict:
    # 条目时间会被轮询持续覆盖，按设备名做稳定的键集分页。多凭据同名不合并状态。
    name = DeviceStatus.device_name
    valid = DeviceStatus.expires_at > now
    scope = (DeviceStatus.project_id == project_id, DeviceStatus.channel == "hub-health",
             DeviceStatus.expires_at >= now - STALE_RETENTION)
    # 只对本页设备装载消息和处理同名记录，避免将整个项目的大字段带进窗口排序。
    names = select(name).where(*scope).distinct().order_by(name)
    if cursor:
        names = names.where(name > cursor)
    ranked = select(
        DeviceStatus,
        func.count().filter(valid).over(partition_by=name).label("current_count"),
        func.row_number().over(partition_by=name, order_by=(
            valid.desc(), DeviceStatus.updated_at.desc(), DeviceStatus.author_auth_id)).label("position"),
    ).where(*scope, name.in_(names.limit(limit + 1)))
    page = ranked.subquery()
    rows = session.execute(select(aliased(DeviceStatus, page), page.c.current_count)
                           .where(page.c.position == 1).order_by(page.c.device_name).limit(limit + 1)).all()
    items = [_monitor_item(row, current, now) for row, current in rows[:limit]]
    return {"view": "monitor", "generated_at": now.isoformat(), "items": items,
            "next_cursor": items[-1]["device_name"] if len(rows) > limit else None}


@router.get("/v1/shared-device-status")
def shared_device_status(request: Request,
                         view: Literal["monitor"] | None = None,
                         cursor: str | None = Query(None, pattern=_DEVICE_NAME, max_length=96),
                         limit: int = Query(MAX_READ_ITEMS, ge=1, le=MAX_READ_ITEMS),
                         principal: Principal = Depends(require_principal("context:read"))) -> dict[str, object]:
    """项目只取自 Token。默认保留原有有效快照列表，监控分页另含过期提示。"""
    _enforce_rate_limit(request, principal, "device_status_read", 120)
    now = datetime.now(UTC)
    if view == "monitor":
        with request.app.state.session_factory() as session:
            return _monitor_page(session, principal.project_id, now, cursor, limit)
    query = (select(DeviceStatus)
             .where(DeviceStatus.project_id == principal.project_id, DeviceStatus.expires_at > now)
             .order_by(DeviceStatus.updated_at.desc(), DeviceStatus.device_name)
             .limit(MAX_READ_ITEMS))
    with request.app.state.session_factory() as session:
        return {"project_id": principal.project_id, "generated_at": now.isoformat(),
                "items": [_item(row) for row in session.scalars(query)]}
