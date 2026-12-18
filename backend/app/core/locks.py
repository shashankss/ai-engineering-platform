"""Cluster-wide mutual exclusion on Redis (SET NX EX + owner-checked release)."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from redis.exceptions import WatchError


@asynccontextmanager
async def exclusive(redis: Any, name: str, ttl_seconds: int = 900) -> AsyncIterator[bool]:
    """Cluster-wide mutual exclusion. arq's `unique` only dedupes one scheduled tick; a run that outlives the
    interval would otherwise overlap the next tick (found in the live OpenProject outage test)."""
    token = secrets.token_hex(16)
    acquired = bool(await redis.set(f"lock:{name}", token, nx=True, ex=ttl_seconds))
    try:
        yield acquired
    finally:
        if acquired:
            await _release(redis, f"lock:{name}", token)


async def _release(redis: Any, key: str, token: str) -> None:
    """Delete the lock only if we still own it (it may have expired and been taken by another run)."""
    async with redis.pipeline(transaction=True) as pipe:
        try:
            await pipe.watch(key)
            current = await pipe.get(key)
            if current in (token, token.encode()):
                pipe.multi()
                pipe.delete(key)
                await pipe.execute()
            else:
                await pipe.unwatch()
        except WatchError:
            pass  # changed under us: no longer ours


async def is_locked(redis: Any, name: str) -> bool:
    return bool(await redis.exists(f"lock:{name}"))
