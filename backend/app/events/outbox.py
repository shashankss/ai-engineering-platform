"""Transactional outbox: audit events are written in the same transaction as the state change."""

from __future__ import annotations

import uuid
from typing import Any

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.principal import SYSTEM, Principal
from app.events.bus import EventBus
from app.events.envelope import EVENT_TYPES, Actor, EntityRef, EventEnvelope
from app.persistence.models import AuditEvent

log = structlog.get_logger(__name__)


__all__ = ["SYSTEM", "Principal", "record_event", "relay_outbox", "to_envelope"]


def record_event(
    session: AsyncSession,
    *,
    event_type: str,
    actor: Principal,
    entity_type: str,
    entity_id: uuid.UUID | None,
    project_id: uuid.UUID | None = None,
    data: dict[str, Any] | None = None,
    version: int = 1,
) -> AuditEvent:
    """Add an audit/outbox row to the caller's transaction. Caller commits."""
    if event_type not in EVENT_TYPES:
        raise ValueError(f"Unknown event type {event_type!r}; add it to the catalogue first")
    trace_id = structlog.contextvars.get_contextvars().get("trace_id")
    ev = AuditEvent(
        actor_type=actor.actor_type,
        actor_id=actor.actor_id,
        event_type=event_type,
        event_version=version,
        entity_type=entity_type,
        entity_id=entity_id,
        project_id=project_id,
        payload=data or {},
        trace_id=trace_id,
    )
    session.add(ev)
    return ev


def to_envelope(ev: AuditEvent) -> EventEnvelope:
    return EventEnvelope(
        event_id=ev.event_id,
        event_type=ev.event_type,
        version=ev.event_version,
        occurred_at=ev.occurred_at,
        actor=Actor(type=ev.actor_type, id=ev.actor_id),
        project_id=ev.project_id,
        entity=EntityRef(type=ev.entity_type, id=ev.entity_id),
        trace_id=ev.trace_id,
        data=ev.payload,
    )


async def relay_outbox(
    sessionmaker: async_sessionmaker[AsyncSession], bus: EventBus, batch: int = 200
) -> int:
    """Publish unpublished audit events to the bus in id order. At-least-once; consumers dedupe by event_id.

    Uses SKIP LOCKED on PostgreSQL so several relays can run safely.
    """
    published = 0
    async with sessionmaker() as session, session.begin():
        stmt = select(AuditEvent).where(AuditEvent.published.is_(False)).order_by(AuditEvent.id).limit(batch)
        if session.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)
        rows = (await session.scalars(stmt)).all()
        if not rows:
            return 0
        for ev in rows:
            await bus.publish(to_envelope(ev))
            published += 1
        await session.execute(
            update(AuditEvent).where(AuditEvent.id.in_([r.id for r in rows])).values(published=True)
        )
    log.debug("outbox_relayed", count=published)
    return published
