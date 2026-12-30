"""Dependency checks for routing traffic to an already started gateway."""

import asyncio

from redis import Redis
from sqlalchemy.engine import Engine


class Readiness:
    def __init__(self, engine: Engine, redis: Redis | None, *, timeout: float = 2.0):
        self.engine = engine
        self.redis = redis
        self.timeout = timeout
        self._pending: asyncio.Task[bool] | None = None
        self._deadline = 0.0

    def _check(self) -> bool:
        try:
            with self.engine.connect() as connection:
                if connection.exec_driver_sql("SELECT 1").scalar_one() != 1:
                    return False
            return self.redis is None or self.redis.ping() is True
        except Exception:
            # Driver exceptions may include connection details. Never serialize them.
            return False

    async def ready(self) -> bool:
        # The lifespan's event loop owns this task. Cancelling a wait cannot stop
        # synchronous driver I/O, so keep one outstanding probe even after timeout.
        loop = asyncio.get_running_loop()
        if self._pending is None or self._pending.done():
            self._deadline = loop.time() + self.timeout
            self._pending = asyncio.create_task(asyncio.to_thread(self._check))
        probe, deadline = self._pending, self._deadline
        remaining = deadline - loop.time()
        if remaining <= 0:
            return False
        done, _ = await asyncio.wait({probe}, timeout=remaining)
        return bool(done) and loop.time() <= deadline and probe.result()
