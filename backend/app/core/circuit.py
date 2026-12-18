"""Per-agent circuit breaker on Redis.

After N consecutive transport failures, calls are refused for a cooldown, so a dead agent fails fast
instead of tying up workflow runs. The state is shown in the Agent Control Center."""

from __future__ import annotations

import time
from typing import Any, Literal

State = Literal["closed", "open", "half_open"]


class CircuitBreaker:
    def __init__(self, redis: Any, name: str, *, threshold: int = 5, cooldown_seconds: int = 60) -> None:
        self.redis = redis
        self.key = f"circuit:{name}"
        self.threshold = threshold
        self.cooldown = cooldown_seconds

    async def state(self) -> State:
        data = await self.redis.hgetall(self.key)
        opened = float(data.get(b"opened_at") or data.get("opened_at") or 0)
        if not opened:
            return "closed"
        return "open" if time.time() - opened < self.cooldown else "half_open"

    async def allow(self) -> bool:
        """Closed or half-open (one probe after the cooldown) allow a call."""
        return await self.state() != "open"

    async def record_success(self) -> None:
        await self.redis.delete(self.key)

    async def record_failure(self) -> None:
        failures = int(await self.redis.hincrby(self.key, "failures", 1))
        state = await self.state()
        if failures >= self.threshold or state == "half_open":
            await self.redis.hset(self.key, "opened_at", str(time.time()))
        await self.redis.expire(self.key, max(self.cooldown * 10, 600))
