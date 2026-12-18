"""Fixtures shared by the workflow tests (Phase 3 and 4)."""

from __future__ import annotations

import fakeredis
import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import RetryPolicy

from app.core.config import Settings
from app.integrations.storage.local import MemoryArtifactStore
from app.persistence.db import Database
from app.services.agents import refresh_registry
from app.workflows import lifecycle
from app.workflows.lifecycle import WorkflowDeps
from app.workflows.runner import WorkflowRunner
from tests.fakes.agents import ENGINEERING_URL, SUPERVISOR_URL, FakeAgentClient
from tests.fakes.env import Env


@pytest.fixture
def fast_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        lifecycle,
        "AGENT_RETRY",
        RetryPolicy(max_attempts=3, initial_interval=0.01, jitter=False, retry_on=lifecycle._retryable),
    )


@pytest.fixture
async def env(client: AsyncClient, db: Database, settings: Settings, admin_headers: dict[str, str]) -> Env:
    agents = FakeAgentClient()
    store = MemoryArtifactStore()
    await refresh_registry(db.sessionmaker, agents, [SUPERVISOR_URL, ENGINEERING_URL])
    settings.arch_approval_required = False  # Phase 4 tests (test_architecture.py) turn the gate on
    deps = WorkflowDeps(sessionmaker=db.sessionmaker, agents=agents, store=store, settings=settings)
    runner = WorkflowRunner(deps, InMemorySaver(), fakeredis.FakeAsyncRedis())
    client._transport.app.state.artifacts = store  # type: ignore[attr-defined]  # API reads the same store
    return Env(client, db, agents, store, runner, settings, admin_headers)
