import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from memory_hub.api.main import create_app
from memory_hub.auth.tokens import create_token
from memory_hub.db.models import DeviceEnrollment


@pytest.mark.skipif(not os.getenv("MEMORY_HUB_DATABASE_URL"), reason="requires PostgreSQL")
def test_open_and_invited_enrollment_compete_for_one_project_slot(seed_token):
    app = create_app()
    project = "quota-" + uuid4().hex
    app.state.settings = replace(app.state.settings, open_enrollment_projects=(project,))
    invite = seed_token(app, project_id=project, scopes=["devices:enroll"])
    now = datetime.now(UTC)
    with app.state.session_factory() as session:
        for _ in range(49):
            session.add(DeviceEnrollment(enrollment_id=uuid4().hex, project_id=project, device_name="TEST-PC",
                                         token_id=uuid4().hex, token_secret_hash="a" * 64, poll_secret_hash="b" * 64,
                                         status="pending", created_at=now, expires_at=now + timedelta(minutes=30)))
        session.commit()
    gate = Barrier(2, timeout=15)

    def enroll(mode):
        token_id, _, secret_hash = create_token()
        payload = dict(enrollment_id=uuid4().hex, device_name="TEST-PC", token_id=token_id,
                       token_secret_hash=secret_hash, poll_secret_hash="b" * 64)
        headers = {"Authorization": "Bearer " + invite} if mode == "auto" else {}
        url = f"/v1/projects/{project}/device-enrollments/{mode}"
        with TestClient(app) as client:
            gate.wait()
            result = client.post(url, json=payload, headers=headers)
            replay = client.post(url, json=payload, headers=headers)
        assert (replay.status_code, replay.json()) == (result.status_code, result.json())
        return result

    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(enroll, ("open", "auto")))
    assert sorted(response.status_code for response in responses) == [200, 429]
    assert next(response for response in responses if response.status_code == 429).json() == {
        "detail": "project enrollment quota exceeded"
    }
