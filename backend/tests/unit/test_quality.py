"""Phase 6: QA, rework, Supervisor code review, human approvals (incl. roles and expiry), merge, release,
close, and the audit trail of a full lifecycle (stages 1-17)."""

from __future__ import annotations

import itertools
from collections import Counter
from datetime import timedelta
from typing import Any

import pytest
from aiep_contracts.quality import SKILL_CODE_REVIEW, SKILL_DELIVERABLE, SKILL_FIX
from sqlalchemy import select, update

from app.domain.enums import ApprovalStatus, CIStatus, ProjectStatus, TaskKind, TaskStatus, UserRole
from app.integrations.github.port import CIResult, GitHubError
from app.persistence.base import utcnow
from app.persistence.models import (
    Approval,
    Artifact,
    AuditEvent,
    Project,
    PullRequest,
    Task,
    TestRun,
)
from app.services import approvals as approval_svc
from app.services import development as dev_svc
from tests.conftest import login, make_user
from tests.fakes.agents import Fail, code_review, deliverable
from tests.fakes.devenv import Dev, make_dev
from tests.fakes.env import Env

pytestmark = pytest.mark.usefixtures("fast_retries")


@pytest.fixture
def q(env: Env) -> Dev:
    return make_dev(env, qa=True)


async def set_ci(d: Dev, status: str, failed: int = 0) -> PullRequest:
    """GitHub reports CI for the current PR head; the poller picks it up."""
    pr = await d.pr("")
    d.github.ci[pr.head_sha] = CIResult(status, 3, failed)  # type: ignore[arg-type]
    await dev_svc.poll_ci(d.env.db.sessionmaker, d.github, min_interval_seconds=0, timeout_minutes=60)
    return pr


async def pending(d: Dev, pid: str, kind: str) -> dict[str, Any]:
    r = await d.env.client.get(f"/api/v1/approvals?status=pending&project_id={pid}", headers=d.env.admin)
    items = [a for a in r.json() if a["type"] == kind]
    assert len(items) == 1, r.json()
    return dict(items[0])


async def decide(
    d: Dev,
    pid: str,
    kind: str,
    decision: str = "approve",
    comment: str | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    a = await pending(d, pid, kind)
    return await d.env.decide(a["id"], decision, comment, headers=headers)


async def through_task(d: Dev, pid: str) -> None:
    """One task from CI to merge: CI passes, the Supervisor approves, a person approves the code review."""
    wf = await d.run(pid)
    assert wf["pending_interrupt"]["kind"] == "ci", wf
    await set_ci(d, "success")
    wf = await d.run(pid)
    assert wf["pending_interrupt"]["type"] == "code_review", wf
    assert (await decide(d, pid, "code_review")).status_code == 200


# --------------------------------------------------------------------------- stages 1-17


async def test_full_lifecycle_with_human_approvals(q: Dev) -> None:
    e = q.env
    e.settings.srs_approval_required = True
    e.settings.arch_approval_required = True
    pid = await e.create_project()
    await q.run(pid)
    assert (await decide(q, pid, "srs")).status_code == 200
    await q.run(pid)
    assert (await decide(q, pid, "architecture")).status_code == 200

    await through_task(q, pid)  # T-1.1.1 Task schema
    await through_task(q, pid)  # T-1.1.2 Task API (ready once its dependency is done)
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "release", wf
    rel = await pending(q, pid, "release")
    assert (rel["context"]["supervisor_verdict"], rel["context"]["pull_requests"]) == ("ready", 2)
    assert (await decide(q, pid, "release")).status_code == 200
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "deployment", wf
    assert (await decide(q, pid, "deployment")).status_code == 200
    wf = await q.run(pid)
    assert (wf["status"], wf["outcome"]) == ("completed", "completed")

    async with e.db.sessionmaker() as s:
        project = await s.get(Project, uuid_of(pid))
        assert project is not None
        assert project.status == ProjectStatus.COMPLETED
        tasks = (await s.scalars(select(Task).where(Task.project_id == project.id))).all()
        by_title = {t.title: t for t in tasks}
        assert by_title["Task schema"].status == TaskStatus.DONE
        assert by_title["Task API"].status == TaskStatus.DONE
        assert by_title["Create tasks"].status == TaskStatus.DONE  # story rolled up
        assert by_title["Tasks"].status == TaskStatus.DONE  # epic rolled up
        prs = (await s.scalars(select(PullRequest))).all()
        assert sorted(p.state.value for p in prs) == ["merged", "merged"]
        kinds = Counter(
            a.kind.value
            for a in (await s.scalars(select(Artifact).where(Artifact.project_id == project.id))).all()
        )
        assert kinds["deploy_doc"] == 1
        assert kinds["review"] >= 4  # architecture review, 2 code reviews, deliverable report
        approvals = (
            await s.scalars(
                select(Approval).where(Approval.project_id == project.id).order_by(Approval.created_at)
            )
        ).all()
        assert [a.type.value for a in approvals] == [
            "srs",
            "architecture",
            "code_review",
            "code_review",
            "release",
            "deployment",
        ]
        assert all(a.status == ApprovalStatus.APPROVED and a.decided_by is not None for a in approvals)
    assert [n for n, _ in q.github.merged] == [
        1,
        2,
    ]  # merged only after the human approval, pinned to the head

    await assert_audit_complete(e, pid)


def uuid_of(pid: str) -> Any:
    import uuid

    return uuid.UUID(pid)


async def assert_audit_complete(e: Env, pid: str) -> None:
    """Every state transition of the run left an audit event."""
    project_id = uuid_of(pid)
    async with e.db.sessionmaker() as s:
        events = (
            await s.scalars(
                select(AuditEvent).where(AuditEvent.project_id == project_id).order_by(AuditEvent.id)
            )
        ).all()
        by_type = Counter(ev.event_type for ev in events)
        approvals = (await s.scalars(select(Approval).where(Approval.project_id == project_id))).all()
        tasks = (await s.scalars(select(Task).where(Task.project_id == project_id))).all()
        runs = (
            await s.scalars(
                select(TestRun).join(Task, Task.id == TestRun.task_id).where(Task.project_id == project_id)
            )
        ).all()
        prs = (await s.scalars(select(PullRequest))).all()
    assert by_type["approval.requested"] == len(approvals) == by_type["approval.decided"]
    assert by_type["testrun.completed"] == len(runs)
    assert by_type["github.pr_opened"] == len(prs)
    assert by_type["github.pr_merged"] == sum(1 for p in prs if p.state.value == "merged")
    assert by_type["task.created"] == len(tasks)
    # each task's status history is a chain of task.status_changed events ending in its current status
    for t in tasks:
        changes = [
            ev.payload for ev in events if ev.event_type == "task.status_changed" and ev.entity_id == t.id
        ]
        if t.status != TaskStatus.NEW:
            assert changes, f"{t.title} changed status without an event"
            assert changes[-1]["to"] == t.status.value
            for a, b in itertools.pairwise(changes):
                assert a["to"] == b["from"]
    # the project went draft -> ... -> completed, one event per step
    steps = [ev.payload for ev in events if ev.event_type == "project.status_changed"]
    assert steps[-1]["to"] == "completed"
    for a, b in itertools.pairwise(steps):
        assert a["to"] == b["from"]
    assert by_type["project.completed"] == 1
    assert by_type["workflow.completed"] == 1


# --------------------------------------------------------------------------- rework loop


async def test_ci_failure_becomes_a_bug_and_a_fix_round(q: Dev) -> None:
    e = q.env
    pid = await q.project_at_ci()
    first = await set_ci(q, "failure", failed=1)
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["kind"] == "ci"  # fixed and pushed again: waiting for CI on the new commit
    (fix,) = e.agents.calls(SKILL_FIX)
    assert "assert 1 == 2" in fix.inputs["feedback"]
    assert "CI failed on PR #1" in fix.inputs["feedback"]
    second = await q.pr(pid)
    assert second.number == first.number  # same PR, new head
    assert second.head_sha != first.head_sha
    assert second.ci_status == CIStatus.PENDING
    async with e.db.sessionmaker() as s:
        bug = await s.scalar(select(Task).where(Task.kind == TaskKind.BUG))
        assert bug is not None
        assert bug.status == TaskStatus.IN_PROGRESS
        assert bug.jira_sync_dirty  # goes to Jira (a sub-task of the story)
        parent = await s.get(Task, bug.parent_id)
        assert parent is not None
        assert parent.title == "Task schema"
    await set_ci(q, "success")
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "code_review"
    await decide(q, pid, "code_review")
    await q.run(pid)
    async with e.db.sessionmaker() as s:
        bug = await s.scalar(select(Task).where(Task.kind == TaskKind.BUG))
        assert bug is not None
        assert bug.status == TaskStatus.DONE  # fixed by the merged change
        qa = (await s.scalars(select(AuditEvent).where(AuditEvent.event_type == "task.qa_completed"))).all()
        assert [ev.payload["verdict"] for ev in qa][:2] == ["fail", "pass"]


async def test_rework_limit_escalates_to_a_person(q: Dev) -> None:
    e = q.env
    e.settings.rework_max_attempts = 1
    pid = await q.project_at_ci()
    await set_ci(q, "failure", 1)
    await q.run(pid)  # one fix round
    await set_ci(q, "failure", 1)
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "intervention", wf
    a = await pending(q, pid, "intervention")
    assert "fix attempts" in a["context"]["reason"]
    assert a["requested_by"] == "platform"
    assert (await decide(q, pid, "intervention", "reject")).status_code == 200
    wf = await q.run(pid)
    # the task is blocked; its dependent cannot start, so the run moves on to the release review
    assert wf["pending_interrupt"]["type"] == "release", wf
    async with e.db.sessionmaker() as s:
        t = await s.scalar(select(Task).where(Task.title == "Task schema"))
        assert t is not None
        assert t.status == TaskStatus.BLOCKED
    req = e.agents.calls(SKILL_DELIVERABLE)[0]
    assert {x["title"]: x["status"] for x in req.inputs["tasks"]}["Task schema"] == "blocked"


async def test_intervention_retry_gives_a_fresh_fix_budget(q: Dev) -> None:
    e = q.env
    e.settings.rework_max_attempts = 1
    pid = await q.project_at_ci()
    await set_ci(q, "failure", 1)
    await q.run(pid)
    await set_ci(q, "failure", 1)
    await q.run(pid)
    await decide(q, pid, "intervention", "request_changes", "The test fixture is wrong; fix the fixture")
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["kind"] == "ci"
    assert "fix the fixture" in e.agents.calls(SKILL_FIX)[-1].inputs["feedback"]


# --------------------------------------------------------------------------- review


async def test_supervisor_requests_changes_then_approves(q: Dev) -> None:
    e = q.env
    verdicts = iter(["request_changes", "approve"])
    e.agents.handlers[SKILL_CODE_REVIEW] = lambda r: code_review(next(verdicts)).model_dump(mode="json")
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["kind"] == "ci"  # review -> fix -> push -> CI again
    assert "No validation" in e.agents.calls(SKILL_FIX)[0].inputs["feedback"]
    review_req = e.agents.calls(SKILL_CODE_REVIEW)[0]
    assert review_req.inputs["files"][0]["patch"] == "+class Task: ..."  # the diff, given as data
    await set_ci(q, "success")
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "code_review"
    assert len(e.agents.calls(SKILL_CODE_REVIEW)) == 2


async def test_auto_review_rounds_are_bounded(q: Dev) -> None:
    e = q.env
    e.settings.review_max_auto_rounds = 0
    e.agents.handlers[SKILL_CODE_REVIEW] = lambda r: code_review("request_changes").model_dump(mode="json")
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "code_review"  # the human decides anyway
    assert (await pending(q, pid, "code_review"))["context"]["supervisor_verdict"] == "request_changes"
    assert e.agents.calls(SKILL_FIX) == []


async def test_security_findings_need_an_admin(q: Dev) -> None:
    e = q.env
    e.agents.handlers[SKILL_CODE_REVIEW] = lambda r: code_review("approve", security=True).model_dump(
        mode="json"
    )
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "security", wf
    a = await pending(q, pid, "security")
    assert a["context"]["security_findings"][0]["description"] == "Hard-coded secret"
    await make_user(e.db, "approver@example.com", UserRole.APPROVER)
    approver = await login(e.client, "approver@example.com")
    r = await e.decide(a["id"], "approve", headers=approver)
    assert r.status_code == 403
    assert "admin" in r.text
    assert (await e.decide(a["id"], "approve")).status_code == 200  # admin
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "code_review"
    assert (
        await decide(q, pid, "code_review", headers=approver)
    ).status_code == 200  # approvers may do this one


async def test_human_requests_changes_on_the_code_review(q: Dev) -> None:
    e = q.env
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    await q.run(pid)
    r = await decide(q, pid, "code_review", "request_changes", "Rename create() to add_task()")
    assert r.status_code == 200
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["kind"] == "ci"
    assert "Rename create() to add_task()" in e.agents.calls(SKILL_FIX)[0].inputs["feedback"]
    assert q.github.merged == []


async def test_rejected_code_review_blocks_the_task_without_merging(q: Dev) -> None:
    e = q.env
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    await q.run(pid)
    await decide(q, pid, "code_review", "reject")
    await q.run(pid)
    assert q.github.merged == []
    async with e.db.sessionmaker() as s:
        t = await s.scalar(select(Task).where(Task.title == "Task schema"))
        assert t is not None
        assert t.status == TaskStatus.BLOCKED


async def test_merge_conflict_escalates_and_retries(q: Dev) -> None:
    e = q.env
    q.github.merge_error = GitHubError("GitHub 405: Pull Request is not mergeable", status=405)
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    await q.run(pid)
    await decide(q, pid, "code_review")
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "intervention", wf
    assert "not mergeable" in (await pending(q, pid, "intervention"))["context"]["reason"]
    await decide(q, pid, "intervention")  # resolved on GitHub; try again
    await q.run(pid)
    assert [n for n, _ in q.github.merged] == [1]
    async with e.db.sessionmaker() as s:
        assert (
            await s.scalars(select(AuditEvent).where(AuditEvent.event_type == "github.pr_merge_failed"))
        ).all()


async def test_without_auto_merge_the_task_waits_in_review(q: Dev) -> None:
    e = q.env
    e.settings.merge_on_approval = False
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    await q.run(pid)
    await decide(q, pid, "code_review")
    await q.run(pid)
    assert q.github.merged == []
    async with e.db.sessionmaker() as s:
        t = await s.scalar(select(Task).where(Task.title == "Task schema"))
        assert t is not None
        assert t.status == TaskStatus.IN_REVIEW


# --------------------------------------------------------------------------- release


async def test_release_changes_requested_returns_to_development(q: Dev) -> None:
    e = q.env
    e.agents.handlers[SKILL_DELIVERABLE] = lambda r: deliverable("not_ready").model_dump(mode="json")
    pid = await q.project_at_ci()
    async with e.db.sessionmaker() as s:  # pretend the only other task is out of scope
        await s.execute(update(Task).where(Task.title == "Task API").values(status=TaskStatus.CANCELLED))
        await s.commit()
    await set_ci(q, "success")
    await q.run(pid)
    await decide(q, pid, "code_review")
    wf = await q.run(pid)
    rel = await pending(q, pid, "release")
    assert rel["context"]["gaps"] == ["FR-2 is not delivered"]
    await decide(q, pid, "release", "request_changes", "Deliver FR-2 first")
    wf = await q.run(pid)
    assert (wf["status"], wf["outcome"]) == ("completed", "release_changes_requested")
    async with e.db.sessionmaker() as s:
        p = await s.get(Project, uuid_of(pid))
        assert p is not None
        assert p.status == ProjectStatus.DEVELOPMENT


async def test_deployment_needs_an_admin_and_can_be_declined(q: Dev) -> None:
    e = q.env
    e.settings.code_review_approval_required = False
    e.settings.release_approval_required = False
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    await q.run(pid)  # task 1 merged without a human code review (gate off)
    await set_ci(q, "success")
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "deployment", wf
    await make_user(e.db, "approver@example.com", UserRole.APPROVER)
    approver = await login(e.client, "approver@example.com")
    assert (await decide(q, pid, "deployment", headers=approver)).status_code == 403
    await decide(q, pid, "deployment", "reject")
    wf = await q.run(pid)
    assert wf["outcome"] == "deployment_not_approved"
    async with e.db.sessionmaker() as s:
        assert (await s.scalars(select(Artifact).where(Artifact.kind == "deploy_doc"))).all() == []


# --------------------------------------------------------------------------- governance


async def test_approvals_expire(q: Dev) -> None:
    e = q.env
    e.settings.approval_ttl_hours = 1
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    await q.run(pid)
    a = await pending(q, pid, "code_review")
    assert a["due_at"] is not None
    async with e.db.sessionmaker() as s, s.begin():
        assert await approval_svc.expire_due(s) == []  # not due yet
        await s.execute(update(Approval).values(due_at=utcnow() - timedelta(minutes=1)))
    async with e.db.sessionmaker() as s, s.begin():
        expired = await approval_svc.expire_due(s)
    assert [str(x) for x in expired] == [a["id"]]
    assert (await e.decide(a["id"], "approve")).status_code == 409  # too late
    await q.run(pid)
    async with e.db.sessionmaker() as s:
        t = await s.scalar(select(Task).where(Task.title == "Task schema"))
        assert t is not None
        assert t.status == TaskStatus.BLOCKED
        assert (await s.scalars(select(AuditEvent).where(AuditEvent.event_type == "approval.expired"))).all()
    assert q.github.merged == []


async def test_agents_cannot_decide_any_approval_type(q: Dev, agent_headers: dict[str, str]) -> None:
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    await q.run(pid)
    a = await pending(q, pid, "code_review")
    assert (await q.env.decide(a["id"], "approve", headers=agent_headers)).status_code == 403


async def test_failed_review_step_halts_and_retry_resumes(q: Dev) -> None:
    e = q.env
    ok = e.agents.handlers[SKILL_CODE_REVIEW]

    def broken(r: Any) -> dict[str, Any]:
        raise Fail("InvalidOutput", "model returned garbage")

    e.agents.handlers[SKILL_CODE_REVIEW] = broken
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    wf = await q.run(pid)
    assert wf["status"] == "failed"
    assert "InvalidOutput" in wf["error"]
    e.agents.handlers[SKILL_CODE_REVIEW] = ok
    await e.client.post(f"/api/v1/projects/{pid}/workflow/retry", headers=e.admin)
    wf = await q.run(pid)
    assert wf["pending_interrupt"]["type"] == "code_review"


# --------------------------------------------------------------------------- observability


async def test_metrics_and_analytics(q: Dev, viewer_headers: dict[str, str]) -> None:
    e = q.env
    e.settings.rework_max_attempts = 3
    pid = await q.project_at_ci()
    await set_ci(q, "failure", 1)  # one rework round, then pass
    await q.run(pid)
    await set_ci(q, "success")
    await q.run(pid)
    await decide(q, pid, "code_review")
    await q.run(pid)

    m = await e.client.get("/api/v1/metrics")
    assert m.status_code == 200
    text = m.text
    assert 'aiep_workflow_runs{status="interrupted"} 1.0' in text
    assert 'aiep_agent_executions{agent="engineering-agent",skill="code.fix",status="succeeded"} 1.0' in text
    assert 'aiep_pull_requests{ci_status="success",state="merged"} 1.0' in text
    assert 'aiep_test_runs{source="ci",status="failed"} 1.0' in text
    assert 'aiep_approvals_pending{type="code_review"}' not in text  # decided
    assert "aiep_llm_tokens" in text
    assert (
        'aiep_http_requests_total{method="GET",route="/projects/{project_id}/workflow",status="200"}' in text
    )

    costs = (await e.client.get("/api/v1/analytics/costs?days=7", headers=viewer_headers)).json()
    assert costs["total_calls"] > 0
    assert {a["agent"] for a in costs["by_agent"]} == {"supervisor-agent", "engineering-agent"}
    assert costs["daily"][0]["calls"] == costs["total_calls"]
    d = (await e.client.get(f"/api/v1/analytics/delivery?project_id={pid}", headers=viewer_headers)).json()
    # task 1 merged; the run moved on and opened the PR for task 2
    assert d["pull_requests"] == {"total": 2, "open": 1, "merged": 1, "closed": 0}
    assert d["ci"] == {"runs": 2, "pass_rate": 0.5, "first_time_pass_rate": 0.0}
    assert d["rework_bugs"] == 1
    assert d["tasks_by_status"]["done"] == 1
    assert [a["type"] for a in d["approvals"]] == ["code_review"]
    e.settings.metrics_enabled = False
    assert (await e.client.get("/api/v1/metrics")).status_code == 404


async def test_notifications(q: Dev) -> None:
    import fakeredis
    import httpx

    from app.services.notifications import CURSOR_KEY, notify_pending

    e = q.env
    sent: list[str] = []
    fail = {"on": False}

    def hook(req: httpx.Request) -> httpx.Response:
        if fail["on"]:
            return httpx.Response(500)
        sent.append(__import__("json").loads(req.content)["text"])
        return httpx.Response(200)

    redis = fakeredis.FakeAsyncRedis()
    t = httpx.MockTransport(hook)
    url, base = "https://hooks.example/T1", "https://aiep.example"
    assert await notify_pending(e.db.sessionmaker, redis, "", base, transport=t) == 0  # not configured
    assert (
        await notify_pending(e.db.sessionmaker, redis, url, base, transport=t) == 0
    )  # first run: cursor only
    assert await redis.get(CURSOR_KEY) is not None
    pid = await q.project_at_ci()
    await set_ci(q, "success")
    await q.run(pid)  # code review approval requested
    fail["on"] = True
    assert (
        await notify_pending(e.db.sessionmaker, redis, url, base, transport=t) == 0
    )  # webhook down: retried later
    fail["on"] = False
    assert await notify_pending(e.db.sessionmaker, redis, url, base, transport=t) == 1
    assert sent[0].startswith("[AIEP] Approval needed (approver): code review for *Team To-do*")
    assert "https://aiep.example/approvals?id=" in sent[0]
    assert await notify_pending(e.db.sessionmaker, redis, url, base, transport=t) == 0  # nothing twice


async def test_pull_requests_across_projects(q: Dev, viewer_headers: dict[str, str]) -> None:
    pid = await q.project_at_ci()
    rows = (await q.env.client.get("/api/v1/pull-requests", headers=viewer_headers)).json()
    assert [(r["number"], r["project_name"], r["task_title"], r["project_id"]) for r in rows] == [
        (1, "Team To-do", "Task schema", pid)
    ]
    assert (await q.env.client.get("/api/v1/pull-requests?state=merged", headers=viewer_headers)).json() == []
