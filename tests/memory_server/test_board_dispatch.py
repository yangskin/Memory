from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from servers.memory_server import memory_board as board
from servers.memory_server.memory_config import load_config
from servers.memory_server.memory_board import (
    claim_pending_board_posts,
    mark_board_post_pending,
    mark_board_post_sync_failed,
)
from servers.memory_server.server import _dispatch_tool
from servers.memory_server import server_dispatch as dispatch_module


def test_board_post_query_reply_resolve_flow(repo: Path) -> None:
    config = load_config(repo)

    post = _dispatch_tool(
        config,
        "memory_write",
        {
            "operation": "board",
            "action": "post",
            "post_type": "question",
            "content_markdown": "请确认网络接口修改影响",
            "task_id": "network",
        },
    )
    assert post["ok"] is True
    root = post["post"]
    assert root["post_type"] == "question"
    assert root["status"] == "open"
    assert root["thread_id"] == root["post_id"]

    reply = _dispatch_tool(
        config,
        "memory_write",
        {
            "operation": "board",
            "action": "reply",
            "thread_id": root["thread_id"],
            "reply_to": root["post_id"],
            "content_markdown": "已检查，影响在复制排序阶段。",
            "task_id": "network",
        },
    )
    assert reply["ok"] is True
    assert reply["post"]["post_type"] == "reply"
    assert reply["post"]["thread_id"] == root["thread_id"]

    unresolved = _dispatch_tool(
        config,
        "memory_read",
        {
            "operation": "board",
            "action": "query",
            "filter": "unresolved",
            "task_id": "network",
            "max_items": 20,
        },
    )
    assert unresolved["ok"] is True
    ids = {item["post_id"] for item in unresolved["items"]}
    assert root["post_id"] in ids
    assert reply["post"]["post_id"] in ids

    resolved = _dispatch_tool(
        config,
        "memory_write",
        {
            "operation": "board",
            "action": "resolve",
            "post_id": root["post_id"],
        },
    )
    assert resolved["ok"] is True
    assert resolved["post"]["status"] == "resolved"

    resolved_list = _dispatch_tool(
        config,
        "memory_read",
        {
            "operation": "board",
            "action": "query",
            "status": "resolved",
            "thread_id": root["thread_id"],
            "max_items": 20,
        },
    )
    assert resolved_list["ok"] is True
    assert any(item["post_id"] == root["post_id"] for item in resolved_list["items"])


def test_dedicated_board_tools_reuse_board_read_write_flow(repo: Path) -> None:
    config = load_config(repo)

    posted = _dispatch_tool(
        config,
        "memory_board_write",
        {
            "action": "post",
            "post_type": "request",
            "content": "验证专用留言板工具",
            "task_id": "board-discovery",
        },
    )
    assert posted["ok"] is True

    queried = _dispatch_tool(
        config,
        "memory_board_read",
        {"filter": "unresolved", "task_id": "board-discovery", "max_items": 20},
    )
    assert queried["ok"] is True
    assert any(item["post_id"] == posted["post"]["post_id"] for item in queried["items"])


def test_board_post_type_validation(repo: Path) -> None:
    config = load_config(repo)
    result = _dispatch_tool(
        config,
        "memory_write",
        {
            "operation": "board",
            "action": "post",
            "post_type": "decision",
            "content_markdown": "不允许的类型",
        },
    )
    assert result["ok"] is False
    assert result["error"] == "invalid_input"


def test_board_write_is_local_first_even_when_remote_available(repo: Path, monkeypatch) -> None:
    config = load_config(repo)
    monkeypatch.setattr(dispatch_module, "_schedule_board_sync", lambda _config: None)

    result = _dispatch_tool(
        config,
        "memory_write",
        {
            "operation": "board",
            "action": "post",
            "post_type": "question",
            "content_markdown": "远端优先",
        },
    )
    assert result["ok"] is True
    assert result["post"]["post_id"]
    assert result["board_sync"]["queued"] is True
    assert result["board_sync"]["non_blocking"] is True


def test_board_post_normalizes_blank_optional_values_for_remote(repo: Path, monkeypatch) -> None:
    config = load_config(repo)
    captured = {}
    monkeypatch.setattr(dispatch_module, "_schedule_board_sync", lambda _config: None)

    def fake_remote(_config, payload):
        captured.update(payload)
        return {
            "ok": True,
            "remote": {
                "post": {
                    "post_id": "remote-blank",
                    "thread_id": "remote-blank",
                    "post_type": "note",
                    "status": "open",
                }
            },
            "http_status": 200,
        }

    monkeypatch.setattr(dispatch_module, "remote_board_post", fake_remote)
    result = _dispatch_tool(
        config,
        "memory_write",
        {
            "operation": "board",
            "action": "post",
            "post_type": "note",
            "content_markdown": "空 UUID 应按未填写处理",
            "thread_id": "",
            "task_id": "",
        },
    )

    assert result["ok"] is True
    sync = dispatch_module._sync_pending_board_posts(config)
    assert sync["synced"] == 1
    assert captured["thread_id"] is None
    assert captured["task_id"] is None
    assert captured["references_json"] == []
    assert captured["author_agent_id"] == "unknown-agent"
    assert captured["author_agent_instance_id"]
    assert captured["runtime_node_id"]
    assert captured["source_node_name"]
    assert captured["workspace_id"].startswith("sha256:")
    assert captured["agent_session_id"]
    assert captured["transport_id"] == "memory-mcp"


def test_board_falls_back_to_local_when_remote_fails(repo: Path, monkeypatch) -> None:
    config = load_config(repo)
    monkeypatch.setattr(dispatch_module, "_schedule_board_sync", lambda _config: None)

    monkeypatch.setattr(
        dispatch_module,
        "remote_board_post",
        lambda _config, _payload: {
            "ok": False,
            "error": "remote_unavailable",
            "message": "remote_unavailable",
            "http_status": 0,
        },
    )

    result = _dispatch_tool(
        config,
        "memory_write",
        {
            "operation": "board",
            "action": "post",
            "post_type": "note",
            "content_markdown": "远端失败本地兜底",
        },
    )
    assert result["ok"] is True
    assert result["post"]["post_type"] == "note"
    assert result["board_sync"]["queued"] is True
    assert result["board_sync"]["non_blocking"] is True
    assert result["post"]["remote_sync"] == "pending"


def test_board_claim_is_atomic_and_failure_is_backed_off(repo: Path, monkeypatch) -> None:
    config = load_config(repo)
    monkeypatch.setattr(dispatch_module, "_schedule_board_sync", lambda _config: None)
    posted = _dispatch_tool(
        config,
        "memory_write",
        {"operation": "board", "action": "post", "post_type": "note", "content_markdown": "claim once"},
    )
    post_id = posted["post"]["post_id"]

    assert [item["post_id"] for item in claim_pending_board_posts(config)] == [post_id]
    assert claim_pending_board_posts(config) == []

    mark_board_post_sync_failed(config, post_id, "http_429", retry_after_seconds=30)
    assert claim_pending_board_posts(config) == []
    local = dispatch_module.board_query(config, max_items=20)["items"][0]
    assert local["remote_sync"] == "pending"
    assert local["remote_sync_attempts"] == 1
    assert local["remote_sync_last_error"] == "http_429"
    assert local["remote_sync_next_retry_at"]


@pytest.mark.parametrize("claim,state_key,claimed_key,retry_key", [
    (board.claim_pending_board_posts, "remote_sync", "remote_sync_claimed_at", "remote_sync_next_retry_at"),
    (board.claim_pending_board_resolves, "remote_resolve_sync", "remote_resolve_claimed_at", "remote_resolve_next_retry_at"),
])
def test_claim_reuses_expired_lease_and_preserves_historical_fields(
    repo, monkeypatch, claim, state_key, claimed_key, retry_key
):
    config = load_config(repo)
    project = board._project_id(config)
    now = "2026-09-15T12:00:00+00:00"

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz):
            assert tz == timezone.utc
            return cls.fromisoformat(now)

    monkeypatch.setattr(board, "datetime", FixedClock)
    rows = [
        {"project_id": "other", "post_id": "other", state_key: "pending"},
        {"project_id": project, "post_id": "recent", state_key: "syncing", claimed_key: "2026-09-15T11:59:01Z"},
        {"project_id": project, "post_id": "retry", state_key: "pending", retry_key: "2026-09-15T12:00:01Z"},
        {"project_id": project, "post_id": "at-ttl", state_key: "syncing", claimed_key: "2026-09-15T11:59:00Z"},
        {"project_id": project, "post_id": "legacy", state_key: "pending", "unknown_field": 42},
    ]
    path = board._board_path(config)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    expected = [dict(row, **{state_key: "syncing", claimed_key: now, "remote_sync_updated_at": now})
                for row in rows[-2:]]
    assert claim(config, max_items=1) == expected[:1]
    assert claim(config) == expected[1:]
    assert claim(config) == []
    assert [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] == rows[:3] + expected


def test_board_sync_schedule_is_single_flight_per_repo(repo: Path, monkeypatch) -> None:
    config = load_config(repo)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def blocking_sync(_config, *, max_items):
        calls.append(max_items)
        started.set()
        release.wait(timeout=2)
        return {"attempted": 0, "synced": 0}

    monkeypatch.setattr(dispatch_module, "_sync_pending_board_posts", blocking_sync)
    dispatch_module._schedule_board_sync(config)
    assert started.wait(timeout=1)
    dispatch_module._schedule_board_sync(config)
    assert calls == [20]
    release.set()


def test_board_query_retries_pending_local_post_to_remote(repo: Path, monkeypatch) -> None:
    config = load_config(repo)
    calls = {"post": 0}
    monkeypatch.setattr(dispatch_module, "_schedule_board_sync", lambda _config: None)

    def fake_remote_post(_config, payload):
        calls["post"] += 1
        return {
            "ok": True,
            "remote": {
                "post": {
                    "post_id": payload["post_id"],
                    "thread_id": payload["post_id"],
                    "post_type": payload["post_type"],
                    "content": payload["content"],
                    "status": "open",
                    "created_at": "2026-08-05T00:00:00+00:00",
                }
            },
            "http_status": 200,
        }

    monkeypatch.setattr(dispatch_module, "remote_board_post", fake_remote_post)
    local_post_id = {"value": ""}

    def fake_remote_query(_config, _payload):
        return {
            "ok": True,
            "remote": {
                "filter": "unresolved",
                "total": 1,
                "items": [{
                    "post_id": local_post_id["value"],
                    "thread_id": local_post_id["value"],
                    "post_type": "question",
                    "content": "需要远端补传",
                    "status": "open",
                    "created_at": "2026-08-05T00:00:00+00:00",
                }],
            },
            "http_status": 200,
        }

    monkeypatch.setattr(dispatch_module, "remote_board_query", fake_remote_query)

    fallback = _dispatch_tool(
        config,
        "memory_write",
        {
            "operation": "board",
            "action": "post",
            "post_type": "question",
            "content_markdown": "需要远端补传",
            "task_id": "sync-task",
        },
    )
    assert fallback["board_sync"]["queued"] is True
    local_post_id["value"] = fallback["post"]["post_id"]

    sync = dispatch_module._sync_pending_board_posts(config)
    assert sync["synced"] == 1

    queried = _dispatch_tool(
        config,
        "memory_read",
        {
            "operation": "board",
            "action": "query",
            "filter": "unresolved",
            "task_id": "sync-task",
        },
    )
    assert queried["ok"] is True
    assert [item["post_id"] for item in queried["items"]] == [local_post_id["value"]]


def test_board_query_merges_pending_local_when_retry_still_fails(repo: Path, monkeypatch) -> None:
    config = load_config(repo)
    monkeypatch.setattr(dispatch_module, "_schedule_board_sync", lambda _config: None)
    monkeypatch.setattr(
        dispatch_module,
        "remote_board_post",
        lambda _config, _payload: {"ok": False, "error": "remote_unavailable", "http_status": 0},
    )

    fallback = _dispatch_tool(
        config,
        "memory_write",
        {
            "operation": "board",
            "action": "post",
            "post_type": "warning",
            "content_markdown": "远端未恢复也必须可见",
            "task_id": "merge-task",
        },
    )
    local_id = fallback["post"]["post_id"]

    monkeypatch.setattr(
        dispatch_module,
        "remote_board_query",
        lambda _config, _payload: {
            "ok": True,
            "remote": {"filter": "unresolved", "total": 0, "items": []},
            "http_status": 200,
        },
    )
    queried = _dispatch_tool(
        config,
        "memory_read",
        {
            "operation": "board",
            "action": "query",
            "filter": "unresolved",
            "task_id": "merge-task",
        },
    )
    assert queried["ok"] is True
    assert any(item["post_id"] == local_id for item in queried["items"])


def test_task_context_injects_open_board_items_by_default(repo: Path) -> None:
    config = load_config(repo)
    _dispatch_tool(
        config,
        "memory_write",
        {
            "operation": "board",
            "action": "post",
            "post_type": "question",
            "content_markdown": "当前任务有一个待确认问题",
            "task_id": "network",
        },
    )

    ctx = _dispatch_tool(
        config,
        "memory_read",
        {
            "operation": "task_context",
            "task_id": "network",
            "user": "alice",
            "agent_id": "pytest",
            "user_goal": "继续 network 任务",
            "board_max_items": 5,
            "board_max_tokens": 500,
        },
    )
    assert ctx["ok"] is True
    assert "open_board_items" in ctx
    assert any(item["task_id"] == "network" for item in ctx["open_board_items"])
    if isinstance(ctx.get("task_brief"), dict) and ctx["task_brief"].get("ok"):
        assert "open_board_items" in ctx["task_brief"]


@pytest.mark.parametrize("mark, state_key, prefix", [
    (board.mark_board_post_sync_failed, "remote_sync", "remote_sync"),
    (board.mark_board_resolve_sync_failed, "remote_resolve_sync", "remote_resolve"),
])
def test_failed_board_sync_preserves_stored_retry_schedule(repo, monkeypatch, mark, state_key, prefix):
    config = load_config(repo)
    path = board._board_path(config)
    timestamp = "2026-09-15T12:00:00+00:00"

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            assert tz == timezone.utc
            return cls.fromisoformat(timestamp)

    monkeypatch.setattr(board, "datetime", Clock)
    row = {"post_id": "legacy", "extra": 7}
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    assert mark(config, "  legacy ", "") is None
    row.update({
        state_key: "pending", f"{prefix}_attempts": 1, f"{prefix}_last_error": "remote_sync_failed",
        f"{prefix}_next_retry_at": "2026-09-15T12:00:02+00:00", "remote_sync_updated_at": timestamp,
    })
    assert json.loads(path.read_text(encoding="utf-8")) == row
    assert mark(config, "legacy", "x" * 1001, retry_after_seconds=-2) is None
    row.update({
        f"{prefix}_attempts": 2, f"{prefix}_last_error": "x" * 1000,
        f"{prefix}_next_retry_at": "2026-09-15T12:00:01+00:00",
    })
    assert json.loads(path.read_text(encoding="utf-8")) == row
    assert mark(config, "missing", "busy")["error"] == "not_found"
