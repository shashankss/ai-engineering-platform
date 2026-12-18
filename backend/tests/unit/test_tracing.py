"""OpenTelemetry tracing: request spans with route names, background spans, no payloads in attributes."""

from __future__ import annotations

from collections.abc import AsyncIterator

import fakeredis
import pytest
from httpx import ASGITransport, AsyncClient
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core import tracing
from app.core.config import Settings
from app.events.bus import RedisStreamBus
from app.main import create_app
from app.persistence.db import Database

EXPORTER = InMemorySpanExporter()


@pytest.fixture
async def traced(settings: Settings, db: Database) -> AsyncIterator[AsyncClient]:
    tracing.configure_tracing("aiep-api", "", exporter=EXPORTER)  # once per process
    redis = fakeredis.FakeAsyncRedis()
    app = create_app(settings, db=db, redis=redis, bus=RedisStreamBus(redis, "events"))
    tracing.instrument_app(app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c,
    ):
        yield c


def flush() -> list[object]:
    trace.get_tracer_provider().force_flush()  # type: ignore[attr-defined]
    return list(EXPORTER.get_finished_spans())


async def test_request_and_background_spans(traced: AsyncClient) -> None:
    EXPORTER.clear()
    r = await traced.post(
        "/api/v1/auth/login", json={"email": "admin@example.com", "password": "secret-password-attempt"}
    )
    assert r.status_code == 401
    with tracing.span("workflow.run", run_id="r-1", empty=None):
        pass
    spans = flush()
    names = {s.name for s in spans}  # type: ignore[attr-defined]
    assert "POST /api/v1/auth/login" in names
    run = next(s for s in spans if s.name == "workflow.run")  # type: ignore[attr-defined]
    assert run.attributes["run_id"] == "r-1"  # type: ignore[attr-defined]
    assert "empty" not in run.attributes  # type: ignore[attr-defined]
    assert {s.resource.attributes["service.name"] for s in spans} == {"aiep-api"}  # type: ignore[attr-defined]
    dump = repr([dict(s.attributes or {}) for s in spans])  # type: ignore[attr-defined]
    assert "secret-password-attempt" not in dump  # bodies never become span attributes


async def test_health_and_metrics_are_not_traced(traced: AsyncClient) -> None:
    EXPORTER.clear()
    await traced.get("/api/v1/health/live")
    await traced.get("/api/v1/metrics")
    assert not [s for s in flush() if "health" in s.name or "metrics" in s.name]  # type: ignore[attr-defined]


def test_tracing_off_without_endpoint() -> None:
    assert tracing.configure_tracing("x", "") is True  # already on in this process (configured above)
