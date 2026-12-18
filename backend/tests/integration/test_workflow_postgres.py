"""Workflow durability on real PostgreSQL: the LangGraph checkpoint (schema `lg`) carries an interrupted run
across a worker restart (new runner, new connection pool), and the run then resumes and completes.

TEST_POSTGRES_URL=postgresql+asyncpg://user:pass@host:5432/empty_db pytest -m integration -k workflow
"""

from __future__ import annotations

from collections.abc import Iterator

import fakeredis
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, text

from alembic import command
from app.core.config import Settings
from app.domain.enums import ActorType, ApprovalDecision, UserRole, WorkflowStatus
from app.domain.principal import Principal
from app.domain.schemas import ProjectCreate
from app.integrations.storage.local import MemoryArtifactStore
from app.persistence.db import Database
from app.persistence.models import Approval, Task, User, WorkflowRun
from app.services import approvals as approval_svc
from app.services import workflows as wf_svc
from app.services.agents import refresh_registry
from app.services.projects import create_project
from app.workflows.checkpoint import open_checkpointer
from app.workflows.lifecycle import WorkflowDeps
from app.workflows.runner import WorkflowRunner
from tests.conftest import postgres_url
from tests.fakes.agents import ENGINEERING_URL, SUPERVISOR_URL, FakeAgentClient
from tests.unit.test_migrations import alembic_config

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not postgres_url(), reason="TEST_POSTGRES_URL not set (needs an empty PG database)"),
]


@pytest.fixture
def migrated() -> Iterator[str]:
    url = postgres_url()
    assert url
    cfg = alembic_config(url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield url
    command.downgrade(cfg, "base")


async def dispatch(db: Database, runner: WorkflowRunner) -> list[str]:
    async with db.sessionmaker() as s, s.begin():
        claimed = await wf_svc.claim_queued(s)
    return [await runner.run(r) for r in claimed]


async def test_interrupted_run_survives_worker_restart(migrated: str) -> None:
    db = Database(migrated)
    settings = Settings(
        environment="test",
        database_url=migrated,
        development_stage_enabled=False,
        _env_file=None,  # type: ignore[call-arg]
    )
    settings.jwt_secret = SecretStr("x" * 40)
    settings.arch_approval_required = False  # this test covers the SRS gate; stages 5-7 run straight through
    agents = FakeAgentClient()
    store = MemoryArtifactStore()
    redis = fakeredis.FakeAsyncRedis()
    try:
        async with db.engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA IF EXISTS lg CASCADE"))
        await refresh_registry(db.sessionmaker, agents, [SUPERVISOR_URL, ENGINEERING_URL])
        async with db.sessionmaker() as s:
            owner = User(email="owner@example.com", display_name="o", role=UserRole.ADMIN)
            s.add(owner)
            await s.flush()
            actor = Principal(ActorType.USER, str(owner.id), UserRole.ADMIN)
            project, _ = await create_project(
                s, actor, ProjectCreate(name="Durable", requirement_text="A to-do app for small teams."), 25.0
            )
            wf_svc.enqueue_run(s, project.id, actor)
            await s.commit()

        deps = WorkflowDeps(sessionmaker=db.sessionmaker, agents=agents, store=store, settings=settings)
        async with open_checkpointer(migrated) as saver:  # worker 1
            assert type(saver).__name__ == "AsyncPostgresSaver"
            assert await dispatch(db, WorkflowRunner(deps, saver, redis)) == ["interrupted"]

        async with db.sessionmaker() as s, s.begin():  # a person approves while no worker is running
            approval = await s.scalar(select(Approval))
            assert approval is not None
            await approval_svc.decide(s, actor, approval.id, ApprovalDecision.APPROVE, "ok")

        async with open_checkpointer(migrated) as saver:  # worker 2: fresh pool, state only from PostgreSQL
            assert await dispatch(db, WorkflowRunner(deps, saver, redis)) == ["completed"]

        async with db.sessionmaker() as s:
            run = await s.scalar(select(WorkflowRun))
            assert run is not None
            assert (run.status, run.outcome) == (WorkflowStatus.COMPLETED, "architecture_approved")
            assert await s.scalar(select(func.count()).select_from(Task)) == 6
            checkpoints = await s.scalar(text("SELECT count(*) FROM lg.checkpoints"))
            assert checkpoints
            assert checkpoints > 0
        assert len(agents.calls("requirements.analyze")) == 1  # nothing was redone after the restart
    finally:
        async with db.engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA IF EXISTS lg CASCADE"))
        await db.dispose()
