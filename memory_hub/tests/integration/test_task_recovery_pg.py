"""通过两个真实 HTTP 请求同时处理同一受派轮次。"""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from memory_hub.api.main import create_app
from memory_hub.auth.permissions import author_auth_id
from memory_hub.auth.tokens import parse_token
from memory_hub.db.models import BoardPost, DeviceStatus, TaskEvent
from test_task_commands_pg import _post, _seed


def register_controller(
    app, project, device, actor, *, registration_protocol="demo.hub-device/1", health_protocol="demo.hub-health/1"
):
    auth = author_auth_id(project, parse_token(actor["Authorization"][7:]).token_id)
    now = datetime.now(UTC)
    reg = str(uuid4())
    with app.state.session_factory() as db:
        db.add(
            BoardPost(
                project_id=project,
                post_id=uuid4(),
                thread_id=uuid4(),
                status="open",
                created_at=now,
                updated_at=now,
                author_auth_id=auth,
                author_user_id="task-user",
                source_node_name=device,
                author_agent_id="hub-device",
                post_type="note",
                content=json.dumps(
                    dict(
                        protocol=registration_protocol,
                        device=device,
                        coordinator=device,
                        capabilities=["coordinator"],
                        enrollment_id=reg,
                    )
                ),
            )
        )
        db.add(
            DeviceStatus(
                project_id=project,
                channel="hub-health",
                device_name=device,
                author_user_id="task-user",
                author_auth_id=auth,
                content=json.dumps(
                    dict(
                        protocol=health_protocol,
                        device=device,
                        observed_at=now.isoformat(),
                        disk_signature="v1",
                        enrollment_id=reg,
                        services={"bridge": {"state": "running", "runtime_signature": "v1"}},
                    )
                ),
                updated_at=now,
                expires_at=now + timedelta(minutes=5),
            )
        )
        db.commit()


@pytest.mark.skipif(not os.getenv("MEMORY_HUB_DATABASE_URL"), reason="requires PostgreSQL")
def test_swarm_cross_parent_requests_serialize():
    project = "p-recovery-" + uuid4().hex
    url = f"/v1/projects/{project}/task-recovery"
    app = create_app()
    c = TestClient(app)
    lead, w = _seed(app, project, "LEAD"), _seed(app, project, "WORKER")

    def post(user, action, task_id="work", **body):
        response = _post(c, project, user, action, task_id=task_id, **body)
        assert response.status_code == 200, response.text

    def activate(device):
        actor = _seed(app, project, device)
        parent = "swarm_" + uuid4().hex
        post(
            actor,
            "create",
            parent,
            title="swarm",
            channel="dispatch",
            objective=json.dumps(
                dict(protocol="demo.swarm/1", plan_hash="b" * 64, recovery=1, children={"a": "hubqa_" + uuid4().hex})
            ),
        )
        post(actor, "assign", parent, assignee=device, channel="dispatch", expected_version=1)
        post(actor, "claim", parent, expected_version=2, expected_assignment_epoch=1)
        register_controller(app, project, device, actor)
        response = c.post(url, headers=actor, json=dict(action="activate", parent_id=parent, request_id=uuid4().hex))
        assert response.status_code == 200, response.text
        return actor, parent

    post(lead, "create", title="test")
    post(lead, "assign", assignee="WORKER", expected_version=1)
    post(w, "claim", expected_version=2, expected_assignment_epoch=1)
    post(w, "block", expected_version=3, expected_assignment_epoch=1, reason="test")
    controllers = [activate("A"), activate("B")]
    barrier = Barrier(2)

    def issue(pair):
        controller, parent = pair
        barrier.wait(timeout=5)
        return c.post(
            url,
            headers=controller,
            json=dict(
                action="recover",
                automatic=True,
                task_id="work",
                parent_id=parent,
                request_id=uuid4().hex,
                expected_version=4,
                expected_assignment_epoch=1,
            ),
        )

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(issue, controllers))
    assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
    assert len(c.get(url, headers=w, params={"inbox": True}).json()["items"]) == 1
    with app.state.session_factory() as db:
        events = db.scalars(
            select(TaskEvent)
            .where(TaskEvent.project_id == project, TaskEvent.task_id == "work")
            .order_by(TaskEvent.task_seq)
        ).all()
        assert [e.task_seq for e in events] == [1, 2, 3, 4, 5]
        assert events[-1].event_type == "TaskRecoveryRequested" and events[-1].task_version == 4
