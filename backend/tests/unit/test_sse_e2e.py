"""Phase 1 exit criterion: creating a project emits an event on the live SSE stream.

Runs a real uvicorn server (SQLite + in-process fake Redis) and reads the stream over HTTP.
"""

from __future__ import annotations

import asyncio
import json
import socket

import fakeredis
import httpx
import uvicorn

from app.core.config import Settings
from app.events.bus import RedisStreamBus
from app.events.outbox import relay_outbox
from app.main import create_app
from app.persistence.db import Database
from tests.conftest import PASSWORD


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def test_project_created_event_arrives_over_sse(
    settings: Settings, db: Database, redis_server: fakeredis.FakeServer
) -> None:
    redis = fakeredis.FakeAsyncRedis(server=redis_server)
    bus = RedisStreamBus(redis, "events")
    app = create_app(settings, db=db, redis=redis, bus=bus)
    app.state.sse_block_ms = 50
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    serve = asyncio.create_task(server.serve())
    try:
        while not server.started:  # noqa: ASYNC110 (uvicorn exposes only a flag)
            await asyncio.sleep(0.02)
        base = f"http://127.0.0.1:{port}/api/v1"
        async with httpx.AsyncClient(base_url=base, timeout=10) as c:
            tok = await c.post("/auth/login", json={"email": "admin@example.com", "password": PASSWORD})
            headers = {"Authorization": f"Bearer {tok.json()['access_token']}"}
            await relay_outbox(db.sessionmaker, bus)  # flush login events first

            received: list[dict[str, object]] = []

            async def listen() -> None:
                async with c.stream("GET", "/events/stream", headers=headers) as resp:
                    assert resp.status_code == 200
                    assert resp.headers["content-type"].startswith("text/event-stream")
                    event_name = None
                    async for line in resp.aiter_lines():
                        if line.startswith("event:"):
                            event_name = line.split(":", 1)[1].strip()
                        elif line.startswith("data:") and event_name == "project.created":
                            received.append(json.loads(line.split(":", 1)[1]))
                            return

            listener = asyncio.create_task(listen())
            await asyncio.sleep(0.3)  # let the subscription start at "$"
            r = await c.post(
                "/projects",
                headers=headers,
                json={"name": "SSE Demo", "requirement_text": "A requirement long enough to pass."},
            )
            assert r.status_code == 202
            await relay_outbox(db.sessionmaker, bus)  # what the worker cron does every second
            await asyncio.wait_for(listener, timeout=5)

        assert received[0]["project_id"] == r.json()["id"]
        assert received[0]["actor"]["type"] == "user"  # type: ignore[index]
    finally:
        server.should_exit = True
        await serve
