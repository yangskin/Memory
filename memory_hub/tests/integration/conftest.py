import pytest

from memory_hub.auth.tokens import create_token
from memory_hub.db.models import AccessToken


def _insert_token(app, *, user_id: str = "alice", scopes: list[str] | None = None, project_id: str = "project-a") -> str:
    token_id, raw_token, secret_hash = create_token()
    with app.state.session_factory() as session:
        session.add(
            AccessToken(
                token_id=token_id,
                token_secret_hash=secret_hash,
                token_prefix=raw_token[:20],
                user_id=user_id,
                project_id=project_id,
                scopes=scopes or ["events:write", "context:read"],
            )
        )
        session.commit()
    return raw_token


@pytest.fixture
def seed_token():
    return _insert_token
