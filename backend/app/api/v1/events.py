"""Server-Sent Events stream of domain events (resumable via Last-Event-ID)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request
from sse_starlette.sse import EventSourceResponse

from app.api.deps import ViewerDep, get_bus
from app.events.bus import EventBus

router = APIRouter(prefix="/events", tags=["events"])

STREAM_ID_PATTERN = r"^(\$|0|\d+-\d+)$"


@router.get("/stream")
async def stream(
    request: Request,
    _: ViewerDep,
    bus: Annotated[EventBus, Depends(get_bus)],
    project_id: uuid.UUID | None = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID", pattern=STREAM_ID_PATTERN)] = None,
    since: Annotated[str | None, Query(pattern=STREAM_ID_PATTERN)] = None,
) -> EventSourceResponse:
    start = last_event_id or since or "$"

    async def gen() -> AsyncIterator[dict[str, Any]]:
        async for msg_id, env in bus.subscribe(last_id=start, block_ms=request.app.state.sse_block_ms):
            if await request.is_disconnected():
                break
            if env is None:
                continue  # heartbeat; sse-starlette sends its own pings
            if project_id and env.project_id != project_id:
                continue
            yield {"id": msg_id, "event": env.event_type, "data": env.model_dump_json()}

    return EventSourceResponse(gen(), ping=15)
