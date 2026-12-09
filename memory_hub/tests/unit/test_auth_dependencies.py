from __future__ import annotations

from starlette.requests import Request

from memory_hub.api.dependencies import effective_user_id
from memory_hub.auth.permissions import Principal


def _request(user_id: str) -> Request:
    return Request({"type": "http", "headers": [(b"x-memory-user-id", user_id.encode("utf-8"))]})


def test_effective_user_id_ignores_header_without_delegation_scope() -> None:
    principal = Principal("token", "alice", "project", frozenset({"events:write", "context:read"}))

    assert effective_user_id(_request("bob"), principal) == "alice"


def test_effective_user_id_accepts_header_with_delegation_scope() -> None:
    principal = Principal("token", "deployment", "project", frozenset({"identity:delegate"}))

    assert effective_user_id(_request("bob"), principal) == "bob"


def test_authentication_updates_last_used_at_at_most_every_few_minutes() -> None:
    from datetime import UTC, datetime, timedelta

    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import JSON, create_engine, event
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from memory_hub.api.dependencies import LAST_USED_RESOLUTION, require_principal
    from memory_hub.auth.tokens import create_token
    from memory_hub.db.models import AccessToken, TokenDevice

    original = AccessToken.__table__.c.scopes.type
    AccessToken.__table__.c.scopes.type = JSON()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    try:
        AccessToken.__table__.create(engine)
        TokenDevice.__table__.create(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        token_id, raw, hashed = create_token()
        with factory() as session:
            session.add(AccessToken(token_id=token_id, token_secret_hash=hashed, token_prefix="t",
                                    user_id="alice", project_id="p", scopes=["context:read"]))
            session.commit()
        app = FastAPI()
        app.state.session_factory = factory

        @app.get("/probe")
        def probe(principal: Principal = Depends(require_principal("context:read"))) -> dict[str, str]:
            return {"user": principal.user_id}

        updates = []
        event.listen(engine, "before_cursor_execute",
                     lambda conn, cursor, statement, *args: updates.append(statement) if statement.startswith("UPDATE") else None)
        client = TestClient(app)
        headers = {"Authorization": "Bearer " + raw}
        for _ in range(20):
            assert client.get("/probe", headers=headers).json() == {"user": "alice"}
        # 20 次读请求只在第一次写入 last_used_at。
        assert len(updates) == 1
        with factory() as session:
            token = session.get(AccessToken, token_id)
            token.last_used_at = datetime.now(UTC) - LAST_USED_RESOLUTION - timedelta(seconds=1)
            session.commit()
        updates.clear()
        client.get("/probe", headers=headers)
        assert len(updates) == 1
    finally:
        engine.dispose()
        AccessToken.__table__.c.scopes.type = original

def test_project_scope_precedes_route_side_effects() -> None:
    import asyncio

    import pytest
    from fastapi import HTTPException
    from memory_hub.api import routes_board, routes_context, routes_device_status, routes_enrollment, routes_events, routes_tasks

    principal = Principal("token", "alice", "CaseSensitive", frozenset())
    request = _request("alice")
    target = "casesensitive"
    for handler, args in (
        (routes_board.device_identities, (target, request)),
        (routes_board.board_query, (target, None, request)),
        (routes_board.board_post, (target, None, request)),
        (routes_board.board_reply, (target, None, request)),
        (routes_board.board_resolve, (target, None, request)),
        (routes_device_status.list_device_status, (target, request)),
        (routes_device_status.put_device_status, (target, "hub-health", None, request)),
        (routes_events.batch_events, (target, None, request)),
        (routes_context.shared_context, (target, None, request)),
        (routes_context.context_usage, (target, request)),
        (routes_enrollment.auto_enroll, (target, None, request)),
        (routes_enrollment.bind_device, (target, None, request)),
        (routes_enrollment.connection, (target,)),
        (routes_tasks.tasks, (target, request)),
        (routes_tasks.task, (target, "task", request)),
        (routes_tasks.task_events, (target, request)),
        (routes_tasks.task_commands, (target, request)),
    ):
        with pytest.raises(HTTPException) as caught:
            result = handler(*args, principal=principal)
            if asyncio.iscoroutine(result):
                asyncio.run(result)
        assert (caught.value.status_code, caught.value.detail) == (403, "project access denied"), handler.__name__
