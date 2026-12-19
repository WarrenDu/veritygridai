from concurrent.futures import ThreadPoolExecutor
from os import getenv
from time import monotonic, sleep
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from redis import Redis
from redis.exceptions import ConnectionError

from app.rate_limit import LoginRateLimiter, RateLimiter


def test_rate_limiter_rejects_requests_when_redis_is_unavailable():
    redis = Mock(spec=Redis)
    redis.register_script.return_value.side_effect = ConnectionError("offline")

    with pytest.raises(HTTPException) as error:
        RateLimiter(redis, 1, 60).check("test-org", "test-agent", "execute")

    assert error.value.status_code == 503
    assert error.value.detail == "Rate limiting service unavailable"


@pytest.mark.skipif(not getenv("VERITYGRID_TEST_REDIS_URL"), reason="Requires Redis")
def test_rate_limiter_shares_quota_across_clients_and_expires():
    organization_id = uuid4().hex
    with Redis.from_url(getenv("VERITYGRID_TEST_REDIS_URL")) as first, Redis.from_url(
        getenv("VERITYGRID_TEST_REDIS_URL")
    ) as second:
        limiters = [RateLimiter(first, 3, 2), RateLimiter(second, 3, 2)]

        def request(index):
            try:
                limiters[index % 2].check(organization_id, "same-agent", "execute")
            except HTTPException as error:
                assert error.status_code == 429
                assert 1 <= int(error.headers["Retry-After"]) <= 2
                return False
            return True

        with ThreadPoolExecutor(max_workers=8) as pool:
            assert sum(pool.map(request, range(12))) == 3

        limiters[0].check(organization_id, "second-agent", "execute")
        limiters[1].check(f"{organization_id}-other", "same-agent", "execute")
        deadline = monotonic() + 4
        while not request(0):
            assert monotonic() < deadline, "Quota did not reset after its window"
            sleep(0.05)


@pytest.mark.skipif(not getenv("VERITYGRID_TEST_REDIS_URL"), reason="Requires Redis")
def test_login_quota_shared_across_workers_and_separate_from_agent_quota():
    peer = uuid4().hex
    with Redis.from_url(getenv("VERITYGRID_TEST_REDIS_URL")) as redis:
        first = LoginRateLimiter(redis, 1, 60)
        second = LoginRateLimiter(redis, 1, 60)
        first.check(peer, "start")
        with pytest.raises(HTTPException) as error:
            second.check(peer, "start")
        assert error.value.status_code == 429
        assert 0 < int(error.value.headers["Retry-After"]) <= 60
        second.check(peer, "callback")
        second.check(peer + "-other", "start")
        RateLimiter(redis, 1, 60).check(peer, peer, "execute")
