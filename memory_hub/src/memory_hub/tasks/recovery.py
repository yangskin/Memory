"""蜂群阻塞治理。命令及受理凭据留在 TaskCommand，公开事件不含答复正文或凭据。

总控只能发出待核对的请求。执行端仍通过现有 Task Graph 领取、续办和提交。
批次运行依据现有总单、签发身份、登记和服务快照核对，暂停或结束立即撤回权限。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from memory_hub.auth.permissions import Principal, author_auth_id
from memory_hub.db.models import AccessToken, BoardPost, DeviceStatus, Task, TaskCommand, TaskEvent, TokenDevice
from memory_hub.domain.tasks import TaskCommandError, invalid, parse_command
from memory_hub.domain.timestamps import utc_now, with_timezone
from memory_hub.services.secret_scan import contains_secret
from memory_hub.tasks.queries import current_attempt

RESERVED = "hub-recovery:"
CONTROL = RESERVED + "control:"
MODE = RESERVED + "mode:"
PENDING = {"pending", "waiting"}
ACTIONS = {"recover", "interrupt", "diagnose", "cancel"}
WINDOW = timedelta(seconds=180)
MAX_RESULTS = 256


def _require(ok, code="recovery_forbidden", status=403):
    if not ok:
        raise TaskCommandError(status, code, code)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _request(raw):
    action = raw.get("action")
    _require(isinstance(action, str) and action in ACTIONS | {"activate", "pause", "ack"}, "invalid_action", 422)
    required = {"action", "request_id"}
    rid = raw.get("request_id")
    if not isinstance(rid, str) or not re.fullmatch(r"[^\W_][\w.:-]{0,95}", rid):
        raise invalid("request_id", "expected a stable request id")
    if action == "ack":
        required.update({"status", "reason", "stopped", "released"})
        _require(
            isinstance(raw.get("status"), str)
            and raw["status"] in {"confirmed", "waiting", "refused", "failed", "resumed"},
            "invalid_status",
            422,
        )
        _require(
            isinstance(raw.get("reason"), str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{0,128}", raw["reason"]),
            "invalid_reason",
            422,
        )
        _require(
            all(type(raw.get(k)) in (bool, type(None)) for k in ("stopped", "released"))
            and (not raw.get("released") or raw.get("stopped")),
            "invalid_receipt",
            422,
        )
    else:
        required.add("parent_id")
        _require(
            isinstance(raw.get("parent_id"), str) and re.fullmatch(r"swarm_[0-9a-f]{32}", raw["parent_id"]),
            "invalid_parent",
            422,
        )
        if action in ACTIONS:
            required.update({"task_id", "expected_assignment_epoch", "expected_version", "automatic"})
            _require(
                isinstance(raw.get("task_id"), str)
                and re.fullmatch(r"[^\W_][\w.:-]{0,95}", raw["task_id"])
                and raw["task_id"] != raw["parent_id"],
                "invalid_task_id",
                422,
            )
            _require(
                all(
                    type(raw.get(k)) is int and 0 < raw[k] < 2**31
                    for k in ("expected_assignment_epoch", "expected_version")
                ),
                "invalid_version",
                422,
            )
            _require(
                type(raw.get("automatic")) is bool and (not raw["automatic"] or action in {"diagnose", "recover"}),
                "invalid_automatic",
                422,
            )
            if "answer" in raw:
                required.add("answer")
                _require(
                    action == "recover"
                    and not raw["automatic"]
                    and isinstance(raw["answer"], str)
                    and 0 < len(raw["answer"].strip())
                    and len(raw["answer"]) <= 2048
                    and not re.search(r"[\x00\ud800-\udfff]", raw["answer"])
                    and not contains_secret(raw["answer"]),
                    "invalid_answer",
                    422,
                )
    _require(set(raw) == required, "invalid_fields", 422)


def _attestations(session, task, *types):
    """原始请求的签发凭据摘要仅从已接受命令取，不能用同名设备替代。"""
    return dict(
        session.execute(
            select(TaskEvent.event_type, TaskCommand.result_json["_auth"].as_string())
            .join(
                TaskCommand,
                (TaskEvent.project_id == TaskCommand.project_id) & (TaskEvent.command_id == TaskCommand.command_id),
            )
            .where(
                TaskEvent.project_id == task.project_id,
                TaskEvent.task_id == task.task_id,
                TaskEvent.event_type.in_(types),
                TaskEvent.assignment_epoch.in_([0, task.assignment_epoch]),
            )
            .order_by(TaskEvent.task_seq)
        ).all()
    )


def _bindings(session, project, device, now, *, bound_before=None):
    rows = session.execute(
        select(AccessToken.token_id, AccessToken.user_id, AccessToken.scopes, TokenDevice.bound_at)
        .join(TokenDevice, TokenDevice.token_id == AccessToken.token_id)
        .where(
            TokenDevice.project_id == project,
            AccessToken.project_id == project,
            TokenDevice.device_name == device,
            AccessToken.revoked_at.is_(None),
            (AccessToken.expires_at.is_(None) | (AccessToken.expires_at > now)),
        )
    )
    return {
        author_auth_id(project, token): user
        for token, user, scopes, bound in rows
        if (bound_before is None or with_timezone(bound) <= with_timezone(bound_before))
        and "events:write" in scopes
        and "identity:delegate" not in scopes
    }


def _namespace(protocol, family):
    """与设备状态路由使用相同的命名空间语法，协议族和版本必须完全一致。"""
    if not isinstance(protocol, str):
        return None
    namespace, _, suffix = protocol.rpartition(".")
    if suffix != family or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9][A-Za-z0-9_-]*)*", namespace):
        return None
    return namespace


def _registrations(session, project, device, now, *, bound_before=None):
    bindings = _bindings(session, project, device, now, bound_before=bound_before)
    rows = session.scalars(
        select(BoardPost).where(
            BoardPost.project_id == project,
            BoardPost.source_node_name == device,
            BoardPost.status == "open",
            BoardPost.post_type == "note",
            BoardPost.author_agent_id == "hub-device",
            BoardPost.expires_at.is_(None) | (BoardPost.expires_at > now),
        )
    )
    registered = set()
    for row in rows:
        if bindings.get(row.author_auth_id) != row.author_user_id:
            continue
        try:
            item = json.loads(row.content)
        except (TypeError, ValueError, RecursionError):
            continue
        if (
            isinstance(item, dict)
            and item.get("device") == device
            and (namespace := _namespace(item.get("protocol"), "hub-device/1"))
            and isinstance(item.get("enrollment_id"), str)
            and item["enrollment_id"]
            and isinstance(item.get("capabilities"), list)
        ):
            registered.add(
                (
                    row.author_auth_id,
                    row.author_user_id,
                    item["enrollment_id"],
                    "coordinator" in item["capabilities"],
                    namespace,
                )
            )
    return registered


def _bridge(session, parent, device, auth, now):
    row = session.get(DeviceStatus, (parent.project_id, "hub-health", auth, device))
    if not row or with_timezone(row.expires_at) <= now or now - with_timezone(row.updated_at) > WINDOW:
        return False
    try:
        data = json.loads(row.content)
        bridge = data["services"]["bridge"]
        namespace = _namespace(data["protocol"], "hub-health/1")
        return (
            namespace is not None
            and _namespace(json.loads(parent.objective)["protocol"], "swarm/1") == namespace
            and data["device"] == device
            and bridge["state"] == "running"
            and isinstance(data.get("disk_signature"), str)
            and data["disk_signature"]
            and bridge.get("runtime_signature") == data["disk_signature"]
            and -60 <= (now - datetime.fromisoformat(data["observed_at"])).total_seconds() <= 180
            and (auth, row.author_user_id, data["enrollment_id"], True, namespace)
            in _registrations(session, parent.project_id, device, now)
        )
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
        return False


def _parent_owner(session, parent, device, auth):
    try:
        data = json.loads(parent.objective)
        children = data["children"]
        valid = (
            _namespace(data["protocol"], "swarm/1") is not None
            and type(data.get("recovery")) is int
            and data["recovery"] == 1
            and re.fullmatch(r"[0-9a-f]{64}", data["plan_hash"])
            and isinstance(children, dict)
            and 1 <= len(children) <= 32
            and all(re.fullmatch(r"hubqa_[0-9a-f]{32}", child) for child in children.values())
        )
    except (KeyError, TypeError, ValueError, RecursionError):
        valid = False
    authors = _attestations(session, parent, "TaskCreated", "TaskAssigned", "TaskClaimed")
    attempt = current_attempt(session, parent)
    return bool(
        valid
        and attempt
        and parent.assignment_epoch == 1
        and attempt.assignee == device
        and attempt.assigned_by == device + "-dispatch"
        and len(authors) == 3
        and set(authors.values()) == {auth}
    )


def _eligible(parent):
    # 独立验收退回时任务会再次 active，旧调度授权不得随之恢复。
    return parent.state == "active" and parent.version == 3


def _current_mode(session, parent):
    return session.scalar(
        select(TaskCommand)
        .where(
            TaskCommand.project_id == parent.project_id,
            TaskCommand.task_id == parent.task_id,
            TaskCommand.command_id.startswith(MODE),
        )
        .order_by(TaskCommand.created_at.desc(), TaskCommand.command_id.desc())
        .limit(1)
    )


def _running(session, parent, device, auth, now, *, generation=None):
    if not parent or not _eligible(parent) or not _parent_owner(session, parent, device, auth):
        return False
    mode = _current_mode(session, parent)
    return bool(
        mode
        and mode.result_json["action"] == "activate"
        and now - with_timezone(mode.created_at) <= WINDOW
        and (generation is None or mode.result_json["generation"] == generation)
        and _bridge(session, parent, device, auth, now)
    )


def _target_auth(session, task, device, now, *, native=False):
    # 新任务固化领取凭据；旧任务只允许唯一、仍有效的同设备登记收取恢复请求。
    worker = _attestations(session, task, "TaskClaimed").get("TaskClaimed")
    if worker:
        return worker
    attempt = current_attempt(session, task)
    _require(attempt and attempt.assignee == device, "assignment_forbidden")
    authors = {r[0] for r in _registrations(session, task.project_id, device, now, bound_before=attempt.updated_at)}
    if native and not authors:
        # 原有 Task Graph 客户端可以不装后台服务。只有绑定唯一且早于领取，才允许原地收尾。
        authors = set(_bindings(session, task.project_id, device, now, bound_before=attempt.updated_at))
    _require(len(authors) == 1, "worker_identity_unknown", 409)
    return authors.pop()


def _for_task(session, task):
    return session.scalars(
        select(TaskCommand)
        .where(
            TaskCommand.project_id == task.project_id,
            TaskCommand.task_id == task.task_id,
            TaskCommand.command_id.startswith(CONTROL),
            TaskCommand.result_json["epoch"].as_integer() == task.assignment_epoch,
        )
        .order_by(TaskCommand.created_at.desc())
    )


def _resume_id(item):
    return str(uuid5(NAMESPACE_URL, "hub.task-recovery/1:resume:" + item["request_id"]))


def _resumed(session, task, item):
    if item["action"] != "recover" or task.version <= item["version"]:
        return False
    command = session.get(TaskCommand, (task.project_id, _resume_id(item)))
    return bool(
        command
        and command.task_id == task.task_id
        and command.result_json.get("action") == "resume"
        and command.result_json.get("version") == item["version"] + 1
        and command.result_json.get("_auth") == item["_worker"]
    )


def _valid(session, row, task, now, cache=None):
    item = row.result_json
    if task.assignment_epoch != item["epoch"]:
        return False
    if item["action"] == "cancel":
        return task.state == "cancelled" and task.version == item["version"] + 1
    # 正式续办成功后必须允许补确认，避免回执丢失触发二次执行。
    if _resumed(session, task, item):
        return True
    if task.version != item["version"] or task.state != item["_state"]:
        return False
    key = (item["parent_id"], item["_generation"])
    if cache is not None and key in cache:
        return cache[key]
    parent = session.get(Task, (task.project_id, item["parent_id"]))
    valid = _running(session, parent, row.actor, item["_owner"], now, generation=item["_generation"])
    if cache is not None:
        cache[key] = valid
    return valid


def authorize_command(session, task, command, device, auth, now):
    """普通命令不能绕过阻塞治理。旧单只能按可唯一核验的原身份处理。"""
    if task.state != "blocked" or command.action not in {"cancel", "reassign", "resume", "decline", "report"}:
        return
    attempt = current_attempt(session, task)
    _require(attempt)
    if command.action in {"cancel", "reassign"}:
        authors = _attestations(session, task, "TaskAssigned", "TaskReassigned")
        # 旧轮次拒绝后再次 assign 也会递增 epoch，不能按轮次推断签发事件。
        owner = authors.get("TaskReassigned") or authors.get("TaskAssigned")
        _require(
            attempt.assigned_by in {device, device + "-dispatch"}
            and (
                owner == auth
                if owner
                else set(_bindings(session, task.project_id, device, now, bound_before=attempt.created_at)) == {auth}
            ),
            "publisher_required",
        )
        return
    _require(
        device == attempt.assignee and auth == _target_auth(session, task, device, now, native=True), "assignment_forbidden"
    )
    if command.action == "resume":
        for row in _for_task(session, task):
            item = row.result_json
            if item["action"] == "recover" and command.command_id == _resume_id(item):
                _locked(session, task.project_id, item["parent_id"])
                _require(item["status"] in PENDING and _valid(session, row, task, utc_now()), "recovery_expired", 409)
                return


def _public(item, controller, *, worker=False):
    # 只取服务端签发记录的原始设备名，不能由请求正文、受派设备或回执覆盖。
    result = {k: v for k, v in item.items() if not k.startswith("_") and (worker or k != "answer")}
    result["controller"] = controller
    return result


def _event(session, task, actor, kind, command_id, payload, now):
    task.last_task_seq += 1
    task.last_activity_at = now
    session.add(
        TaskEvent(
            project_id=task.project_id,
            task_id=task.task_id,
            task_seq=task.last_task_seq,
            command_id=command_id,
            event_type=kind,
            actor_id=actor,
            task_version=task.version,
            assignment_epoch=task.assignment_epoch,
            occurred_at=now,
            payload_json=payload,
        )
    )


def _ack(session, task, row, raw, principal, auth, now):
    item = row.result_json
    _require(item["device"] == principal.device_name and item["_worker"] == auth)
    receipt = {k: raw[k] for k in ("status", "reason", "stopped", "released")}
    if all(item[k] == v for k, v in receipt.items()):
        return {"ok": True, "item": _public(item, row.actor)}
    _require(item["status"] in PENDING, "receipt_conflict", 409)
    _require(_valid(session, row, task, now), "recovery_expired", 409)
    if receipt["status"] == "confirmed" and item["action"] == "recover":
        raise TaskCommandError(409, "resume_not_confirmed", "recovery requires a verified resume receipt")
    if receipt["status"] == "resumed":
        _require(_resumed(session, task, item), "resume_not_confirmed", 409)
    if receipt["status"] == "confirmed" and item["action"] in {"cancel", "interrupt"}:
        _require(receipt["stopped"] is True, "stop_not_confirmed", 409)
    row.result_json = {**item, **receipt}
    _event(
        session,
        task,
        principal.device_name,
        "TaskRecoveryAcknowledged",
        RESERVED + "ack:" + raw["request_id"] + ":" + str(task.last_task_seq + 1),
        {"request_id": item["request_id"], "action": item["action"], **receipt},
        now,
    )
    return {"ok": True, "item": _public(row.result_json, row.actor)}


def _make_control(session, task, raw, principal, auth, mode, now):
    _require(task.assignment_epoch == raw["expected_assignment_epoch"], "assignment_epoch_conflict", 409)
    _require(task.version == raw["expected_version"], "version_conflict", 409)
    action = raw["action"]
    attempt = current_attempt(session, task)
    _require(attempt, "invalid_attempt_state", 409)
    # 已经远程取消，但尚未收到停止回执时，用户仍可点名中断原轮次。
    history = list(_for_task(session, task))
    undo_pending = (
        action == "interrupt"
        and task.state == "cancelled"
        and any(
            row.result_json["action"] == "cancel"
            and row.result_json["status"] in PENDING
            and _valid(session, row, task, now)
            for row in history
        )
    )
    _require(undo_pending or (task.state == "blocked" and attempt.status == "active"), "invalid_task_state", 409)
    if raw["automatic"] and action == "recover":
        _require(_attestations(session, task, "TaskBlocked").get("TaskBlocked"), "legacy_task", 409)
        _require(
            not any(r.result_json["automatic"] and r.result_json["action"] == action for r in history),
            "recovery_already_attempted",
            409,
        )
    for row in history:
        item = row.result_json
        if item["status"] not in PENDING or item["version"] != task.version:
            continue
        if (item["action"] == action or "diagnose" not in {item["action"], action}) and _valid(session, row, task, now):
            raise TaskCommandError(409, "recovery_in_progress", "another controller has already requested this operation")
    item = dict(
        request_id=raw["request_id"],
        action=action,
        parent_id=raw["parent_id"],
        task_id=task.task_id,
        version=task.version,
        epoch=task.assignment_epoch,
        device=attempt.assignee,
        automatic=raw["automatic"],
        status="pending",
        reason="",
        stopped=None,
        released=None,
        _owner=auth,
        _worker=_target_auth(session, task, attempt.assignee, now),
        _state=task.state,
        _generation=mode.result_json["generation"],
    )
    if "answer" in raw:
        item["answer"] = raw["answer"]
    actor = principal.device_name + "-dispatch"
    _event(
        session,
        task,
        actor,
        "TaskRecoveryRequested",
        CONTROL + item["request_id"],
        {k: item[k] for k in ("request_id", "action", "parent_id", "automatic", "version", "epoch")},
        now,
    )
    if action == "cancel":
        # 复用任务取消转换，同一事务落取消事件与待停止回执，不修改执行端收据。
        from memory_hub.tasks.commands import _apply

        cid = RESERVED + "cancel:" + item["request_id"]
        command = parse_command(
            dict(
                action="cancel",
                command_id=cid,
                task_id=task.task_id,
                expected_version=task.version,
                expected_assignment_epoch=task.assignment_epoch,
                reason="蜂群主控确认取消阻塞单",
            )
        )
        payload = _apply(session, task, command, actor, now)
        _event(session, task, actor, "TaskCancelled", cid, payload, now)
    return item


def _locked(session, project, task_id):
    task = session.scalar(
        select(Task)
        .where(Task.project_id == project, Task.task_id == task_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    _require(task, "task_not_found", 404)
    return task


def _submit(session, principal, raw):
    project, device = principal.project_id, principal.device_name
    auth = author_auth_id(project, principal.token_id)
    rid, action = raw["request_id"], raw["action"]
    if action == "ack":
        row = session.get(TaskCommand, (project, CONTROL + rid))
        _require(row, "request_not_found", 404)
        task = _locked(session, project, row.task_id)
        session.refresh(row)
        return _ack(session, task, row, raw, principal, auth, utc_now())

    # 与原单 resume 一致，先串行核对原单，再核对总单。两个控制方同时处理时只允许首份请求。
    if action in ACTIONS:
        task = _locked(session, project, raw["task_id"])
        _require(
            task.state in {"blocked", "cancelled"} or session.get(TaskCommand, (project, CONTROL + rid)),
            "invalid_task_state",
            409,
        )
    parent = _locked(session, project, raw["parent_id"])
    _require(_parent_owner(session, parent, device, auth))
    cid = (CONTROL if action in ACTIONS else MODE) + rid
    digest = _digest([auth, raw])
    prior = session.get(TaskCommand, (project, cid))
    if prior:
        _require(prior.request_hash == digest and prior.actor == device, "request_id_conflict", 409)
        return {"ok": True, **({"item": _public(prior.result_json, prior.actor)} if action in ACTIONS else {})}

    now = utc_now()
    mode = _current_mode(session, parent)
    if action in ACTIONS:
        _require(_running(session, parent, device, auth, now), "coordinator_inactive", 409)
        item = _make_control(session, task, raw, principal, auth, mode, now)
    else:
        task = parent
        if action == "activate":
            _require(_eligible(parent) and _bridge(session, parent, device, auth, now), "coordinator_inactive", 409)
        continued = (
            mode and mode.result_json["action"] == action == "activate" and now - with_timezone(mode.created_at) <= WINDOW
        )
        generation = mode.result_json["generation"] if continued else rid
        item = {"action": action, "generation": generation}
        if not continued:
            _event(session, parent, device, "SwarmRecoveryMode", cid, {"action": action}, now)
    session.add(
        TaskCommand(
            project_id=project,
            task_id=task.task_id,
            actor=device,
            command_id=cid,
            created_at=now,
            request_hash=digest,
            result_json=item,
        )
    )
    return {"ok": True, **({"item": _public(item, device)} if action in ACTIONS else {})}


def request_control(session: Session, principal: Principal, raw: dict):
    _request(raw)
    try:
        result = _submit(session, principal, raw)
        session.commit()
        return result
    except IntegrityError:
        session.rollback()
        raise TaskCommandError(409, "request_id_conflict", "request id already used") from None


def list_controls(session: Session, principal: Principal, *, inbox: bool, parent_id: str | None):
    _require(inbox != bool(parent_id), "invalid_query", 422)
    project, device = principal.project_id, principal.device_name
    auth = author_auth_id(project, principal.token_id)
    data = TaskCommand.result_json
    query = (
        select(TaskCommand, Task)
        .join(Task, (TaskCommand.project_id == Task.project_id) & (TaskCommand.task_id == Task.task_id))
        .where(TaskCommand.project_id == project, TaskCommand.command_id.startswith(CONTROL))
    )
    if inbox:
        query = query.where(
            data["device"].as_string() == device,
            data["_worker"].as_string() == auth,
            data["status"].as_string().in_(PENDING),
        )
    else:
        parent = session.get(Task, (project, parent_id))
        _require(parent and _parent_owner(session, parent, device, auth))
        query = query.where(data["parent_id"].as_string() == parent_id, data["_owner"].as_string() == auth)
    cache, items, now = {}, [], utc_now()
    rows = session.execute(query.order_by(TaskCommand.created_at.desc()).limit(MAX_RESULTS + 1)).all()
    for row, task in rows[:MAX_RESULTS]:
        item = row.result_json
        if item["status"] in PENDING and not _valid(session, row, task, now, cache):
            if inbox:
                continue
            item = {**item, "status": "refused", "reason": "recovery_expired"}
        items.append(_public(item, row.actor, worker=inbox))
    return {"ok": True, "items": items[::-1], "truncated": len(rows) > MAX_RESULTS}
