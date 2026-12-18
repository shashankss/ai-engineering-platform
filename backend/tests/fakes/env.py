"""Workflow test harness: API client + DB + fake agents + runner, driven like the worker would."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.integrations.storage.local import MemoryArtifactStore
from app.persistence.db import Database
from app.services import workflows as wf_svc
from app.workflows.runner import WorkflowRunner
from tests.fakes.agents import FakeAgentClient

REQ = "Build a to-do app for small teams with task assignment and due dates."


@dataclass
class Env:
    client: AsyncClient
    db: Database
    agents: FakeAgentClient
    store: MemoryArtifactStore
    runner: WorkflowRunner
    settings: Settings
    admin: dict[str, str]

    async def create_project(self, **extra: Any) -> str:
        r = await self.client.post(
            "/api/v1/projects",
            headers=self.admin,
            json={"name": "Team To-do", "requirement_text": REQ, **extra},
        )
        assert r.status_code == 202, r.text
        return str(r.json()["id"])

    async def dispatch(self) -> list[str]:
        """What the worker does: claim queued runs and run each."""
        async with self.db.sessionmaker() as s, s.begin():
            claimed = await wf_svc.claim_queued(s)
        return [await self.runner.run(run_id) for run_id in claimed]

    async def workflow(self, pid: str) -> dict[str, Any]:
        r = await self.client.get(f"/api/v1/projects/{pid}/workflow", headers=self.admin)
        assert r.status_code == 200, r.text
        return dict(r.json())

    async def pending_approval(self, pid: str) -> dict[str, Any]:
        r = await self.client.get(f"/api/v1/approvals?status=pending&project_id={pid}", headers=self.admin)
        items = r.json()
        assert len(items) == 1, items
        return dict(items[0])

    async def decide(
        self,
        approval_id: str,
        decision: str,
        comment: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        return await self.client.post(
            f"/api/v1/approvals/{approval_id}/decision",
            headers=headers or self.admin,
            json={"decision": decision, "comment": comment},
        )

    async def count(self, model: Any, *where: Any) -> int:
        async with self.db.sessionmaker() as s:
            return int(await s.scalar(select(func.count()).select_from(model).where(*where)) or 0)
