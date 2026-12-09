from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import HTTPException
import pytest

from memory_hub.api import routes_board, routes_device_status
from memory_hub.auth.rate_limit import RateLimitDecision


@pytest.mark.parametrize(("route", "category", "limit"), [
    (routes_board, "board_read", 120),
    (routes_device_status, "device_status_write", 60),
])
@pytest.mark.parametrize(("allowed", "seconds", "header"), [
    (True, 3.5, None), (False, 0, "1"), (False, 2, "2"), (False, 2.01, "3"),
])
def test_route_rate_limit_forwards_bucket_and_rounds_retry(route, category, limit, allowed, seconds, header):
    check = Mock(return_value=RateLimitDecision(allowed, seconds))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(rate_limiter=SimpleNamespace(check=check))))
    principal = SimpleNamespace(token_id="test-id")
    if allowed:
        assert route._enforce_rate_limit(request, principal, category, limit) is None
    else:
        with pytest.raises(HTTPException) as denied:
            route._enforce_rate_limit(request, principal, category, limit)
        assert (denied.value.status_code, denied.value.detail) == (429, "rate limit exceeded")
        assert denied.value.headers == {"Retry-After": header}
    check.assert_called_once_with("test-id", category, limit)
