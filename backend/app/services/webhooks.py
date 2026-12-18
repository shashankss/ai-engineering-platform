"""Inbound webhooks: verify -> persist (deduplicated) -> acknowledge. Processing happens in the worker."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.enums import WebhookSource, WebhookStatus
from app.events.outbox import record_event
from app.integrations.openproject.client import parse_work_package
from app.persistence.models import WebhookEvent
from app.services.openproject_sync import OPENPROJECT_ACTOR, OpenProjectSync

log = structlog.get_logger(__name__)
MAX_ATTEMPTS = 5
_ALGOS = {"sha1": hashlib.sha1, "sha256": hashlib.sha256}


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """OpenProject signs with `X-OP-Signature: sha1=<hex hmac>` (sha256 also accepted). Constant-time."""
    if not secret or not header or "=" not in header:
        return False
    algo, _, given = header.partition("=")
    digest = _ALGOS.get(algo.strip().lower())
    if digest is None:
        return False
    expected = hmac.new(secret.encode(), body, digest).hexdigest()
    return hmac.compare_digest(expected, given.strip().lower())


async def store_openproject_webhook(
    session: AsyncSession, body: bytes, valid: bool
) -> tuple[WebhookEvent | None, bool]:
    """Returns (event, duplicate). Invalid signatures are audited but their payload is not stored."""
    delivery_id = hashlib.sha256(body).hexdigest()  # OpenProject sends no delivery id; the body hash dedupes
    if not valid:
        record_event(
            session,
            event_type="webhook.rejected",
            actor=OPENPROJECT_ACTOR,
            entity_type="webhook",
            entity_id=None,
            data={"source": "openproject", "reason": "bad_signature", "delivery_id": delivery_id},
        )
        await session.commit()
        return None, False
    try:
        payload: dict[str, Any] = json.loads(body)
    except json.JSONDecodeError:
        payload = {"_unparseable": True}
    action = str(payload.get("action", "unknown"))[:120]
    ev = WebhookEvent(
        source=WebhookSource.OPENPROJECT,
        delivery_id=delivery_id,
        event_type=action,
        signature_valid=True,
        payload=payload,
        status=WebhookStatus.RECEIVED,
    )
    session.add(ev)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        return None, True
    record_event(
        session,
        event_type="webhook.received",
        actor=OPENPROJECT_ACTOR,
        entity_type="webhook",
        entity_id=ev.id,
        data={"source": "openproject", "action": action},
    )
    await session.commit()
    return ev, False


async def process_openproject_webhooks(
    sessionmaker: async_sessionmaker[AsyncSession], sync: OpenProjectSync, limit: int = 100
) -> int:
    """Apply received OpenProject webhooks. Idempotent: re-applying a state is a no-op."""
    async with sessionmaker() as s:
        ids = list(
            (
                await s.scalars(
                    select(WebhookEvent.id)
                    .where(
                        WebhookEvent.source == WebhookSource.OPENPROJECT,
                        WebhookEvent.status.in_((WebhookStatus.RECEIVED, WebhookStatus.FAILED)),
                        WebhookEvent.attempts < MAX_ATTEMPTS,
                    )
                    .order_by(WebhookEvent.received_at)
                    .limit(limit)
                )
            ).all()
        )
    done = 0
    for wid in ids:
        async with sessionmaker() as s:
            ev = await s.get(WebhookEvent, wid)
            if ev is None:
                continue
            ev.attempts += 1
            try:
                result = await _apply(s, sync, ev)
                ev.status = WebhookStatus.IGNORED if result.startswith("ignored") else WebhookStatus.PROCESSED
                ev.processed_at = datetime.now(UTC)
                record_event(
                    s,
                    event_type="webhook.processed",
                    actor=OPENPROJECT_ACTOR,
                    entity_type="webhook",
                    entity_id=ev.id,
                    data={"result": result},
                )
                await s.commit()
                done += 1
            except Exception as exc:
                await s.rollback()
                log.warning("webhook_processing_failed", webhook_id=str(wid), error=type(exc).__name__)
                async with sessionmaker() as s2:
                    failed = await s2.get(WebhookEvent, wid)
                    if failed is not None:
                        failed.attempts += 1
                        failed.status = WebhookStatus.FAILED
                        await s2.commit()
    return done


async def _apply(s: AsyncSession, sync: OpenProjectSync, ev: WebhookEvent) -> str:
    payload = ev.payload or {}
    if not ev.event_type.startswith("work_package:"):
        return f"ignored:{ev.event_type}"
    wp_body = payload.get("work_package")
    if not isinstance(wp_body, dict):
        return "ignored:no_work_package"
    return await sync.apply_remote(s, parse_work_package(wp_body))
