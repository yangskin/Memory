from datetime import UTC, datetime, timedelta, timezone, tzinfo
from types import SimpleNamespace

import pytest

from memory_hub.api import routes_device_status, routes_enrollment


class FalseTimezone(tzinfo):
    def __bool__(self):
        return False

    def utcoffset(self, dt):
        return timedelta(hours=-4)

    def dst(self, dt):
        return timedelta(0)


@pytest.mark.parametrize(("zone", "text", "expiry"), [
    (None, "2024-02-29T12:34:56.123456+00:00", "expired"),
    (UTC, "2024-02-29T12:34:56.123456+00:00", "expired"),
    (timezone(timedelta(hours=-4)), "2024-02-29T12:34:56.123456-04:00", "pending"),
    (FalseTimezone(), "2024-02-29T12:34:56.123456+00:00", "expired"),
])
def test_device_time_views_preserve_offsets_and_expire_at_deadline(monkeypatch, zone, text, expiry):
    monkeypatch.setattr(routes_enrollment, "_now", lambda: datetime(2024, 2, 29, 12, 34, 56, 123456, UTC))
    value = datetime(2024, 2, 29, 12, 34, 56, 123456, zone)
    row = SimpleNamespace(project_id="project", channel="hub-health", device_name="DEVICE",
                          author_user_id="user", author_auth_id="auth", content="ready",
                          updated_at=value, expires_at=value, enrollment_id="id",
                          status="pending", poll_secret_hash="abcdef123456", source="binding", bound_at=value)
    status = routes_device_status._item(row)
    enrollment = routes_enrollment._view(row)
    assert status["updated_at"] == status["expires_at"] == text
    assert enrollment["expires_at"] == routes_enrollment._binding_view(row)["bound_at"] == text
    assert enrollment["status"] == expiry
