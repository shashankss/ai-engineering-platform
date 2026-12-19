"""Phase 5: development stages 8-11 (task -> workspace -> implement -> tests -> PR -> CI), repository linking,
GitHub webhooks, the CI poller, and the tool-call audit API."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from aiep_contracts.development import SKILL_IMPLEMENT, SKILL_PR, SKILL_TESTS
from aiep_contracts.tooltoken import verify
from pydantic import SecretStr
from sqlalchemy import select

from app.domain.enums import (
    CIStatus,
    TaskKind,
    TaskStatus,
    TestRunSource,
    TestRunStatus,
    ToolDecision,
    WorkflowStatus,
    WorkspaceStatus,
)
from app.integrations.github.port import CIResult, RepoInfo, summarize
from app.persistence.models import (
    A2AMessage,
    A2ATask,
    AgentExecution,
    AuditEvent,
    Task,
    TaskDependency,
    TestRun,
    ToolInvocation,
    WebhookEvent,
    Workspace,
)
from app.services import development as dev_svc
from app.services.webhooks import process_github_webhooks
from tests.fakes.agents import Fail
from tests.fakes.devenv import AUDIT, MCP_SECRET, Dev, check_suite, make_dev
from tests.fakes.env import Env
from tests.fakes.github import REPO

pytestmark = pytest.mark.usefixtures("fast_retries")


@pytest.fixture
def dev(env: Env) -> Dev:
    return make_dev(env, qa=False)  # Phase 5 ending; Phase 6 (test_quality.py) turns QA on


# --------------------------------------------------------------------------- the whole stage


async def test_task_becomes_a_pr_and_waits_for_ci(dev: Dev) -> None:
    e = dev.env
    pid = await dev.project_at_ci()

    # stage 8: the default repo was linked, the first ready task picked, a workspace prepared on its branch
    (key, repo, base, branch) = dev.workspaces.prepared[0]
    assert (repo, base) == (REPO, "main")
    assert branch.startswith("ai/team-to-do/")
    assert "t-1-1-1-task-schema" in branch
    async with e.db.sessionmaker() as s:
        task = await s.scalar(select(Task).where(Task.title == "Task schema"))
        assert task is not None
        assert (task.status, task.assigned_agent) == (TaskStatus.IN_PROGRESS, "engineering-agent")
        assert task.jira_sync_dirty  # status change goes to Jira

    # stages 9-10: implement, tests, PR, each with a tool token minted for its own execution
    for skill in (SKILL_IMPLEMENT, SKILL_TESTS, SKILL_PR):
        (req,) = e.agents.calls(skill)
        claims = verify(MCP_SECRET, req.inputs["tools"]["token"])
        assert claims.execution_id == str(req.execution_id)
        assert (claims.workspace_id, claims.branch, claims.repo) == (key, branch, REPO)
        assert claims.branch_prefix == "ai/team-to-do/"
        assert req.task_ref == task.id
        assert req.inputs["task"]["ref"] == "T-1.1.1"
        assert any("AC-1: Given a member" in c for c in req.inputs["task"]["acceptance_criteria"])
    assert e.agents.calls(SKILL_TESTS)[0].inputs["implementation_summary"].startswith("Added the task model")
    assert e.agents.calls(SKILL_PR)[0].inputs["tests_passed"] is True

    # the token is a secret: never stored (A2A trail keeps input names only)
    async with e.db.sessionmaker() as s:
        token = e.agents.calls(SKILL_PR)[0].inputs["tools"]["token"]
        for model in (A2AMessage, A2ATask, AuditEvent):
            rows = (await s.scalars(select(model))).all()
            assert token not in json.dumps([r.__dict__ for r in rows], default=str)
        msg = await s.scalar(
            select(A2AMessage).where(A2AMessage.parts_summary["skill"].as_string() == SKILL_PR)
        )
        assert msg is not None
        assert "tools" in msg.parts_summary["input_keys"]
        ex = await s.scalar(select(AgentExecution).where(AgentExecution.skill == SKILL_PR))
        assert ex is not None
        assert ex.task_id == task.id
        sandbox = (await s.scalars(select(TestRun).where(TestRun.source == TestRunSource.SANDBOX))).all()
        assert [r.status for r in sandbox] == [TestRunStatus.PASSED]

    pr = await dev.pr(pid)
    assert (pr.number, pr.head_branch, pr.ci_status, pr.task_id) == (1, branch, CIStatus.PENDING, task.id)

    # stage 11: CI passes (webhook) -> the run resumes -> task in review, workspace torn down, run done
    dev.github.ci[pr.head_sha] = CIResult(
        "success", 2, 0, [{"name": "test", "status": "completed", "conclusion": "success"}], 77
    )
    assert (await dev.webhook("check_suite", check_suite(pr.head_sha))).status_code == 202
    assert await process_github_webhooks(e.db.sessionmaker, dev.github) == 1
    assert (await e.workflow(pid))["status"] == "queued"
    await e.dispatch()
    wf = await e.workflow(pid)
    assert (wf["status"], wf["outcome"]) == ("completed", "prs_opened")
    async with e.db.sessionmaker() as s:
        task = await s.get(Task, task.id)
        assert task is not None
        assert task.status == TaskStatus.IN_REVIEW  # a person reviews and merges; agents cannot
        ci_runs = (await s.scalars(select(TestRun).where(TestRun.source == TestRunSource.CI))).all()
        assert [(r.status, r.total, r.github_check_suite_id) for r in ci_runs] == [
            (TestRunStatus.PASSED, 2, 77)
        ]
        ws = await s.scalar(select(Workspace))
        assert ws is not None
        assert ws.status == WorkspaceStatus.DESTROYED
    assert dev.workspaces.destroyed == [key]

    # the Development Workspace API shows it all
    d = (await e.client.get(f"/api/v1/projects/{pid}/development", headers=e.admin)).json()
    assert d["repository"]["full_name"] == REPO
    (p,) = d["pull_requests"]
    assert (p["number"], p["ci_status"], p["task_title"]) == (1, "success", "Task schema")
    assert [r["source"] for r in p["test_runs"]] == ["ci"]
    assert d["sandbox_test_runs"][0]["status"] == "passed"
    assert d["workspaces"][0]["status"] == "destroyed"


async def test_ci_failure_blocks_the_task(dev: Dev) -> None:
    e = dev.env
    pid = await dev.project_at_ci()
    pr = await dev.pr(pid)
    dev.github.ci[pr.head_sha] = CIResult("failure", 3, 1)
    await dev.webhook(
        "workflow_run",
        {
            "action": "completed",
            "workflow_run": {"head_sha": pr.head_sha, "status": "completed", "conclusion": "failure"},
            "repository": {"full_name": REPO},
        },
    )
    await process_github_webhooks(e.db.sessionmaker, dev.github)
    await e.dispatch()
    assert (await e.workflow(pid))["status"] == "completed"
    async with e.db.sessionmaker() as s:
        task = await s.scalar(select(Task).where(Task.title == "Task schema"))
        assert task is not None
        assert task.status == TaskStatus.BLOCKED
        run = await s.scalar(select(TestRun).where(TestRun.source == TestRunSource.CI))
        assert run is not None
        assert (run.status, run.failed) == (TestRunStatus.FAILED, 1)


async def test_waits_for_a_repository_link(dev: Dev) -> None:
    e = dev.env
    e.settings.github_default_repo = ""
    pid = await e.create_project()
    await e.dispatch()
    wf = await e.workflow(pid)
    assert (wf["status"], wf["pending_interrupt"]["kind"], wf["current_node"]) == (
        "interrupted",
        "repository",
        "repo",
    )
    r = await e.client.put(f"/api/v1/projects/{pid}/repository", headers=e.admin, json={"full_name": REPO})
    assert r.status_code == 200, r.text
    assert (await e.workflow(pid))["status"] == "queued"
    await e.dispatch()
    assert (await e.workflow(pid))["pending_interrupt"]["kind"] == "ci"


async def test_repository_link_is_validated(dev: Dev, viewer_headers: dict[str, str]) -> None:
    e = dev.env
    e.settings.github_default_repo = ""
    pid = await e.create_project()
    put = f"/api/v1/projects/{pid}/repository"
    assert (await e.client.put(put, headers=viewer_headers, json={"full_name": REPO})).status_code == 403
    bad = await e.client.put(put, headers=e.admin, json={"full_name": "nobody/missing"})
    assert bad.status_code == 400
    assert "not found" in bad.text
    dev.github.repos["owner/readonly"] = RepoInfo(5, "owner/readonly", "main", False, False)
    ro = await e.client.put(put, headers=e.admin, json={"full_name": "owner/readonly"})
    assert ro.status_code == 400
    assert "cannot push" in ro.text
    assert (await e.client.put(put, headers=e.admin, json={"full_name": "not a repo"})).status_code in (
        400,
        422,
    )
    # a fine-grained token whose account can push, but which was not given repository access
    dev.github.missing = ["contents=read", "pull_requests=read"]
    weak = await e.client.put(put, headers=e.admin, json={"full_name": REPO})
    assert weak.status_code == 400
    assert "missing repository permissions" in weak.text
    assert "contents=read, pull_requests=read" in weak.text
    dev.github.missing = []
    ok = await e.client.put(put, headers=e.admin, json={"full_name": REPO, "default_branch": "develop"})
    assert ok.json()["default_branch"] == "develop"
    assert (await e.client.get(put, headers=viewer_headers)).json()["full_name"] == REPO
    assert (await e.client.delete(put, headers=e.admin)).status_code == 204
    assert (await e.client.get(put, headers=e.admin)).status_code == 404


async def test_tasks_wait_for_their_dependencies(dev: Dev) -> None:
    e = dev.env
    pid = uuid.UUID(await dev.project_at_ci())
    async with e.db.sessionmaker() as s:
        first = await s.scalar(select(Task).where(Task.title == "Task schema"))
        second = await s.scalar(select(Task).where(Task.title == "Task API"))
        assert first is not None
        assert second is not None
        dep = await s.get(TaskDependency, (second.id, first.id))
        assert dep is not None
        # Task API depends on Task schema, which is in progress: nothing else is ready
        assert await dev_svc.next_ready_task(s, pid, {str(first.id)}) is None
        first.status = TaskStatus.DONE
        await s.flush()
        nxt = await dev_svc.next_ready_task(s, pid, {str(first.id)})
        assert nxt is not None
        assert nxt.id == second.id


async def test_failed_pr_step_halts_and_a_retry_resumes_it(dev: Dev) -> None:
    e = dev.env
    ok = e.agents.handlers[SKILL_PR]

    def denied(r: Any) -> dict[str, Any]:
        raise Fail("ToolFailed", "push: denied by policy: protected branch")

    e.agents.handlers[SKILL_PR] = denied
    pid = await e.create_project()
    await e.dispatch()
    wf = await e.workflow(pid)
    assert wf["status"] == "failed"
    assert "ToolFailed" in wf["error"]
    assert len(e.agents.calls(SKILL_IMPLEMENT)) == 1
    e.agents.handlers[SKILL_PR] = ok
    assert (await e.client.post(f"/api/v1/projects/{pid}/workflow/retry", headers=e.admin)).status_code == 202
    await e.dispatch()
    wf = await e.workflow(pid)
    assert wf["pending_interrupt"]["kind"] == "ci"
    assert len(e.agents.calls(SKILL_IMPLEMENT)) == 1  # implementation and tests were not redone
    assert len(e.agents.calls(SKILL_TESTS)) == 1


def _first_task_needs_no_change(dev: Dev, *, github_agrees: bool) -> None:
    """pr.submit reports no_changes for the first task only (an earlier change already did its work)."""
    from tests.fakes.agents import pr_output

    opens_pr = dev.env.agents.handlers[SKILL_PR]

    def pr(r: Any) -> dict[str, Any]:
        if r.inputs["task"]["ref"] != "T-1.1.1":
            return opens_pr(r)
        out = pr_output(r).model_copy(
            update={"number": 0, "url": "", "files_changed": [], "no_changes": True}
        )
        if github_agrees:  # the pushed branch is identical to main on GitHub
            dev.github.ahead[out.branch] = 0
        return out.model_dump(mode="json")

    dev.env.agents.handlers[SKILL_PR] = pr


async def test_a_task_with_nothing_to_change_is_done_without_a_pr(dev: Dev) -> None:
    e = dev.env
    _first_task_needs_no_change(dev, github_agrees=True)
    pid = await e.create_project()
    await e.dispatch()
    first_branch = dev.workspaces.prepared[0][3]
    async with e.db.sessionmaker() as s:
        first = await s.scalar(select(Task).where(Task.title == "Task schema"))
        second = await s.scalar(select(Task).where(Task.title == "Task API"))
        assert first is not None
        assert second is not None
        assert first.status == TaskStatus.DONE  # done without a PR, CI or review
        events = (
            await s.scalars(select(AuditEvent).where(AuditEvent.event_type == "task.no_change_needed"))
        ).all()
        assert [ev.entity_id for ev in events] == [first.id]
    # no PR for the first task; the run went straight on to the next task, which opened one
    pr = await dev.pr(pid)
    assert pr.task_id == second.id
    assert [c.inputs["task"]["ref"] for c in e.agents.calls(SKILL_IMPLEMENT)] == ["T-1.1.1", "T-1.1.2"]
    assert pr.head_branch != first_branch
    assert dev.workspaces.destroyed[0] == dev.workspaces.prepared[0][0]  # its workspace was torn down
    assert (await e.workflow(pid))["pending_interrupt"]["kind"] == "ci"


async def test_a_false_no_change_claim_is_refused(dev: Dev) -> None:
    e = dev.env
    _first_task_needs_no_change(dev, github_agrees=False)  # GitHub shows a commit the agent did not report
    pid = await e.create_project()
    await e.dispatch()
    wf = await e.workflow(pid)
    assert wf["status"] == "failed"
    assert "reported no changes, but" in wf["error"]
    assert "1 commit(s) ahead of main" in wf["error"]
    async with e.db.sessionmaker() as s:
        first = await s.scalar(select(Task).where(Task.title == "Task schema"))
        assert first is not None
        assert first.status != TaskStatus.DONE


async def test_workspace_trouble_is_retried_then_fails_clearly(dev: Dev) -> None:
    from app.integrations.tools.port import ToolsUnavailable

    e = dev.env
    dev.workspaces.fail = ToolsUnavailable("workspace prepare failed (422): bad branch", retryable=False)
    pid = await e.create_project()
    await e.dispatch()
    wf = await e.workflow(pid)
    assert wf["status"] == "failed"
    assert "bad branch" in wf["error"]
    assert e.agents.calls(SKILL_IMPLEMENT) == []


async def test_not_configured_fails_with_a_clear_message(dev: Dev) -> None:
    e = dev.env
    e.settings.mcp_token_secret = SecretStr("")
    pid = await e.create_project()
    await e.dispatch()
    wf = await e.workflow(pid)
    assert wf["status"] == "failed"
    assert "MCP_TOKEN_SECRET" in wf["error"]


# --------------------------------------------------------------------------- webhooks and CI poller


async def test_github_webhook_intake(dev: Dev) -> None:
    payload = check_suite("c" * 40)
    assert (await dev.webhook("check_suite", payload, secret="wrong-secret-0123456789")).status_code == 401
    r = await dev.webhook("check_suite", payload, delivery="d-1")
    assert r.status_code == 202
    assert (await dev.webhook("check_suite", payload, delivery="d-1")).status_code == 200  # duplicate
    assert (await dev.webhook("ping", {"zen": "hi"})).status_code == 202
    await process_github_webhooks(dev.env.db.sessionmaker, dev.github)
    async with dev.env.db.sessionmaker() as s:
        rows = (await s.scalars(select(WebhookEvent).order_by(WebhookEvent.received_at))).all()
        assert [(w.event_type, w.status.value) for w in rows] == [
            ("check_suite:completed", "ignored"),  # no tracked PR for that commit
            ("ping", "ignored"),
        ]
    dev.env.settings.github_webhook_secret = SecretStr("")
    assert (await dev.webhook("ping", {})).status_code == 503


async def test_ci_webhooks_replayed_twice_apply_once(dev: Dev) -> None:
    e = dev.env
    pid = await dev.project_at_ci()
    pr = await dev.pr(pid)
    dev.github.ci[pr.head_sha] = CIResult("success", 1, 0)
    for delivery in ("x-1", "x-2"):  # two different deliveries about the same commit
        await dev.webhook("check_suite", check_suite(pr.head_sha), delivery=delivery)
    await dev.webhook(
        "check_run",
        {
            "action": "completed",
            "check_run": {"head_sha": pr.head_sha, "status": "completed", "conclusion": "success"},
            "repository": {"full_name": REPO},
        },
    )
    await process_github_webhooks(e.db.sessionmaker, dev.github)
    await process_github_webhooks(e.db.sessionmaker, dev.github)  # replay: nothing left to do
    async with e.db.sessionmaker() as s:
        assert len((await s.scalars(select(TestRun).where(TestRun.source == TestRunSource.CI))).all()) == 1
        events = (
            await s.scalars(select(AuditEvent).where(AuditEvent.event_type == "github.ci_completed"))
        ).all()
        assert len(events) == 1


async def test_ci_poller_covers_missed_webhooks_and_times_out(dev: Dev) -> None:
    e = dev.env
    pid = await dev.project_at_ci()
    pr = await dev.pr(pid)
    counts = await dev_svc.poll_ci(e.db.sessionmaker, dev.github, min_interval_seconds=0, timeout_minutes=60)
    assert counts == {"checked": 1, "completed": 0, "timed_out": 0, "errors": 0}  # still pending
    dev.github.ci[pr.head_sha] = CIResult("success", 1, 0)
    counts = await dev_svc.poll_ci(e.db.sessionmaker, dev.github, min_interval_seconds=0, timeout_minutes=60)
    assert counts["completed"] == 1
    assert (await e.workflow(pid))["status"] == "queued"


async def test_ci_poller_gives_up_on_a_repo_without_ci(dev: Dev) -> None:
    e = dev.env
    pid = await dev.project_at_ci()
    counts = await dev_svc.poll_ci(e.db.sessionmaker, dev.github, min_interval_seconds=0, timeout_minutes=-1)
    assert counts["timed_out"] == 1
    await e.dispatch()
    assert (await e.workflow(pid))["status"] == "completed"
    async with e.db.sessionmaker() as s:
        task = await s.scalar(select(Task).where(Task.title == "Task schema"))
        assert task is not None
        assert task.status == TaskStatus.IN_REVIEW
        run = await s.scalar(select(TestRun).where(TestRun.source == TestRunSource.CI))
        assert run is not None
        assert run.status == TestRunStatus.ERROR


async def test_pull_request_closed_and_merged_events(dev: Dev) -> None:
    e = dev.env
    pid = await dev.project_at_ci()
    pr = await dev.pr(pid)
    payload = {
        "action": "closed",
        "pull_request": {"number": pr.number, "merged": True, "head": {"sha": pr.head_sha}},
        "repository": {"full_name": REPO},
    }
    await dev.webhook("pull_request", payload)
    await process_github_webhooks(e.db.sessionmaker, dev.github)
    pr = await dev.pr(pid)
    assert pr.state.value == "merged"


def test_ci_summary() -> None:
    ok = {"status": "completed", "conclusion": "success"}
    assert summarize([], []).status == "pending"
    assert summarize([ok, {"status": "in_progress", "conclusion": None}], []).status == "pending"
    assert summarize([ok, {"status": "completed", "conclusion": "failure"}], []).status == "failure"
    assert summarize([ok], [{"context": "ci/x", "state": "success"}]).status == "success"
    assert summarize([ok], [{"context": "ci/x", "state": "pending"}]).status == "pending"
    assert summarize([{"status": "completed", "conclusion": "skipped"}], []).status == "neutral"


# --------------------------------------------------------------------------- tool-call audit


async def test_tool_audit_api(dev: Dev) -> None:
    e = dev.env
    await dev.project_at_ci()
    async with e.db.sessionmaker() as s:
        ex = await s.scalar(select(AgentExecution).where(AgentExecution.skill == SKILL_IMPLEMENT))
        assert ex is not None
    body = {
        "execution_id": str(ex.id),
        "project_id": str(ex.project_id),
        "workspace_id": "ws-1",
        "agent": "engineering-agent",
        "server": "fs",
        "tool": "write_file",
        "args_digest": "0" * 64,
        "args_redacted": {"path": "app.py", "content": {"bytes": 10, "sha256": "abc"}},
        "decision": "allowed",
    }
    url = "/api/v1/internal/tool-invocations"
    assert (await e.client.post(url, json=body)).status_code == 401
    assert (await e.client.post(url, json=body, headers={"Authorization": "Bearer wrong"})).status_code == 401
    h = {"Authorization": f"Bearer {AUDIT}"}
    r = await e.client.post(url, json=body, headers=h)
    assert r.status_code == 201, r.text
    inv_id = r.json()["id"]
    done = {"exit_code": 0, "duration_ms": 12, "result_summary": '{"bytes": 10}'}
    assert (await e.client.patch(f"{url}/{inv_id}", json=done, headers=h)).status_code == 200
    assert (
        await e.client.patch(f"{url}/{inv_id}", json={**done, "exit_code": 9}, headers=h)
    ).status_code == 200
    denied = {
        **body,
        "tool": "run_command",
        "server": "terminal",
        "decision": "denied",
        "reason": "command 'curl' is not allowed",
    }
    assert (await e.client.post(url, json=denied, headers=h)).status_code == 201
    other = {**body, "project_id": str(uuid.uuid4())}
    assert (await e.client.post(url, json=other, headers=h)).status_code == 400
    async with e.db.sessionmaker() as s:
        rows = (await s.scalars(select(ToolInvocation).order_by(ToolInvocation.created_at))).all()
        assert [(r.tool, r.decision, r.exit_code) for r in rows] == [
            ("write_file", ToolDecision.ALLOWED, 0),  # first completion wins
            ("run_command", ToolDecision.DENIED, None),
        ]
        kinds = [
            a.event_type
            for a in (
                await s.scalars(select(AuditEvent).where(AuditEvent.entity_type == "tool_invocation"))
            ).all()
        ]
        assert kinds == ["agent.tool.invoked", "agent.tool.denied"]
    detail = (await e.client.get(f"/api/v1/executions/{ex.id}", headers=e.admin)).json()
    assert [t["tool"] for t in detail["tool_invocations"]] == ["write_file", "run_command"]
    assert detail["tool_invocations"][1]["reason"] == "command 'curl' is not allowed"


async def test_development_stage_off_keeps_phase_4_behaviour(dev: Dev) -> None:
    e = dev.env
    e.settings.development_stage_enabled = False
    pid = await e.create_project()
    await e.dispatch()
    wf = await e.workflow(pid)
    assert (wf["status"], wf["outcome"]) == ("completed", "architecture_approved")
    assert dev.workspaces.prepared == []
    async with e.db.sessionmaker() as s:
        assert (
            await s.scalars(
                select(Task).where(Task.kind == TaskKind.TASK, Task.status == TaskStatus.IN_PROGRESS)
            )
        ).all() == []
    assert WorkflowStatus.COMPLETED.value == "completed"
