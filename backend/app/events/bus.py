"""Event bus port + Redis Streams adapter."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Protocol

from redis.asyncio import Redis

from app.events.envelope import EventEnvelope


class EventBus(Protocol):
    async def publish(self, event: EventEnvelope) -> str: ...

    def subscribe(
        self, last_id: str = "$", block_ms: int = 15000
    ) -> AsyncIterator[tuple[str, EventEnvelope | None]]:
        """Yield (stream_id, envelope). ("", None) is a heartbeat when nothing arrived within block_ms."""
        ...


class RedisStreamBus:
    """Publishes envelopes to a capped Redis Stream; subscribers read with XREAD (resumable by stream id)."""

    def __init__(self, redis: Redis, stream: str = "events", maxlen: int = 100_000) -> None:
        self._redis = redis
        self._stream = stream
        self._maxlen = maxlen

    async def publish(self, event: EventEnvelope) -> str:
        msg_id: Any = await self._redis.xadd(
            self._stream, {"envelope": event.model_dump_json()}, maxlen=self._maxlen, approximate=True
        )
        return msg_id.decode() if isinstance(msg_id, bytes) else str(msg_id)

    async def subscribe(
        self, last_id: str = "$", block_ms: int = 15000
    ) -> AsyncIterator[tuple[str, EventEnvelope | None]]:
        cursor = last_id
        while True:
            resp = await self._redis.xread({self._stream: cursor}, block=block_ms, count=100)
            if not resp:
                yield ("", None)  # heartbeat: lets callers emit keep-alives / check disconnects
                continue
            for _stream, entries in resp:
                for raw_id, fields in entries:
                    msg_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
                    cursor = msg_id
                    payload = fields.get(b"envelope") or fields.get("envelope")
                    if payload is None:
                        continue
                    yield msg_id, EventEnvelope.model_validate_json(payload)
