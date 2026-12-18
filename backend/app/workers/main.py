"""arq worker: background jobs run here, never in API request handlers."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from arq import cron
from arq.connections import RedisSettings
from redis.asyncio import Redis
from redis.exceptions import WatchError

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.events.bus import RedisStreamBus
from app.events.outbox import relay_outbox
from app.integrations.openproject.client import OpenProjectClient
from app.integrations.openproject.mapping import Vocabulary
from app.persistence.db import Database
from app.services.openproject_sync import OpenProjectSync
from app.services.webhooks import process_openproject_webhooks

log = get_logger(__name__)


def build_openproject_sync(settings: Settings) -> OpenProjectSync | None:
    if not settings.openproject_enabled:
        return None
    client = OpenProjectClient(settings.openproject_url, settings.openproject_api_key.get_secret_value())
    vocab = Vocabulary.from_overrides(
        settings.openproject_status_map, settings.openproject_type_map, settings.openproject_priority_map
    )
    return OpenProjectSync(client, vocab)


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.secret_values())
    ctx["db"] = Database(settings.database_url)
    ctx["redis_events"] = Redis.from_url(settings.redis_url)
    ctx["bus"] = RedisStreamBus(ctx["redis_events"], settings.events_stream, settings.events_stream_maxlen)
    ctx["op_sync"] = build_openproject_sync(settings)
    log.info("worker_started", openproject_sync=ctx["op_sync"] is not None)


async def shutdown(ctx: dict[str, Any]) -> None:
    if ctx.get("op_sync"):
        await ctx["op_sync"].tracker.aclose()
    await ctx["redis_events"].aclose()
    await ctx["db"].dispose()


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


async def relay_outbox_job(ctx: dict[str, Any]) -> int:
    total = 0
    while (n := await relay_outbox(ctx["db"].sessionmaker, ctx["bus"])) > 0:
        total += n
    return total


async def openproject_push_job(ctx: dict[str, Any]) -> dict[str, Any] | None:
    sync: OpenProjectSync | None = ctx.get("op_sync")
    if sync is None:
        return None
    async with exclusive(ctx["redis"], "openproject_sync") as acquired:
        if not acquired:
            return {"skipped": "another sync run in progress"}
        r = await sync.push_all(ctx["db"].sessionmaker)
    if r.projects or r.tasks or r.relations or r.failures:
        log.info(
            "openproject_push",
            projects=r.projects,
            tasks=r.tasks,
            relations=r.relations,
            failures=len(r.failures),
        )
    return {"projects": r.projects, "tasks": r.tasks, "relations": r.relations, "failures": r.failures[:20]}


async def openproject_webhooks_job(ctx: dict[str, Any]) -> int | None:
    sync: OpenProjectSync | None = ctx.get("op_sync")
    if sync is None:
        return None
    return await process_openproject_webhooks(ctx["db"].sessionmaker, sync)


async def openproject_reconcile_job(ctx: dict[str, Any]) -> dict[str, Any] | None:
    sync: OpenProjectSync | None = ctx.get("op_sync")
    if sync is None:
        return None
    async with exclusive(ctx["redis"], "openproject_sync") as acquired:
        if not acquired:
            return {"skipped": "another sync run in progress"}
        r = await sync.reconcile(ctx["db"].sessionmaker)
    log.info("openproject_reconcile", projects=r.projects, tasks=r.tasks, failures=len(r.failures))
    return {"projects": r.projects, "tasks": r.tasks, "failures": r.failures[:20]}


EVERY_SECOND = set(range(60))


class WorkerSettings:
    functions = [relay_outbox_job, openproject_push_job, openproject_webhooks_job, openproject_reconcile_job]
    cron_jobs = [
        # Relay is idempotent and uses SKIP LOCKED; every second keeps SSE latency low.
        cron(relay_outbox_job, second=EVERY_SECOND, unique=True, run_at_startup=True),
        cron(openproject_push_job, second=set(range(0, 60, 5)), unique=True),
        cron(openproject_webhooks_job, second=set(range(0, 60, 2)), unique=True),
        cron(
            openproject_reconcile_job,
            minute=set(range(0, 60, 5)),
            second={30},
            unique=True,
            run_at_startup=True,
        ),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 20
