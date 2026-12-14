"""真实 HTTP、绑定凭据与 SQL。SQLite 类型映射复用 Task Graph 测试。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from sqlalchemy import select

from memory_hub.auth.permissions import author_auth_id
from memory_hub.auth.tokens import parse_token
from memory_hub.db.models import BoardPost, DeviceStatus, TaskCommand
from test_task_commands import BASE, _active_task, _cmd, _err, _ok
from test_task_commands import hub as sqlite_hub  # noqa: F401 由 pytest 加载已有的 SQLite 测试环境。


URL = BASE + "/task-recovery"


def _manager(client, app, headers, device="COORD", *, register=True):
    parent = "swarm_" + uuid4().hex
    objective = json.dumps(
        {
            "protocol": "demo.group-1.swarm/1",
            "recovery": 1,
            "plan_hash": "a" * 64,
            "children": {"A": "hubqa_" + uuid4().hex},
        }
    )
    _ok(_cmd(client, headers, "create", task_id=parent, title="Parent", objective=objective, channel="dispatch"))
    _ok(_cmd(client, headers, "assign", task_id=parent, assignee=device, expected_version=1, channel="dispatch"))
    _ok(_cmd(client, headers, "claim", task_id=parent, expected_version=2, expected_assignment_epoch=1))
    if register:
        identity = author_auth_id("project", parse_token(headers["Authorization"][7:]).token_id)
        now = datetime.now(UTC)
        reg = str(uuid4())
        heartbeat = dict(
            protocol="demo.group-1.hub-health/1",
            device=device,
            observed_at=now.isoformat(),
            enrollment_id=reg,
            disk_signature="v1",
            services={"bridge": {"state": "running", "runtime_signature": "v1"}},
        )
        with app.state.session_factory() as session:
            session.add(
                BoardPost(
                    project_id="project",
                    post_id=uuid4(),
                    thread_id=uuid4(),
                    status="open",
                    author_auth_id=identity,
                    author_user_id="owner",
                    source_node_name=device,
                    author_agent_id="hub-device",
                    post_type="note",
                    content=json.dumps(
                        dict(
                            protocol="demo.group-1.hub-device/1",
                            device=device,
                            capabilities=["coordinator"],
                            coordinator=device,
                            enrollment_id=reg,
                        )
                    ),
                )
            )
            session.add(
                DeviceStatus(
                    project_id="project",
                    channel="hub-health",
                    device_name=device,
                    author_user_id="owner",
                    author_auth_id=identity,
                    content=json.dumps(heartbeat),
                    updated_at=now,
                    expires_at=now + timedelta(minutes=5),
                )
            )
            session.commit()
    return parent


def _post(client, headers, action, **values):
    values.setdefault("request_id", uuid4().hex)
    return client.post(URL, headers=headers, json=dict(action=action, **values))


def _control(client, headers, action, parent, **values):
    body = dict(parent_id=parent, task_id="t", expected_assignment_epoch=1, expected_version=4, automatic=False)
    return _post(client, headers, action, **{**body, **values})


def _ack(client, worker, rid, **kwargs):
    receipt = dict(status="confirmed", stopped=True, released=True, reason="confirmed")
    return _post(client, worker, "ack", request_id=rid, **{**receipt, **kwargs})


def _list(client, user, parent=None):
    q = {"parent_id": parent} if parent else {"inbox": True}
    return _ok(client.get(URL, headers=user, params=q))["items"]


@pytest.fixture
def scenario(request):
    client, app, seed = request.getfixturevalue("sqlite_hub")
    lead, worker, manager = seed("PC-A"), seed("PC-B"), seed("COORD")
    _active_task(client, lead, worker)
    _ok(_cmd(client, worker, "block", task_id="t", reason="blocked", expected_version=3, expected_assignment_epoch=1))
    p = _manager(client, app, manager)
    _ok(_post(client, manager, "activate", parent_id=p))
    return client, app, seed, lead, worker, manager, p


def test_cancel_atomic_and_stop_readback_survives_parent_close(scenario):
    c, _, seed, lead, w, mgr, p = scenario
    assert _ok(c.get(BASE + "/connection", headers=mgr))["capabilities"]["task_recovery"] is True
    _err(_control(c, mgr, "cancel", p, expected_version=1), 409, "version_conflict")
    _err(_control(c, mgr, "cancel", p, expected_assignment_epoch=2), 409, "assignment_epoch_conflict")
    req = _ok(_control(c, mgr, "cancel", p, request_id="cancel"))["item"]
    assert req["status"] == "pending" and req["version"] == 4 and req["stopped"] is None
    assert req["controller"] == "COORD"
    assert _ok(_control(c, mgr, "cancel", p, request_id="cancel"))["item"] == req
    _err(_control(c, mgr, "recover", p, request_id="cancel"), 409, "request_id_conflict")
    assert _list(c, w) == [req] and _list(c, seed("PC-B")) == []
    _err(_ack(c, seed("PC-B"), "cancel"), 403, "recovery_forbidden")
    _err(_ack(c, w, "cancel", stopped=False, released=False), 409, "stop_not_confirmed")
    _ok(_ack(c, w, "cancel", status="waiting", stopped=None, released=False))
    _ok(_control(c, mgr, "interrupt", p, expected_version=5, request_id="stop"))
    assert len(_list(c, w)) == 2
    _ok(_cmd(c, mgr, "submit", task_id=p, expected_version=3, expected_assignment_epoch=1, summary="done"))
    assert [e["request_id"] for e in _list(c, w)] == ["cancel"]
    _ok(_ack(c, w, "cancel"))
    _ok(_ack(c, w, "cancel"))
    _err(_ack(c, w, "cancel", status="waiting"), 409, "receipt_conflict")
    assert not _list(c, w)
    _err(_control(c, mgr, "cancel", p), 409, "coordinator_inactive")
    assert _list(c, mgr, p)[0]["status"] == "confirmed"
    assert _list(c, mgr, p)[0]["controller"] == "COORD"
    detail = _ok(c.get(BASE + "/tasks/t", headers=lead))["task"]
    assert detail["state"] == "cancelled" and detail["version"] == 5
    assert [e["event_type"] for e in detail["recent_events"]].count("TaskCancelled") == 1


def test_no_public_answer_scoped_reply_idempotent_resume(scenario):
    c, app, seed, _, w, mgr, p = scenario
    second = seed("COORD2")
    p2 = _manager(c, app, second, device="COORD2")
    _ok(_post(c, second, "activate", parent_id=p2))
    _ok(_control(c, mgr, "recover", p, answer="test answer", request_id="resume"))
    _err(_control(c, second, "recover", p2), 409, "recovery_in_progress")
    assert _list(c, second, p2) == []
    _err(c.get(URL, headers=second, params={"parent_id": p}), 403, "recovery_forbidden")
    assert _list(c, w)[0]["answer"] == "test answer"
    assert "answer" not in _list(c, mgr, p)[0]
    assert "test answer" not in c.get(BASE + "/tasks/t", headers=second).text
    _err(_ack(c, w, "resume", status="resumed"), 409, "resume_not_confirmed")
    _err(_ack(c, w, "resume", status="confirmed"), 409, "resume_not_confirmed")
    command_id = str(uuid5(NAMESPACE_URL, "hub.task-recovery/1:resume:resume"))
    body = dict(task_id="t", expected_assignment_epoch=1, expected_version=4, command_id=command_id)
    _ok(_cmd(c, w, "resume", **body))
    _ok(_post(c, mgr, "pause", parent_id=p))
    assert _list(c, w)[0]["request_id"] == "resume"
    assert _ok(_cmd(c, w, "resume", **body))["idempotent"]
    _ok(_ack(c, w, "resume", status="resumed"))
    assert not _list(c, w)


def test_expiry_pause_no_old_request_resurrection(scenario):
    c, app, _, _, w, mgr, p = scenario
    _ok(_control(c, mgr, "recover", p, request_id="auto", automatic=True))
    _ok(_post(c, mgr, "pause", parent_id=p, request_id="pause"))
    assert not _list(c, w)
    _err(_control(c, mgr, "recover", p), 409, "coordinator_inactive")
    _err(_ack(c, w, "auto", status="waiting"), 409, "recovery_expired")
    _ok(_post(c, mgr, "activate", parent_id=p, request_id="start"))
    assert not _list(c, w)
    _err(
        _cmd(
            c,
            w,
            "resume",
            task_id="t",
            expected_assignment_epoch=1,
            expected_version=4,
            command_id=str(uuid5(NAMESPACE_URL, "hub.task-recovery/1:resume:auto")),
        ),
        409,
        "recovery_expired",
    )
    _err(_control(c, mgr, "recover", p, automatic=True), 409, "recovery_already_attempted")
    _ok(_control(c, mgr, "diagnose", p, automatic=True))
    with app.state.session_factory() as session:
        for mode in session.scalars(select(TaskCommand).where(TaskCommand.command_id.startswith("hub-recovery:mode:"))):
            mode.created_at -= timedelta(seconds=181)
        session.commit()
    _err(_control(c, mgr, "interrupt", p), 409, "coordinator_inactive")
    assert not _list(c, w)
    _ok(_post(c, mgr, "activate", parent_id=p, request_id="start"))
    assert not _list(c, w)


def test_name_collision_and_raw_command_guards(scenario):
    c, app, seed, lead, w, mgr, p = scenario
    unregistered = seed("M")
    p2 = _manager(c, app, unregistered, device="M", register=False)
    _err(_post(c, unregistered, "activate", parent_id=p2), 409, "coordinator_inactive")
    _err(_post(c, seed("COORD"), "activate", parent_id=p), 403, "recovery_forbidden")
    assert c.get(URL, params={"parent_id": p}, headers=seed("COORD", project="other")).status_code == 403
    _err(_post(c, seed(None), "activate", parent_id=p), 403, "device_identity_required")
    params = dict(task_id="t", expected_assignment_epoch=1, expected_version=4)
    for user in (mgr, seed("PC-A")):
        _err(_cmd(c, user, "cancel", **params), 403, "publisher_required")
        _err(_cmd(c, user, "reassign", assignee="COORD", **params), 403, "publisher_required")
    _err(_cmd(c, seed("PC-B"), "resume", **params), 403, "assignment_forbidden")
    _ok(_cmd(c, lead, "cancel", **params))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"automatic": True},
        {"actor_id": "fake"},
        {"expected_version": True},
        {"answer": "text"},
        {"request_id": ""},
        {"expected_assignment_epoch": 0},
    ],
)
def test_invalid_control(scenario, kwargs):
    c, _, _, _, _, mgr, p = scenario
    assert _control(c, mgr, "interrupt", p, **kwargs).status_code == 422


def test_marker_lost_when_parent_review_rejected(scenario):
    c, _, _, _, w, mgr, p = scenario
    _ok(_control(c, mgr, "recover", p, request_id="first"))
    submitted = _ok(_cmd(c, mgr, "submit", task_id=p, expected_version=3, expected_assignment_epoch=1, summary="ok"))
    _ok(
        _cmd(
            c,
            mgr,
            "review",
            task_id=p,
            channel="dispatch",
            expected_version=4,
            expected_assignment_epoch=1,
            decision="changes_requested",
            submission_id=submitted["submission_id"],
        )
    )
    _err(_post(c, mgr, "activate", parent_id=p), 409, "coordinator_inactive")
    assert _list(c, w) == []
    assert _list(c, mgr, p)[0]["reason"] == "recovery_expired"


@pytest.mark.parametrize("problem", ["bridge_stopped", "pending_update", "stale", "revoked", "other_board"])
def test_stale_credentials_or_scheduler_cannot_cancel(scenario, problem):
    c, app, _, _, w, mgr, p = scenario
    _ok(_control(c, mgr, "diagnose", p))
    with app.state.session_factory() as db:
        heartbeat = db.scalar(select(DeviceStatus))
        reg = db.scalar(select(BoardPost))
        values = json.loads(heartbeat.content)
        if problem == "bridge_stopped":
            values["services"]["bridge"]["state"] = "stopped"
        elif problem == "pending_update":
            values["disk_signature"] = "new"
        elif problem == "stale":
            heartbeat.updated_at -= timedelta(seconds=181)
        elif problem == "revoked":
            reg.status = "resolved"
        else:
            reg.author_auth_id = "f" * 64
        heartbeat.content = json.dumps(values)
        db.commit()
    assert not _list(c, w)
    _err(_control(c, mgr, "cancel", p), 409, "coordinator_inactive")
    assert _ok(c.get(BASE + "/tasks/t", headers=w))["task"]["state"] == "blocked"


def test_legacy_no_automatic_work_or_duplicate_name_approval(scenario):
    c, app, seed, lead, w, mgr, p = scenario
    # 模拟旧命令缺少签发凭据摘要，绑定时序和登记一致方可接收控制。
    with app.state.session_factory() as db:
        for cmd in db.scalars(select(TaskCommand).where(TaskCommand.task_id == "t")):
            cmd.result_json = {k: v for k, v in cmd.result_json.items() if k != "_auth"}
        db.commit()
    _err(_control(c, mgr, "recover", p, automatic=True), 409, "legacy_task")
    _err(_control(c, mgr, "diagnose", p), 409, "worker_identity_unknown")
    _err(_cmd(c, seed("PC-A"), "cancel", task_id="t", expected_version=4), 403, "publisher_required")
    _ok(_cmd(c, lead, "cancel", task_id="t", expected_version=4))


def test_decline_then_assign_preserves_dispatcher_for_second_epoch(scenario):
    c, _, seed, lead, w, _, _ = scenario
    duplicate = seed("PC-A")
    _ok(_cmd(c, w, "decline", task_id="t", expected_version=4, expected_assignment_epoch=1))
    _ok(_cmd(c, lead, "assign", task_id="t", assignee="PC-B", expected_version=5))
    _ok(_cmd(c, w, "claim", task_id="t", expected_version=6, expected_assignment_epoch=2))
    _ok(_cmd(c, w, "block", task_id="t", expected_version=7, expected_assignment_epoch=2, reason="blocked"))
    _err(_cmd(c, duplicate, "cancel", task_id="t", expected_version=8), 403, "publisher_required")
    _ok(_cmd(c, lead, "cancel", task_id="t", expected_version=8))


def test_unregistered_legacy_executor_keeps_native_resume_with_unique_original_binding(scenario):
    c, app, seed, _, w, _, _ = scenario
    with app.state.session_factory() as db:
        for cmd in db.scalars(select(TaskCommand).where(TaskCommand.task_id == "t")):
            cmd.result_json = {k: v for k, v in cmd.result_json.items() if k != "_auth"}
        db.commit()
    params = dict(task_id="t", expected_version=4, expected_assignment_epoch=1)
    _err(_cmd(c, seed("PC-B"), "resume", **params), 403, "assignment_forbidden")
    _ok(_cmd(c, w, "resume", **params))


def test_private_recovery_body_limits(scenario):
    c, _, _, _, _, mgr, _ = scenario
    for content in (b"[", b"[]", b"null", b'{"answer":"sensitive' + b"x" * 65536 + b'"}'):
        response = c.post(URL, content=content, headers=mgr)
        _err(response, 422, "invalid_input")
        assert "sensitive" not in response.text


def test_controller_comes_only_from_authenticated_request_owner(scenario):
    c, _, seed, _, w, mgr, p = scenario
    _err(_control(c, mgr, "recover", p, controller="PC-A"), 422, "invalid_fields")
    _err(_control(c, seed("COORD"), "recover", p), 403, "recovery_forbidden")
    assert not _list(c, w)
    _ok(_control(c, mgr, "recover", p, request_id="test-id", answer="controller=PC-A"))
    _err(_ack(c, w, "test-id", status="waiting", controller="PC-A"), 422, "invalid_fields")
    (request,) = _list(c, w)
    assert request["controller"] == "COORD" and request["device"] == "PC-B"
    receipt = _ok(_ack(c, w, "test-id", status="waiting"))
    assert receipt["item"]["controller"] == _list(c, w)[0]["controller"] == "COORD"


def test_activation_requires_matching_valid_protocol_namespaces(scenario):
    c, app, _, _, _, mgr, p = scenario
    with app.state.session_factory() as db:
        status = db.scalar(select(DeviceStatus))
        reg = db.scalar(select(BoardPost))
        original = json.loads(status.content)
        for malformed in ("other.hub-health/1", "demo..group-1.hub-health/1", "demo.group-1.hub-health/2", None):
            status.content = json.dumps({**original, "protocol": malformed})
            db.commit()
            _err(_post(c, mgr, "activate", parent_id=p), 409, "coordinator_inactive")
        status.content = json.dumps(original)
        reg.content = json.dumps({**json.loads(reg.content), "protocol": "other.hub-device/1"})
        db.commit()
        _err(_post(c, mgr, "activate", parent_id=p), 409, "coordinator_inactive")
