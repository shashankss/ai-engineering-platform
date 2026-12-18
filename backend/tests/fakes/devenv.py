"""Development/QA test harness (Phase 5-6): workflow Env plus fake GitHub and fake MCP gateway workspaces."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from collections import Counter
from dataclasses import dataclass
from typing import Any

import fakeredis
from aiep_contracts.development import SKILL_PR
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy import select

from app.persistence.models import PullRequest
from app.workflows.lifecycle import WorkflowDeps
from app.workflows.runner import WorkflowRunner
from tests.fakes.agents import pr_output
from tests.fakes.env import Env
from tests.fakes.github import REPO, FakeGitHub, FakeWorkspaces

MCP_SECRET = "m" * 40
AUDIT = "audit-token-0123456789abcdef"
HOOK = "webhook-secret-0123456789abcdef"


def commit_sha(n: int) -> str:
    """The n-th commit pushed to a task branch: aaaa…, bbbb…, cccc…"""
    return "abcdef0123456789"[(n - 1) % 16] * 40


@dataclass
class Dev:
    env: Env
    github: FakeGitHub
    workspaces: FakeWorkspaces

    async def run(self, pid: str, rounds: int = 12) -> dict[str, Any]:
        """Dispatch until the run stops (interrupted, completed or failed)."""
        wf: dict[str, Any] = {}
        for _ in range(rounds):
            await self.env.dispatch()
            wf = await self.env.workflow(pid)
            if wf["status"] != "queued":
                break
        return wf

    async def project_at_ci(self) -> str:
        pid = await self.env.create_project()
        wf = await self.run(pid)
        assert wf["status"] == "interrupted", wf
        assert wf["pending_interrupt"]["kind"] == "ci", wf
        return pid

    async def pr(self, pid: str) -> PullRequest:
        async with self.env.db.sessionmaker() as s:
            row = await s.scalar(select(PullRequest).order_by(PullRequest.created_at.desc()))
            assert row is not None
            return row

    async def webhook(
        self, event: str, payload: dict[str, Any], *, delivery: str | None = None, secret: str = HOOK
    ) -> Any:
        body = json.dumps(payload).encode()
        sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return await self.env.client.post(
            "/api/v1/webhooks/github",
            content=body,
            headers={
                "X-Hub-Signature-256": sig,
                "X-GitHub-Event": event,
                "X-GitHub-Delivery": delivery or str(uuid.uuid4()),
                "Content-Type": "application/json",
            },
        )


def check_suite(sha: str, conclusion: str = "success") -> dict[str, Any]:
    return {
        "action": "completed",
        "check_suite": {"id": 77, "head_sha": sha, "status": "completed", "conclusion": conclusion},
        "repository": {"full_name": REPO},
    }


def make_dev(env: Env, *, qa: bool) -> Dev:
    s = env.settings
    s.srs_approval_required = False
    s.arch_approval_required = False
    s.development_stage_enabled = True
    s.qa_stage_enabled = qa
    s.mcp_token_secret = SecretStr(MCP_SECRET)
    s.mcp_admin_token = SecretStr("admin-token-0123456789abcdef")
    s.tool_audit_token = SecretStr(AUDIT)
    s.github_webhook_secret = SecretStr(HOOK)
    s.github_default_repo = REPO
    gh, ws = FakeGitHub(), FakeWorkspaces()
    pushes: Counter[str] = Counter()

    def open_pr(r: Any) -> dict[str, Any]:  # the gateway's commit + push + open_pull_request on GitHub
        branch = r.inputs["tools"]["branch"]
        pushes[branch] += 1
        pr = gh.open_pr(REPO, branch, commit_sha(pushes[branch]))
        return pr_output(r, number=pr.number, sha=pr.head_sha).model_dump(mode="json")

    env.agents.handlers[SKILL_PR] = open_pr
    deps = WorkflowDeps(
        sessionmaker=env.db.sessionmaker,
        agents=env.agents,
        store=env.store,
        settings=s,
        github=gh,
        workspaces=ws,
    )
    env.runner = WorkflowRunner(deps, InMemorySaver(), fakeredis.FakeAsyncRedis())
    env.client._transport.app.state.github = gh  # type: ignore[attr-defined]
    return Dev(env, gh, ws)
