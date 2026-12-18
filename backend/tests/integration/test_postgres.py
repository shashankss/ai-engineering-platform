"""Real PostgreSQL tests. Run with TEST_POSTGRES_URL=postgresql+asyncpg://user:pass@host:5432/empty_db"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from tests.conftest import postgres_url
from tests.unit.test_migrations import alembic_config

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not postgres_url(), reason="TEST_POSTGRES_URL not set (needs an empty PG database)"),
]


@pytest.fixture
def migrated() -> object:
    url = postgres_url()
    assert url
    cfg = alembic_config(url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield url
    command.downgrade(cfg, "base")


async def test_audit_events_append_only(migrated: str) -> None:
    engine = create_async_engine(migrated)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO audit_events (event_id, occurred_at, actor_type, actor_id, event_type, "
                    "event_version, entity_type, payload, published) "
                    "VALUES (:e, now(), 'system', 'platform', 'project.created', 1, 'project', '{}', false)"
                ),
                {"e": uuid.uuid4()},
            )
        async with engine.begin() as conn:  # outbox flag flip is allowed
            await conn.execute(text("UPDATE audit_events SET published = true"))
        for stmt in (
            "UPDATE audit_events SET payload = '{\"x\": 1}'",
            "UPDATE audit_events SET published = false",
            "DELETE FROM audit_events",
        ):
            with pytest.raises(DBAPIError, match="append-only"):
                async with engine.begin() as conn:
                    await conn.execute(text(stmt))
    finally:
        await engine.dispose()


async def test_enum_check_constraint_enforced(migrated: str) -> None:
    engine = create_async_engine(migrated)
    try:
        with pytest.raises(DBAPIError, match="ck_users_userrole"):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO users (id, email, display_name, role) "
                        "VALUES (:i, 'a@b.c', 'a', 'superuser')"
                    ),
                    {"i": uuid.uuid4()},
                )
    finally:
        await engine.dispose()
