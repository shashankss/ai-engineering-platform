"""Phase 4: asynchronous A2A delegation and lifecycle stages 5-7 (architecture → validation → approval).

Agents answer through the real callback endpoint (push notifications with per-task tokens); the reconciler,
retries, halt/retry, circuit breaker and the early-callback race are covered too.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import fakeredis
import pytest
from aiep_contracts.a2a import NOTIFICATION_TOKEN_HEADER, Task
from aiep_contracts.engineering import SKILL_API, SKILL_ARCH_VALIDATE, SKILL_ARCHITECTURE, SKILL_SCHEMA
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select, update

from app.core.circuit import CircuitBreaker
from app.domain.enums import A2ATaskState, ProjectStatus, WorkflowStatus
from app.persistence.base import utcnow
from app.persistence.models import A2ATask, AgentExecution, Artifact, Project, WorkflowRun
from app.services import delegation
from app.workflows.runner import WorkflowRunner
from tests.fakes.agents import ENGINEERING_URL, SUPERVISOR_URL, Fail, review
from tests.fakes.env import Env

pytestmark = pytest.mark.usefixtures("fast_retries")


def setup(e: Env, *, gate: bool = True, asynchronous: bool = True) -> None:
    e.settings.srs_approval_required = False
    e.settings.arch_approval_required = gate
    e.agents.async_mode = asynchronous


async def deliver(e: Env, *, token: str | None = None) -> list[int]:
    """The agents finish every pending task and POST it to our callback endpoint."""
    codes = []
    while e.agents.pending:
        p = e.agents.pending[0]
        task = e.agents.finish(p.task_id)
        assert p.push is not None
        path = p.push.url.split("://", 1)[1].split("/", 1)[1]
        r = await e.client.post(
            "/" + path, json=task.wire(), headers={NOTIFICATION_TOKEN_HEADER: token or p.push.token or ""}
        )
        codes.append(r.status_code)
    return codes


async def drive(e: Env) -> list[str]:
    """Dispatch and deliver callbacks until the run stops for something other than an agent."""
    trail: list[str] = []
    for _ in range(20):
        results = await e.dispatch()
        trail += results
        if not e.agents.pending:
            break
        assert await deliver(e) == [202]  # one agent task per step
    return trail


async def run_state(e: Env, pid: str) -> dict[str, Any]:
    return await e.workflow(pid)


class TestAsyncDelegation:
    async def test_architecture_stages_with_callbacks_and_approval(self, env: Env) -> None:
        setup(env)
        pid = await env.create_project()
        assert await env.dispatch() == ["interrupted"]
        wf = await run_state(env, pid)
        assert (wf["current_node"], wf["pending_interrupt"]["kind"]) == ("arch_wait", "a2a")
        assert wf["pending_interrupt"]["skill"] == SKILL_ARCHITECTURE
        assert env.agents.sent_to[-1] == ENGINEERING_URL + "/a2a"
        async with env.db.sessionmaker() as s:
            ex = await s.scalar(select(AgentExecution).where(AgentExecution.skill == SKILL_ARCHITECTURE))
            assert ex is not None
            assert ex.status.value == "waiting"
            project = await s.get(Project, uuid.UUID(pid))
            assert project is not None

        # Each callback completes one step and re-queues the run; nothing waits in worker memory.
        for skill in (SKILL_ARCHITECTURE, SKILL_SCHEMA, SKILL_API, SKILL_ARCH_VALIDATE):
            assert env.agents.pending[0].request.skill == skill
            assert await deliver(env) == [202]
            assert (await run_state(env, pid))["status"] == "queued"
            assert await env.dispatch() == ["interrupted"]

        wf = await run_state(env, pid)
        assert wf["current_node"] == "arch_approval"
        [approval] = [
            a for a in (await env.client.get("/api/v1/approvals?status=pending", headers=env.admin)).json()
        ]
        assert approval["type"] == "architecture"
        ctx = approval["context"]
        assert ctx["supervisor_verdict"] == "accept"
        for key in (
            "architecture_artifact_id",
            "schema_artifact_id",
            "api_artifact_id",
            "review_artifact_id",
        ):
            assert ctx[key]
        arch = (
            await env.client.get(
                f"/api/v1/artifacts/{ctx['architecture_artifact_id']}/content", headers=env.admin
            )
        ).json()
        assert arch["arch"]["components"][0]["name"] == "api"
        assert env.agents.sent_to[-1] == SUPERVISOR_URL + "/a2a"  # validation goes to the Supervisor
        async with env.db.sessionmaker() as s:
            project = await s.get(Project, uuid.UUID(pid))
            assert project is not None
            assert project.status == ProjectStatus.ARCHITECTURE

        assert (await env.decide(approval["id"], "approve")).status_code == 200
        assert await env.dispatch() == ["completed"]
        wf = await run_state(env, pid)
        assert (wf["status"], wf["outcome"]) == ("completed", "architecture_approved")
        async with env.db.sessionmaker() as s:
            project = await s.get(Project, uuid.UUID(pid))
            assert project is not None
            assert project.status == ProjectStatus.DEVELOPMENT
            linked = (await s.scalars(select(Artifact).where(Artifact.a2a_task_id.is_not(None)))).all()
            assert sorted(a.kind.value for a in linked) == ["api_spec", "architecture", "review", "schema"]

        # Execution History: the architecture execution links its artifact and A2A trail.
        execs = (await env.client.get(f"/api/v1/executions?project_id={pid}", headers=env.admin)).json()
        arch_ex = next(x for x in execs if x["skill"] == SKILL_ARCHITECTURE)
        detail = (await env.client.get(f"/api/v1/executions/{arch_ex['id']}", headers=env.admin)).json()
        assert [a["kind"] for a in detail["artifacts"]] == ["architecture"]
        assert detail["a2a_tasks"][0]["state"] == "completed"
        assert detail["status"] == "succeeded"

    async def test_callback_authentication_and_idempotency(self, env: Env) -> None:
        setup(env)
        await env.create_project()
        await env.dispatch()
        p = env.agents.pending[0]
        assert p.push is not None
        path = "/" + p.push.url.split("://", 1)[1].split("/", 1)[1]
        task = env.agents.finish(p.task_id)
        body = task.wire()
        assert (await env.client.post(path, json=body)).status_code == 401
        assert (
            await env.client.post(path, json=body, headers={NOTIFICATION_TOKEN_HEADER: "wrong"})
        ).status_code == 401
        other = "/api/v1/internal/a2a/callbacks/" + str(uuid.uuid4())
        assert (
            await env.client.post(other, json=body, headers={NOTIFICATION_TOKEN_HEADER: p.push.token or ""})
        ).status_code == 404
        h = {NOTIFICATION_TOKEN_HEADER: p.push.token or ""}
        assert (await env.client.post(path, json={"not": "a task"}, headers=h)).status_code == 400
        assert (
            await env.client.post(path, json={**body, "id": "someone-else"}, headers=h)
        ).status_code == 400
        assert (await env.client.post(path, json=body, headers=h)).status_code == 202
        dup = await env.client.post(path, json=body, headers=h)
        assert (dup.status_code, dup.json()["recorded"]) == (200, False)
        async with env.db.sessionmaker() as s:
            row = await s.scalar(select(A2ATask).where(A2ATask.remote_task_id == p.task_id))
            assert row is not None
            assert row.callback_token_hash != p.push.token  # only the hash is stored
            assert row.state == A2ATaskState.COMPLETED

    async def test_worker_restart_while_agent_works(self, env: Env) -> None:
        setup(env, gate=False)
        saver = InMemorySaver()  # stands in for the PostgreSQL checkpointer (see tests/integration)
        env.runner = WorkflowRunner(env.runner.deps, saver, fakeredis.FakeAsyncRedis())
        pid = await env.create_project()
        assert await env.dispatch() == ["interrupted"]
        env.runner = WorkflowRunner(env.runner.deps, saver, fakeredis.FakeAsyncRedis())  # "restarted" worker
        await drive(env)
        wf = await run_state(env, pid)
        assert (wf["status"], wf["outcome"]) == ("completed", "architecture_approved")
        assert len(env.agents.calls(SKILL_ARCHITECTURE)) == 1

    async def test_submit_is_idempotent_per_step(self, env: Env) -> None:
        setup(env)
        pid = uuid.UUID(await env.create_project())
        kw: dict[str, Any] = dict(
            project_id=pid,
            skill=SKILL_ARCHITECTURE,
            inputs={"srs": {}},
            workflow_node="arch",
            key="k-1",
            callback_base_url="http://api:8000",
        )
        first = await delegation.submit(env.db.sessionmaker, env.agents, **kw)
        again = await delegation.submit(env.db.sessionmaker, env.agents, **kw)
        assert first == again
        assert len(env.agents.calls(SKILL_ARCHITECTURE)) == 1


class TestReviewLoops:
    async def test_supervisor_revise_verdict_loops_back_with_findings(self, env: Env) -> None:
        setup(env, asynchronous=False)
        verdicts = iter(["revise", "accept"])
        env.agents.handlers[SKILL_ARCH_VALIDATE] = lambda r: review(next(verdicts)).model_dump(mode="json")
        pid = await env.create_project()
        assert await env.dispatch() == ["interrupted"]  # at the human architecture approval
        archs = env.agents.calls(SKILL_ARCHITECTURE)
        assert len(archs) == 2
        assert "No auth" in archs[1].inputs["feedback"]
        assert archs[1].inputs["previous"]["overview"].startswith("Modular monolith")
        assert await env.count(Artifact, Artifact.kind == "architecture") == 2
        approval = await env.pending_approval(pid)
        assert approval["context"]["revision"] == 2

    async def test_auto_revision_limit_hands_over_to_human(self, env: Env) -> None:
        setup(env, asynchronous=False)
        env.agents.handlers[SKILL_ARCH_VALIDATE] = lambda r: review("revise").model_dump(mode="json")
        pid = await env.create_project()
        assert await env.dispatch() == ["interrupted"]
        assert len(env.agents.calls(SKILL_ARCH_VALIDATE)) == 3  # first + 2 auto revisions
        approval = await env.pending_approval(pid)
        assert (approval["context"]["supervisor_verdict"], approval["context"]["findings"]) == ("revise", 1)

    async def test_architect_requests_changes_then_rejects(self, env: Env) -> None:
        setup(env, asynchronous=False)
        pid = await env.create_project()
        await env.dispatch()
        first = await env.pending_approval(pid)
        await env.decide(first["id"], "request_changes", "Use event sourcing for audit.")
        assert await env.dispatch() == ["interrupted"]
        assert "Use event sourcing" in env.agents.calls(SKILL_ARCHITECTURE)[-1].inputs["feedback"]
        second = await env.pending_approval(pid)
        assert second["context"]["revisions_left"] == 2
        await env.decide(second["id"], "reject", "Not viable.")
        assert await env.dispatch() == ["completed"]
        assert (await run_state(env, pid))["outcome"] == "architecture_rejected"
        async with env.db.sessionmaker() as s:
            project = await s.get(Project, uuid.UUID(pid))
            assert project is not None
            assert project.status == ProjectStatus.BLOCKED


class TestFailuresAndRecovery:
    async def test_permanent_failure_halts_then_person_retries(self, env: Env) -> None:
        setup(env, gate=False, asynchronous=False)
        env.agents.handlers[SKILL_SCHEMA] = _raise(Fail("StructuredOutputError", "invalid SchemaDesign"))
        pid = await env.create_project()
        assert await env.dispatch() == ["failed"]
        wf = await run_state(env, pid)
        assert wf["error"] == "DelegationFailed: schema: StructuredOutputError: invalid SchemaDesign"
        env.agents.handlers[SKILL_SCHEMA] = lambda r: _schema()
        assert (
            await env.client.post(f"/api/v1/projects/{pid}/workflow/retry", headers=env.admin)
        ).status_code == 202
        assert await env.dispatch() == ["completed"]
        assert len(env.agents.calls(SKILL_ARCHITECTURE)) == 1  # earlier steps not redone
        assert len(env.agents.calls(SKILL_SCHEMA)) == 2

    async def test_retryable_failure_resubmits_in_graph(self, env: Env) -> None:
        setup(env, gate=False, asynchronous=False)
        calls = {"n": 0}

        def flaky(r: Any) -> dict[str, Any]:
            calls["n"] += 1
            if calls["n"] == 1:
                raise Fail("LLMError", "rate limited", retryable=True)
            return _api()

        env.agents.handlers[SKILL_API] = flaky
        pid = await env.create_project()
        assert await env.dispatch() == ["completed"]
        assert calls["n"] == 2
        assert (await run_state(env, pid))["outcome"] == "architecture_approved"

    async def test_reconciler_completes_task_whose_callback_was_lost(self, env: Env) -> None:
        setup(env)
        pid = await env.create_project()
        await env.dispatch()
        p = env.agents.pending[0]
        finished = env.agents.finish(p.task_id)

        async def get_task(url: str, task_id: str) -> Task:
            return finished

        env.agents.get_task = get_task  # type: ignore[method-assign]
        await _age_a2a_tasks(env)
        counts = await delegation.reconcile(env.db.sessionmaker, env.agents, older_than_seconds=30)
        assert counts == {"checked": 1, "completed": 1, "lost": 0}
        assert (await run_state(env, pid))["status"] == "queued"
        assert await env.dispatch() == ["interrupted"]  # moved on to the schema step

    async def test_reconciler_marks_lost_task_and_run_resubmits(self, env: Env) -> None:
        setup(env)
        pid = await env.create_project()
        await env.dispatch()
        env.agents.forget = True  # the agent restarted and lost its in-memory tasks
        lost = env.agents.pending.pop()
        await _age_a2a_tasks(env)
        counts = await delegation.reconcile(env.db.sessionmaker, env.agents, older_than_seconds=30)
        assert counts["lost"] == 1
        assert await env.dispatch() == ["interrupted"]  # retryable: resubmitted, waiting again
        assert len(env.agents.calls(SKILL_ARCHITECTURE)) == 2
        assert env.agents.pending[0].task_id != lost.task_id
        assert (await run_state(env, pid))["current_node"] == "arch_wait"

    async def test_callback_before_interrupt_is_recorded_requeues(self, env: Env) -> None:
        """The agent may call back after the node interrupted but before the runner recorded it."""
        setup(env)
        await env.create_project()
        await env.dispatch()
        async with env.db.sessionmaker() as s, s.begin():
            run = await s.scalar(select(WorkflowRun))
            assert run is not None
            pending, run_id = dict(run.pending_interrupt or {}), run.id
            run.status = WorkflowStatus.RUNNING  # runner still busy
        p = env.agents.pending[0]
        assert await delegation.complete(
            env.db.sessionmaker, uuid.UUID(pending["a2a_task_id"]), env.agents.finish(p.task_id)
        )
        await env.runner._finish(run_id, WorkflowStatus.INTERRUPTED, pending=pending, node="arch_wait")
        async with env.db.sessionmaker() as s:
            run = await s.get(WorkflowRun, run_id)
            assert run is not None
            assert run.status == WorkflowStatus.QUEUED

    async def test_circuit_breaker_opens_after_repeated_failures(self, env: Env) -> None:
        setup(env, gate=False)
        redis = fakeredis.FakeAsyncRedis()
        env.runner.deps.redis = redis
        env.settings.circuit_breaker_threshold = 2
        env.agents.unreachable = True
        await env.create_project()
        # analyze is blocking (Supervisor); unblock it and make only the engineering sends fail.
        env.agents.unreachable = False
        original = env.agents.send

        async def send(url: str, request: Any, **kw: Any) -> Task:
            if url.startswith(ENGINEERING_URL):
                from app.integrations.a2a.port import AgentClientError

                raise AgentClientError("connection refused")
            return await original(url, request, **kw)

        env.agents.send = send  # type: ignore[method-assign]
        env.agents.async_mode = False
        assert await env.dispatch() == ["failed"]
        assert await CircuitBreaker(redis, "engineering-agent").state() == "open"
        async with env.db.sessionmaker() as s:
            classes = (
                await s.scalars(
                    select(AgentExecution.error_class).where(AgentExecution.skill == SKILL_ARCHITECTURE)
                )
            ).all()
        assert sorted(classes) == ["AgentUnavailable", "AgentUnavailable", "CircuitOpen"]
        agents = (await env.client.get("/api/v1/agents", headers=env.admin)).json()
        assert {a["name"]: a["circuit"] for a in agents}["supervisor-agent"] == "closed"


class TestCircuitBreaker:
    async def test_states(self) -> None:
        cb = CircuitBreaker(fakeredis.FakeAsyncRedis(), "x", threshold=2, cooldown_seconds=60)
        assert await cb.allow()
        await cb.record_failure()
        assert await cb.state() == "closed"
        await cb.record_failure()
        assert await cb.state() == "open"
        assert not await cb.allow()
        await cb.record_success()
        assert await cb.state() == "closed"

    async def test_half_open_after_cooldown(self) -> None:
        cb = CircuitBreaker(fakeredis.FakeAsyncRedis(), "x", threshold=1, cooldown_seconds=0)
        await cb.record_failure()
        assert await cb.state() == "half_open"
        assert await cb.allow()


async def _age_a2a_tasks(e: Env) -> None:
    async with e.db.sessionmaker() as s, s.begin():
        await s.execute(update(A2ATask).values(last_event_at=utcnow() - timedelta(minutes=10)))


def _raise(exc: Exception) -> Any:
    def handler(_: Any) -> dict[str, Any]:
        raise exc

    return handler


def _schema() -> dict[str, Any]:
    from tests.fakes.agents import schema_design

    return schema_design().model_dump(mode="json")


def _api() -> dict[str, Any]:
    from tests.fakes.agents import api_design

    return api_design().model_dump(mode="json")
