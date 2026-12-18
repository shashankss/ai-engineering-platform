"""FastAPI application factory."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from app.api.v1 import api_router
from app.api.v1.metrics import observe_request
from app.core.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging, get_logger
from app.core.tracing import configure_tracing, instrument_app
from app.events.bus import EventBus, RedisStreamBus
from app.integrations.github.client import GitHubClient
from app.integrations.github.port import SourceControl
from app.integrations.storage.local import LocalArtifactStore
from app.integrations.storage.port import ArtifactStore
from app.persistence.db import Database
from app.services.users import ensure_bootstrap_admin

log = get_logger(__name__)
DOCS_PATHS = ("/api/v1/docs", "/api/v1/openapi.json")


def apply_security_headers(response: Response, path: str, *, hsts: bool) -> None:
    """Hardening headers on every API response (Phase 7). The UI's nginx sets its own CSP."""
    h = response.headers
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "no-referrer"
    h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    h["Cross-Origin-Opener-Policy"] = "same-origin"
    h["Cross-Origin-Resource-Policy"] = "same-origin"
    if not path.startswith(DOCS_PATHS):  # Swagger UI loads its own scripts and styles
        h["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        h.setdefault("Cache-Control", "no-store")
    if hsts:
        h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"


def create_app(
    settings: Settings | None = None,
    *,
    db: Database | None = None,
    redis: Redis | None = None,
    bus: EventBus | None = None,
    artifacts: ArtifactStore | None = None,
    github: SourceControl | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    settings.validate_for_runtime()
    configure_logging(
        settings.log_level, settings.secret_values(), json=settings.environment != "development"
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = settings
        app.state.db = db or Database(settings.database_url)
        app.state.redis = redis or Redis.from_url(settings.redis_url)
        app.state.bus = bus or RedisStreamBus(
            app.state.redis, settings.events_stream, settings.events_stream_maxlen
        )
        app.state.sse_block_ms = 15000
        app.state.artifacts = artifacts or LocalArtifactStore(settings.artifacts_dir)
        app.state.github = github or (
            GitHubClient(settings.github_token.get_secret_value(), settings.github_api_url)
            if settings.github_enabled
            else None
        )
        try:
            async with app.state.db.sessionmaker() as session:
                await ensure_bootstrap_admin(session, settings)
        except Exception:
            log.exception("bootstrap_admin_failed")  # e.g. migrations not applied yet; readiness reports it
        log.info("api_started", environment=settings.environment)
        yield
        if app.state.github is not None:
            await app.state.github.aclose()
        await app.state.redis.aclose()
        await app.state.db.dispose()

    app = FastAPI(
        title="AI Engineering Platform API",
        version="0.1.0",
        lifespan=lifespan,
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "If-Match", "Last-Event-ID"],
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get("X-Request-ID", "")
        trace_id = incoming if incoming and len(incoming) <= 64 and incoming.isascii() else uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            trace_id=trace_id, path=request.url.path, method=request.method
        )
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        observe_request(
            request.method,
            getattr(route, "path", "unmatched"),  # the route template, never the raw path (bounded labels)
            response.status_code,
            time.perf_counter() - started,
        )
        response.headers["X-Request-ID"] = trace_id
        apply_security_headers(response, request.url.path, hsts=settings.hsts_enabled)
        return response

    install_error_handlers(app)
    app.include_router(api_router)
    if configure_tracing("aiep-api", settings.otel_exporter_otlp_endpoint):
        instrument_app(app)
    return app
