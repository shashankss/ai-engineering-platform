"""arq worker: background jobs run here, never in API request handlers."""

from __future__ import annotations

from typing import Any

from arq import cron
from arq.connections import RedisSettings
from redis.asyncio import Redis

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.events.bus import RedisStreamBus
from app.events.outbox import relay_outbox
from app.persistence.db import Database

log = get_logger(__name__)


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.secret_values())
    ctx["db"] = Database(settings.database_url)
    ctx["redis_events"] = Redis.from_url(settings.redis_url)
    ctx["bus"] = RedisStreamBus(ctx["redis_events"], settings.events_stream, settings.events_stream_maxlen)
    log.info("worker_started")


async def shutdown(ctx: dict[str, Any]) -> None:
    await ctx["redis_events"].aclose()
    await ctx["db"].dispose()


async def relay_outbox_job(ctx: dict[str, Any]) -> int:
    total = 0
    while (n := await relay_outbox(ctx["db"].sessionmaker, ctx["bus"])) > 0:
        total += n
    return total


class WorkerSettings:
    functions = [relay_outbox_job]
    # Every second: keeps SSE latency low. Relay is idempotent and uses SKIP LOCKED.
    cron_jobs = [cron(relay_outbox_job, second=set(range(60)), unique=True, run_at_startup=True)]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 20
