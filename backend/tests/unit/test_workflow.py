"""Lifecycle graph v1 end to end (SQLite, fakeredis, in-memory checkpointer, fake Supervisor via A2A types).

Covers: requirement → analysis → SRS → human approval interrupt → OpenProject mark → plan → tasks; change
requests and rejection; failure + retry from the checkpoint; in-node retries; idempotent plan replay; budget
guard; stale-run recovery; and that only human approvers can decide.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

import fakeredis
import pytest
from aiep_contracts.supervisor import SKILL_ANALYZE, SKILL_PLAN, SKILL_SRS
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.runtime import Runtime
from langgraph.types import RetryPolicy
from sqlalchemy import func, select, update

from app.core.config import Settings
from app.core.locks import exclusive
from app.domain.enums import (
    ApprovalStatus,
    ExecutionStatus,
    ProjectStatus,
    RequirementStatus,
    TaskKind,
    UserRole,
    WorkflowStatus,
)
from app.integrations.storage.local import MemoryArtifactStore
from app.persistence.base import utcnow
from app.persistence.db import Database
from app.persistence.models import (
    A2AMessage,
    AgentExecution,
    Approval,
    Artifact,
    AuditEvent,
    LLMCall,
    Project,
    Requirement,
    Task,
    TaskDependency,
    WorkflowRun,
)
from app.services import workflows as wf_svc
from app.services.agents import refresh_registry
from app.workflows import lifecycle
from app.workflows.lifecycle import WorkflowDeps
from app.workflows.runner import WorkflowRunner, lock_name
from tests.conftest import login, make_user
from tests.fakes.agents import SUPERVISOR_URL, Fail, FakeAgentClient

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


@pytest.fixture(autouse=True)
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
    await refresh_registry(db.sessionmaker, agents, [SUPERVISOR_URL])
    deps = WorkflowDeps(sessionmaker=db.sessionmaker, agents=agents, store=store, settings=settings)
    runner = WorkflowRunner(deps, InMemorySaver(), fakeredis.FakeAsyncRedis())
    client._transport.app.state.artifacts = store  # type: ignore[attr-defined]  # API reads the same store
    return Env(client, db, agents, store, runner, settings, admin_headers)


class TestHappyPath:
    async def test_requirement_to_srs_approval_to_plan(self, env: Env) -> None:
        pid = await env.create_project()
        assert (await env.workflow(pid))["status"] == "queued"

        assert await env.dispatch() == ["interrupted"]
        wf = await env.workflow(pid)
        assert (wf["status"], wf["current_node"]) == ("interrupted", "srs_approval")
        approval = await env.pending_approval(pid)
        assert approval["type"] == "srs"
        assert approval["requested_by"] == "supervisor-agent"
        assert approval["context"]["functional_requirements"] == 2
        assert approval["project_name"] == "Team To-do"
        assert wf["pending_interrupt"]["approval_id"] == approval["id"]

        # SRS artifact is stored and readable through the API; the requirement points at it.
        srs_id = approval["context"]["srs_artifact_id"]
        content = (await env.client.get(f"/api/v1/artifacts/{srs_id}/content", headers=env.admin)).json()
        assert content["srs"]["title"] == "Team To-do"
        assert content["prompt_version"] == "srs.generate@v1"
        async with env.db.sessionmaker() as s:
            req = await s.scalar(select(Requirement))
            assert req is not None
            assert (req.status, str(req.srs_artifact_id)) == (RequirementStatus.ANALYSED, srs_id)
            assert [a["id"] for a in req.acceptance_criteria or []] == ["AC-1", "AC-2"]
            project = await s.get(Project, uuid.UUID(pid))
            assert project is not None
            assert project.status == ProjectStatus.PLANNING

        # Costs and the A2A trail are recorded per execution.
        execs = (await env.client.get(f"/api/v1/executions?project_id={pid}", headers=env.admin)).json()
        assert sorted(e["skill"] for e in execs) == [SKILL_ANALYZE, SKILL_SRS]
        assert all(e["status"] == "succeeded" and e["agent_name"] == "supervisor-agent" for e in execs)
        detail = (await env.client.get(f"/api/v1/executions/{execs[0]['id']}", headers=env.admin)).json()
        assert detail["llm_calls"][0]["prompt_tokens"] == 300
        assert [m["direction"] for m in detail["a2a_tasks"][0]["messages"]] == ["outbound", "inbound"]
        assert detail["a2a_tasks"][0]["state"] == "completed"

        # A human approves: the run is re-queued and finishes the plan.
        r = await env.decide(approval["id"], "approve")
        assert r.status_code == 200, r.text
        assert (await env.workflow(pid))["status"] == "queued"
        assert await env.dispatch() == ["completed"]
        wf = await env.workflow(pid)
        assert (wf["status"], wf["outcome"]) == ("completed", "planned")

        async with env.db.sessionmaker() as s:
            tasks = (await s.scalars(select(Task).order_by(Task.created_at))).all()
            assert [(t.kind, t.title) for t in tasks] == [
                (TaskKind.EPIC, "Tasks"),
                (TaskKind.STORY, "Create tasks"),
                (TaskKind.TASK, "Task schema"),
                (TaskKind.TASK, "Task API"),
                (TaskKind.EPIC, "Assignment"),
                (TaskKind.STORY, "Assign tasks"),
            ]
            assert all(t.openproject_sync_dirty for t in tasks)  # the sync worker pushes them to OpenProject
            by_title = {t.title: t for t in tasks}
            assert by_title["Task schema"].assigned_agent == "schema.design"
            assert by_title["Task API"].parent_id == by_title["Create tasks"].id
            assert "Plan ref: T-1.1.1" in (by_title["Task schema"].description or "")
            edges = {
                (d.task_id, d.depends_on_task_id) for d in (await s.scalars(select(TaskDependency))).all()
            }
            assert edges == {
                (by_title["Task API"].id, by_title["Task schema"].id),
                (by_title["Assignment"].id, by_title["Tasks"].id),
            }
            req = await s.scalar(select(Requirement))
            assert req is not None
            assert req.status == RequirementStatus.APPROVED
            project = await s.get(Project, uuid.UUID(pid))
            assert project is not None
            assert project.openproject_sync_dirty

        kinds = [
            a["kind"]
            for a in (await env.client.get(f"/api/v1/projects/{pid}/artifacts", headers=env.admin)).json()
        ]
        assert sorted(kinds) == ["analysis", "plan", "srs"]
        assert await env.count(LLMCall) == 3
        assert await env.count(AuditEvent, AuditEvent.event_type == "plan.applied") == 1
        assert await env.count(AuditEvent, AuditEvent.event_type == "workflow.completed") == 1

    async def test_no_approval_gate_when_disabled(self, env: Env) -> None:
        env.settings.srs_approval_required = False
        pid = await env.create_project()
        assert await env.dispatch() == ["completed"]
        assert await env.count(Approval) == 0
        assert await env.count(Task, Task.project_id == uuid.UUID(pid)) == 6

    async def test_autostart_can_be_disabled_and_started_manually(self, env: Env) -> None:
        env.settings.workflow_autostart = False
        pid = await env.create_project()
        assert (await env.client.get(f"/api/v1/projects/{pid}/workflow", headers=env.admin)).json() is None
        r = await env.client.post(f"/api/v1/projects/{pid}/workflow/retry", headers=env.admin)
        assert r.status_code == 202
        assert r.json()["status"] == "queued"


class TestDecisions:
    async def test_request_changes_regenerates_srs_with_feedback(self, env: Env) -> None:
        pid = await env.create_project()
        await env.dispatch()
        first = await env.pending_approval(pid)
        r = await env.decide(first["id"], "request_changes", "Add due dates and reminders.")
        assert r.json()["status"] == "changes_requested"
        assert await env.dispatch() == ["interrupted"]

        second = await env.pending_approval(pid)
        assert second["id"] != first["id"]
        assert second["context"]["revision"] == 2
        revision = env.agents.calls(SKILL_SRS)[-1]
        assert revision.inputs["reviewer_feedback"] == "Add due dates and reminders."
        assert revision.inputs["previous_srs"]["title"] == "Team To-do"
        assert len(env.agents.calls(SKILL_ANALYZE)) == 1  # analysis is not redone
        assert await env.count(Artifact, Artifact.kind == "srs") == 2

        await env.decide(second["id"], "approve")
        assert await env.dispatch() == ["completed"]

    async def test_request_changes_needs_a_comment(self, env: Env) -> None:
        pid = await env.create_project()
        await env.dispatch()
        a = await env.pending_approval(pid)
        assert (await env.decide(a["id"], "request_changes", "  ")).status_code == 409

    async def test_reject_stops_and_blocks_project(self, env: Env) -> None:
        pid = await env.create_project()
        await env.dispatch()
        a = await env.pending_approval(pid)
        await env.decide(a["id"], "reject", "Out of scope for this quarter.")
        assert await env.dispatch() == ["completed"]
        wf = await env.workflow(pid)
        assert wf["outcome"] == "srs_rejected"
        assert env.agents.calls(SKILL_PLAN) == []
        async with env.db.sessionmaker() as s:
            project = await s.get(Project, uuid.UUID(pid))
            assert project is not None
            assert project.status == ProjectStatus.BLOCKED

    async def test_revision_limit_escalates(self, env: Env) -> None:
        env.settings.srs_max_revisions = 1
        pid = await env.create_project()
        await env.dispatch()
        await env.decide((await env.pending_approval(pid))["id"], "request_changes", "More detail.")
        await env.dispatch()
        await env.decide((await env.pending_approval(pid))["id"], "request_changes", "Still more.")
        assert await env.dispatch() == ["completed"]
        assert (await env.workflow(pid))["outcome"] == "srs_revision_limit"

    async def test_only_human_approvers_decide(
        self, env: Env, agent_headers: dict[str, str], viewer_headers: dict[str, str]
    ) -> None:
        pid = await env.create_project()
        await env.dispatch()
        a = await env.pending_approval(pid)
        assert (await env.decide(a["id"], "approve", headers=agent_headers)).status_code == 403
        assert (await env.decide(a["id"], "approve", headers=viewer_headers)).status_code == 403
        await make_user(env.db, "member@example.com", UserRole.MEMBER)
        member = await login(env.client, "member@example.com")
        assert (await env.decide(a["id"], "approve", headers=member)).status_code == 403
        await make_user(env.db, "approver@example.com", UserRole.APPROVER)
        approver = await login(env.client, "approver@example.com")
        assert (await env.decide(a["id"], "approve", headers=approver)).status_code == 200
        assert (await env.decide(a["id"], "reject", headers=approver)).status_code == 409  # already decided
        async with env.db.sessionmaker() as s:
            row = await s.get(Approval, uuid.UUID(a["id"]))
            assert row is not None
            assert row.status == ApprovalStatus.APPROVED

    async def test_decision_refused_when_workflow_is_not_waiting(self, env: Env) -> None:
        pid = await env.create_project()
        await env.dispatch()
        a = await env.pending_approval(pid)
        async with env.db.sessionmaker() as s, s.begin():
            await s.execute(update(WorkflowRun).values(status=WorkflowStatus.RUNNING))
        assert (await env.decide(a["id"], "approve")).status_code == 409


class TestFailures:
    async def test_failure_then_retry_resumes_from_checkpoint(self, env: Env) -> None:
        env.settings.srs_approval_required = False
        env.agents.handlers[SKILL_PLAN] = _raise(
            Fail("StructuredOutputError", "invalid WorkPlan after repair")
        )
        pid = await env.create_project()
        assert await env.dispatch() == ["failed"]
        wf = await env.workflow(pid)
        assert wf["status"] == "failed"
        assert "invalid WorkPlan" in wf["error"]
        failed = (
            await env.client.get(f"/api/v1/executions?project_id={pid}&status=failed", headers=env.admin)
        ).json()
        assert [(e["skill"], e["error_class"]) for e in failed] == [(SKILL_PLAN, "StructuredOutputError")]
        assert await env.count(LLMCall) == 3  # the failed attempt's usage is recorded too

        env.agents.handlers[SKILL_PLAN] = lambda r: _plan()
        r = await env.client.post(f"/api/v1/projects/{pid}/workflow/retry", headers=env.admin)
        assert r.status_code == 202
        assert await env.dispatch() == ["completed"]
        # analysis and SRS were not redone: the run continued from its checkpoint.
        assert (len(env.agents.calls(SKILL_ANALYZE)), len(env.agents.calls(SKILL_SRS))) == (1, 1)
        assert len(env.agents.calls(SKILL_PLAN)) == 2
        async with env.db.sessionmaker() as s:
            attempts = (
                await s.scalars(select(AgentExecution.attempt).where(AgentExecution.skill == SKILL_PLAN))
            ).all()
            assert sorted(attempts) == [1, 2]

    async def test_retry_only_from_failed(self, env: Env) -> None:
        pid = await env.create_project()
        r = await env.client.post(f"/api/v1/projects/{pid}/workflow/retry", headers=env.admin)
        assert r.status_code == 409

    async def test_transient_agent_failure_retried_in_node(self, env: Env) -> None:
        env.settings.srs_approval_required = False
        flaky = _Flaky(times=2)
        env.agents.handlers[SKILL_ANALYZE] = flaky
        await env.create_project()
        assert await env.dispatch() == ["completed"]
        assert flaky.calls == 3
        assert await env.count(AgentExecution, AgentExecution.status == ExecutionStatus.FAILED) == 2

    async def test_agent_unreachable_fails_after_retries(self, env: Env) -> None:
        env.agents.unreachable = True
        pid = await env.create_project()
        assert await env.dispatch() == ["failed"]
        assert "AgentUnavailable" in (await env.workflow(pid))["error"]
        assert await env.count(AgentExecution, AgentExecution.error_class == "AgentUnavailable") == 3

    async def test_budget_exhausted_stops_before_calling_the_agent(self, env: Env) -> None:
        pid = await env.create_project(budget_usd="1.00")
        async with env.db.sessionmaker() as s, s.begin():
            await s.execute(
                update(Project).where(Project.id == uuid.UUID(pid)).values(spent_usd=Decimal("1.00"))
            )
        assert await env.dispatch() == ["failed"]
        assert "BudgetExceeded" in (await env.workflow(pid))["error"]
        assert env.agents.requests == []

    async def test_remaining_budget_is_passed_to_the_agent(self, env: Env) -> None:
        await env.create_project(budget_usd="5.00")
        await env.dispatch()
        assert env.agents.requests[0].constraints.max_cost_usd == Decimal("5.00")

    async def test_no_agent_for_skill(self, env: Env, db: Database) -> None:
        async with db.sessionmaker() as s, s.begin():
            from app.persistence.models import AgentDefinition

            await s.execute(update(AgentDefinition).values(enabled=False))
        pid = await env.create_project()
        assert await env.dispatch() == ["failed"]
        assert "no enabled agent offers skill" in (await env.workflow(pid))["error"]


class TestIdempotencyAndRecovery:
    async def test_plan_node_replay_creates_nothing_twice(self, env: Env) -> None:
        env.settings.srs_approval_required = False
        pid = await env.create_project()
        await env.dispatch()
        async with env.db.sessionmaker() as s:
            run = await s.scalar(select(WorkflowRun))
            req = await s.scalar(select(Requirement))
            assert run is not None
            assert req is not None
        state: lifecycle.LifecycleState = {
            "project_id": pid,
            "run_id": str(run.id),
            "requirement_id": str(req.id),
            "srs": env.agents.handlers[SKILL_SRS](env.agents.requests[0]),
        }
        runtime = Runtime(context=env.runner.deps)
        for _ in range(2):  # replay the node twice
            out = await lifecycle.plan(state, runtime)
            assert out["tasks_created"] == 6
        assert await env.count(Task) == 6
        assert len(env.agents.calls(SKILL_PLAN)) == 1

    async def test_srs_approval_replay_reuses_the_pending_approval(self, env: Env) -> None:
        pid = await env.create_project()
        await env.dispatch()
        # A second resume attempt of the same interrupted node must not create another approval.
        async with env.db.sessionmaker() as s, s.begin():
            await s.execute(update(WorkflowRun).values(status=WorkflowStatus.QUEUED))
        assert await env.dispatch() == ["interrupted"]
        assert await env.count(Approval, Approval.project_id == uuid.UUID(pid)) == 1

    async def test_concurrent_run_is_refused_by_the_lock(self, env: Env) -> None:
        await env.create_project()
        async with env.db.sessionmaker() as s, s.begin():
            [run_id] = await wf_svc.claim_queued(s)
        async with exclusive(env.runner.redis, lock_name(run_id)) as held:
            assert held
            assert await env.runner.run(run_id) == "locked"
        assert await env.runner.run(run_id) == "interrupted"

    async def test_claim_is_exclusive(self, env: Env) -> None:
        await env.create_project()
        async with env.db.sessionmaker() as s, s.begin():
            first = await wf_svc.claim_queued(s)
        async with env.db.sessionmaker() as s, s.begin():
            second = await wf_svc.claim_queued(s)
        assert (len(first), second) == (1, [])

    async def test_stale_running_run_is_requeued(self, env: Env) -> None:
        await env.create_project()
        async with env.db.sessionmaker() as s, s.begin():
            [run_id] = await wf_svc.claim_queued(s)
            await s.execute(
                update(WorkflowRun)
                .values(updated_at=utcnow() - timedelta(hours=2))
                .execution_options(synchronize_session=False)
            )
        async with env.db.sessionmaker() as s, s.begin():
            stale = await wf_svc.stale_running(s, 1800)
            assert stale == [run_id]
            assert await wf_svc.requeue(s, run_id)
        assert await env.dispatch() == ["interrupted"]

    async def test_a2a_messages_have_unique_ids(self, env: Env) -> None:
        await env.create_project()
        await env.dispatch()
        async with env.db.sessionmaker() as s:
            ids = (await s.scalars(select(A2AMessage.message_id))).all()
        assert len(ids) == len(set(ids)) == 4


def _plan() -> dict[str, Any]:
    from tests.fakes.agents import work_plan

    return work_plan().model_dump(mode="json")


def _raise(exc: Exception) -> Any:
    def handler(_: Any) -> dict[str, Any]:
        raise exc

    return handler


class _Flaky:
    def __init__(self, times: int) -> None:
        self.left = times
        self.calls = 0

    def __call__(self, _: Any) -> dict[str, Any]:
        self.calls += 1
        if self.left:
            self.left -= 1
            raise Fail("LLMError", "OpenRouter rate limit reached", retryable=True)
        from tests.fakes.agents import analysis

        return analysis().model_dump(mode="json")
