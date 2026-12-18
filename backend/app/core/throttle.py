"""Login throttling (Phase 7): too many failed logins per email or per client IP block further attempts for
a while. Counted in Redis, so it holds across API replicas. Checked before the password is verified."""

from __future__ import annotations

import hashlib
from typing import Any

from app.core.errors import TooManyRequests


def _keys(email: str, ip: str) -> list[str]:
    e = hashlib.sha256(email.strip().lower().encode()).hexdigest()[:32]  # no raw emails in Redis keys
    return [f"login:fail:email:{e}", f"login:fail:ip:{ip or 'unknown'}"]


class LoginThrottle:
    def __init__(self, redis: Any, *, max_failures: int, window_seconds: int) -> None:
        self.redis = redis
        self.max = max_failures
        self.window = window_seconds

    async def check(self, email: str, ip: str) -> None:
        if self.max <= 0:
            return
        for key in _keys(email, ip):
            count = int(await self.redis.get(key) or 0)
            if count >= self.max:
                ttl = max(int(await self.redis.ttl(key)), 1)
                raise TooManyRequests(
                    f"Too many failed logins; try again in {ttl // 60 + 1} minutes", retry_after=ttl
                )

    async def failed(self, email: str, ip: str) -> None:
        if self.max <= 0:
            return
        for key in _keys(email, ip):
            n = await self.redis.incr(key)
            if n == 1:
                await self.redis.expire(key, self.window)

    async def succeeded(self, email: str) -> None:
        await self.redis.delete(_keys(email, "")[0])
