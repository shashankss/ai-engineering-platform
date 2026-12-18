"""Phase 7: several projects at once. Per-agent concurrency limit (AGENT_MAX_INFLIGHT), first come first
served across projects, and every project still completes its full lifecycle."""

from __future__ import annotations

from collections import Counter

import pytest
from aiep_contracts.a2a import NOTIFICATION_TOKEN_HEADER
from sqlalchemy import func, select

from app.domain.enums import ExecutionStatus, TaskKind, TaskStatus
from app.integrations.github.port import CIResult
from app.persistence.models import (
    AgentDefinition,
    AgentExecution,
    AuditEvent,
    Project,
    PullRequest,
    Task,
)
from app.services import delegation
from app.services import development as dev_svc
from tests.fakes.devenv import Dev, make_dev
from tests.fakes.env import Env

pytestmark = pytest.mark.usefixtures("fast_retries")


@pytest.fixture
def q(env: Env) -> Dev:
    d = make_dev(env, qa=True)
    s = env.settings
    for gate in (
        "code_review_approval_required",
        "release_approval_required",
        "deployment_approval_required",
    ):
        setattr(s, gate, False)  # the humans are tested elsewhere; here: throughput and fairness
    s.agent_max_inflight = 1
    env.agents.async_mode = True  # agents answer later, through their push callback
    return d


async def active_per_agent(e: Env) -> dict[str, int]:
    async with e.db.sessionmaker() as s:
        rows = (
            await s.execute(
                select(AgentDefinition.name, func.count())
                .join(AgentExecution, AgentExecution.agent_id == AgentDefinition.id)
                .where(AgentExecution.status.in_((ExecutionStatus.RUNNING, ExecutionStatus.WAITING)))
                .group_by(AgentDefinition.name)
            )
        ).all()
    return {name: int(n) for name, n in rows}


async def deliver_one(e: Env) -> bool:
    """The oldest pending agent task finishes and the agent calls back."""
    if not e.agents.pending:
        return False
    p = e.agents.pending[0]
    task = e.agents.finish(p.task_id)
    assert p.push is not None
    path = "/" + p.push.url.split("://", 1)[1].split("/", 1)[1]
    r = await e.client.post(path, json=task.wire(), headers={NOTIFICATION_TOKEN_HEADER: p.push.token or ""})
    assert r.status_code in (200, 202), r.text
    return True


async def ci_green(d: Dev) -> None:
    async with d.env.db.sessionmaker() as s:
        for pr in (await s.scalars(select(PullRequest))).all():
            d.github.ci.setdefault(pr.head_sha, CIResult("success", 1, 0))
    await dev_svc.poll_ci(d.env.db.sessionmaker, d.github, min_interval_seconds=0, timeout_minutes=60)


async def test_three_projects_at_once_share_agents_fairly_and_all_complete(q: Dev) -> None:
    e = q.env
    pids = [await e.create_project(name=f"Concurrent {i}") for i in range(3)]
    peak: Counter[str] = Counter()
    for _ in range(400):
        await e.dispatch()
        for agent, n in (await active_per_agent(e)).items():
            peak[agent] = max(peak[agent], n)
            assert n <= 1, f"{agent} had {n} delegated tasks at once"
        if not await deliver_one(e):
            await ci_green(q)
            await delegation.wake_all_free(e.db.sessionmaker, e.settings.agent_max_inflight)
        states = [await e.workflow(p) for p in pids]
        if all(w["status"] == "completed" for w in states):
            break
    else:
        raise AssertionError(
            f"not all projects finished: {[(w['status'], w['current_node']) for w in states]}"
        )

    assert [w["outcome"] for w in states] == ["completed"] * 3
    assert peak["engineering-agent"] == 1  # the limit was reached and held
    async with e.db.sessionmaker() as s:
        projects = (await s.scalars(select(Project).where(Project.name.like("Concurrent %")))).all()
        assert {p.status.value for p in projects} == {"completed"}
        tasks = (await s.scalars(select(Task).where(Task.kind == TaskKind.TASK))).all()
        assert len(tasks) == 6
        assert all(t.status == TaskStatus.DONE for t in tasks)
        prs = (await s.scalars(select(PullRequest))).all()
        assert sorted(p.state.value for p in prs) == ["merged"] * 6
        woken = (
            await s.scalars(
                select(AuditEvent).where(
                    AuditEvent.event_type == "workflow.resumed",
                    AuditEvent.payload["reason"].as_string() == "agent_slot_free",
                )
            )
        ).all()
        assert woken, "steps waited for a free agent slot and were woken"
        assert {ev.project_id for ev in woken} <= {p.id for p in projects}
    assert len(q.github.merged) == 6


async def test_waiting_order_is_first_come_first_served(q: Dev) -> None:
    from app.domain.enums import WorkflowStatus
    from app.persistence.models import WorkflowRun

    e = q.env
    from app.persistence.models import User

    async with e.db.sessionmaker() as s, s.begin():
        owner = await s.scalar(select(User.id).limit(1))
        runs = []
        for i, since in enumerate(["2026-12-19T10:00:02", "2026-12-19T10:00:01", "2026-12-19T10:00:03"]):
            p = Project(name=f"P{i}", slug=f"p{i}", owner_id=owner)
            s.add(p)
            await s.flush()
            r = WorkflowRun(
                project_id=p.id,
                graph_name="lifecycle",
                thread_id=f"t{i}",
                status=WorkflowStatus.INTERRUPTED,
                pending_interrupt={"kind": "agent_busy", "agent": "engineering-agent", "since": since},
            )
            s.add(r)
            runs.append(r)
        await s.flush()
        assert await delegation.wake_busy(s, "engineering-agent", slots=1) == 1
        assert [r.status for r in runs] == [
            WorkflowStatus.INTERRUPTED,
            WorkflowStatus.QUEUED,
            WorkflowStatus.INTERRUPTED,
        ]
        assert await delegation.wake_busy(s, "engineering-agent", slots=2) == 2
        assert await delegation.wake_busy(s, "supervisor-agent", slots=5) == 0


async def test_missed_wakeup_is_repaired(q: Dev) -> None:
    """Seen live with 3 projects: the agent's result is recorded while the run is still finishing its step, so
    the completion handler finds no waiting run; then the run records its interrupt. The recovery sweep finds
    the run waiting for a task that already finished and re-queues it."""
    import uuid

    from sqlalchemy import update

    from app.domain.enums import WorkflowStatus
    from app.persistence.models import WorkflowRun
    from app.services import workflows as wf_svc

    e = q.env
    pid = await e.create_project()
    await e.dispatch()
    w = await e.workflow(pid)
    assert w["pending_interrupt"]["kind"] == "a2a", w
    first_skill = w["pending_interrupt"]["skill"]
    run_id = uuid.UUID(w["id"])
    async with e.db.sessionmaker() as s, s.begin():  # the run is still finishing its step...
        await s.execute(
            update(WorkflowRun).where(WorkflowRun.id == run_id).values(status=WorkflowStatus.RUNNING)
        )
    p = e.agents.pending.pop(0)
    assert await delegation.complete(  # ...when the agent's result is recorded: nobody to wake
        e.db.sessionmaker,
        uuid.UUID(w["pending_interrupt"]["a2a_task_id"]),
        e.agents.result(p.task_id, p.request),
    )
    async with e.db.sessionmaker() as s, s.begin():  # then the run records its interrupt (the old race)
        await s.execute(
            update(WorkflowRun).where(WorkflowRun.id == run_id).values(status=WorkflowStatus.INTERRUPTED)
        )
    async with e.db.sessionmaker() as s, s.begin():
        assert await wf_svc.wake_orphaned(s) == [run_id]
    async with e.db.sessionmaker() as s, s.begin():
        assert await wf_svc.wake_orphaned(s) == []  # once only
    await e.dispatch()
    w = await e.workflow(pid)
    assert w["pending_interrupt"]["skill"] != first_skill  # it moved on to the next step
