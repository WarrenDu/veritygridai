import json
from hashlib import sha256
from math import ceil

from fastapi import HTTPException
from redis import Redis
from redis.exceptions import RedisError

from .credentials import Scope


_KEY_PREFIX = "veritygrid:rate-limit:v1"

# A single Redis operation covers both the quota decision and the window expiry.
_TAKE_REQUEST = """
local count = redis.call('GET', KEYS[1])
if not count then
    redis.call('SET', KEYS[1], 1, 'EX', ARGV[2])
    return 0
end
if tonumber(count) < tonumber(ARGV[1]) then
    redis.call('INCR', KEYS[1])
    return 0
end
return math.max(1, redis.call('PTTL', KEYS[1]))
"""


class _Window:
    def __init__(self, redis: Redis, limit: int, window_seconds: int) -> None:
        self.take_request = redis.register_script(_TAKE_REQUEST)
        self.limit = limit
        self.window_seconds = window_seconds

    def _take(self, key: str, detail: str) -> None:
        try:
            retry_ms = self.take_request(keys=[key], args=[self.limit, self.window_seconds])
        except RedisError as exc:
            raise HTTPException(503, "Rate limiting service unavailable") from exc
        if retry_ms:
            raise HTTPException(
                429, detail, headers={"Retry-After": str(ceil(retry_ms / 1000))}
            )


class RateLimiter(_Window):
    def check(self, organization_id: str, agent_id: str, scope: Scope) -> None:
        identity = json.dumps([organization_id, agent_id, scope], separators=(",", ":"))
        key = f"{_KEY_PREFIX}:{sha256(identity.encode()).hexdigest()}"
        self._take(key, "Agent request limit exceeded")


class LoginRateLimiter(_Window):
    """Separate quotas for starting and completing login. Never trust raw forwarding headers."""

    def check(self, peer: str, operation: str) -> None:
        key = f"veritygrid:oidc-quota:v1:{operation}:{sha256(peer.encode()).hexdigest()}"
        self._take(key, "Login request limit exceeded")
