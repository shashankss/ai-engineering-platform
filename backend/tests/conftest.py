from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import fakeredis
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.core.config import Settings
from app.core.security import hash_password
from app.domain.enums import UserRole
from app.events.bus import RedisStreamBus
from app.main import create_app
from app.persistence.base import Base
from app.persistence.db import Database
from app.persistence.models import User

AGENT_TOKEN = "agent-token-for-tests-0123456789"
PASSWORD = "correct horse battery staple"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{tmp_path.as_posix()}/test.db",
        redis_url="redis://unused",
        jwt_secret=SecretStr("test-jwt-secret-with-at-least-32-characters!"),
        service_tokens=SecretStr(f"claude-engineering-agent:{AGENT_TOKEN}"),
        bootstrap_admin_email="admin@example.com",
        bootstrap_admin_password=SecretStr(PASSWORD),
        development_stage_enabled=False,  # Phase 5 tests (test_development.py) turn stages 8-11 on
        _env_file=None,  # type: ignore[call-arg]
    )


@pytest.fixture
async def db(settings: Settings) -> AsyncIterator[Database]:
    database = Database(settings.database_url)
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield database
    await database.dispose()


@pytest.fixture
def redis_server() -> fakeredis.FakeServer:
    return fakeredis.FakeServer()


@pytest.fixture
def redis(redis_server: fakeredis.FakeServer) -> fakeredis.FakeAsyncRedis:
    return fakeredis.FakeAsyncRedis(server=redis_server)


@pytest.fixture
def bus(redis: fakeredis.FakeAsyncRedis) -> RedisStreamBus:
    return RedisStreamBus(redis, "events")


@pytest.fixture
async def client(
    settings: Settings, db: Database, redis: fakeredis.FakeAsyncRedis, bus: RedisStreamBus
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings, db=db, redis=redis, bus=bus)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


async def make_user(db: Database, email: str, role: UserRole) -> User:
    async with db.sessionmaker() as s:
        u = User(
            email=email, display_name=email.split("@")[0], role=role, password_hash=hash_password(PASSWORD)
        )
        s.add(u)
        await s.commit()
        return u


async def login(client: AsyncClient, email: str) -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
async def admin_headers(client: AsyncClient) -> dict[str, str]:
    return await login(client, "admin@example.com")


@pytest.fixture
async def viewer_headers(client: AsyncClient, db: Database) -> dict[str, str]:
    await make_user(db, "viewer@example.com", UserRole.VIEWER)
    return await login(client, "viewer@example.com")


@pytest.fixture
def agent_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {AGENT_TOKEN}"}


def postgres_url() -> str | None:
    return os.environ.get("TEST_POSTGRES_URL")
