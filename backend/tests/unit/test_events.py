from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from app.domain.enums import ActorType
from app.domain.principal import SYSTEM, Principal
from app.events.bus import RedisStreamBus
from app.events.outbox import record_event, relay_outbox
from app.persistence.db import Database
from app.persistence.models import AuditEvent


async def _write(db: Database, n: int) -> None:
    async with db.sessionmaker() as s:
        for _ in range(n):
            record_event(s, event_type="project.created", actor=SYSTEM, entity_type="project", entity_id=None)
        await s.commit()


async def test_unknown_event_type_rejected(db: Database) -> None:
    async with db.sessionmaker() as s:
        with pytest.raises(ValueError, match="Unknown event type"):
            record_event(s, event_type="made.up", actor=SYSTEM, entity_type="x", entity_id=None)


async def test_relay_publishes_once_in_order(db: Database, bus: RedisStreamBus, redis: object) -> None:
    await _write(db, 3)
    assert await relay_outbox(db.sessionmaker, bus) == 3
    assert await relay_outbox(db.sessionmaker, bus) == 0  # idempotent: nothing left
    entries = await redis.xrange("events")  # type: ignore[attr-defined]
    assert len(entries) == 3
    async with db.sessionmaker() as s:
        ids = (await s.scalars(select(AuditEvent.event_id).order_by(AuditEvent.id))).all()
        assert all((await s.scalars(select(AuditEvent.published))).all())
    published = [e[1][b"envelope"] for e in entries]
    assert [str(i) in p.decode() for i, p in zip(ids, published, strict=True)] == [True] * 3


async def test_relay_batches(db: Database, bus: RedisStreamBus) -> None:
    await _write(db, 5)
    assert await relay_outbox(db.sessionmaker, bus, batch=2) == 2
    assert await relay_outbox(db.sessionmaker, bus, batch=10) == 3


async def test_subscribe_resumes_from_id(db: Database, bus: RedisStreamBus) -> None:
    await _write(db, 2)
    await relay_outbox(db.sessionmaker, bus)
    got = []
    async for msg_id, env in bus.subscribe(last_id="0", block_ms=10):
        if env is None:
            break
        got.append(msg_id)
    assert len(got) == 2
    rest = []
    async for _msg_id, env in bus.subscribe(last_id=got[0], block_ms=10):
        if env is None:
            break
        rest.append(env)
    assert len(rest) == 1


async def test_subscribe_heartbeat_when_idle(bus: RedisStreamBus) -> None:
    agen = bus.subscribe(last_id="$", block_ms=10)
    msg_id, env = await asyncio.wait_for(anext(agen), timeout=2)
    assert (msg_id, env) == ("", None)


async def test_actor_recorded(db: Database) -> None:
    async with db.sessionmaker() as s:
        record_event(
            s,
            event_type="task.created",
            actor=Principal(ActorType.AGENT, "eng"),
            entity_type="task",
            entity_id=None,
            data={"k": 1},
        )
        await s.commit()
        ev = await s.scalar(select(AuditEvent))
        assert ev is not None
        assert (ev.actor_type, ev.actor_id, ev.payload) == (ActorType.AGENT, "eng", {"k": 1})
