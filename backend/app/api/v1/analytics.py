"""Analytics module (Phase 6): LLM cost and delivery metrics for the command center."""

from __future__ import annotations

import statistics
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from app.api.deps import SessionDep, ViewerDep
from app.domain.enums import ApprovalStatus, PullRequestState, TaskKind, TestRunSource, TestRunStatus
from app.persistence.base import utcnow
from app.persistence.models import (
    AgentDefinition,
    AgentExecution,
    Approval,
    GitHubRepository,
    LLMCall,
    Project,
    PullRequest,
    Task,
    TestRun,
    ToolInvocation,
)

router = APIRouter(prefix="/analytics", tags=["analytics"])


def _money(v: Any) -> str:
    return f"{Decimal(str(v or 0)):.4f}"


@router.get("/costs")
async def costs(
    _: ViewerDep, session: SessionDep, days: Annotated[int, Query(ge=1, le=365)] = 30
) -> dict[str, Any]:
    since = utcnow() - timedelta(days=days)
    base = select(LLMCall).where(LLMCall.created_at >= since).subquery()
    by_model = (
        await session.execute(
            select(
                base.c.model,
                func.count(),
                func.coalesce(func.sum(base.c.prompt_tokens), 0),
                func.coalesce(func.sum(base.c.completion_tokens), 0),
                func.coalesce(func.sum(base.c.cost_usd), 0),
            )
            .group_by(base.c.model)
            .order_by(func.count().desc())
        )
    ).all()
    by_agent = (
        await session.execute(
            select(AgentDefinition.name, func.count(LLMCall.id), func.coalesce(func.sum(LLMCall.cost_usd), 0))
            .join(AgentExecution, AgentExecution.id == LLMCall.execution_id)
            .join(AgentDefinition, AgentDefinition.id == AgentExecution.agent_id)
            .where(LLMCall.created_at >= since)
            .group_by(AgentDefinition.name)
        )
    ).all()
    by_project = (
        await session.execute(
            select(
                Project.id, Project.name, func.count(LLMCall.id), func.coalesce(func.sum(LLMCall.cost_usd), 0)
            )
            .join(AgentExecution, AgentExecution.id == LLMCall.execution_id)
            .join(Project, Project.id == AgentExecution.project_id)
            .where(LLMCall.created_at >= since)
            .group_by(Project.id, Project.name)
            .order_by(func.count(LLMCall.id).desc())
            .limit(50)
        )
    ).all()
    day = func.date(LLMCall.created_at)
    daily = (
        await session.execute(
            select(day, func.count(), func.coalesce(func.sum(LLMCall.cost_usd), 0))
            .where(LLMCall.created_at >= since)
            .group_by(day)
            .order_by(day)
        )
    ).all()
    return {
        "days": days,
        "total_calls": sum(r[1] for r in by_model),
        "total_cost_usd": _money(sum(Decimal(str(r[4] or 0)) for r in by_model)),
        "by_model": [
            {
                "model": m,
                "calls": n,
                "prompt_tokens": int(p),
                "completion_tokens": int(c),
                "cost_usd": _money(cost),
            }
            for m, n, p, c, cost in by_model
        ],
        "by_agent": [{"agent": a, "calls": n, "cost_usd": _money(cost)} for a, n, cost in by_agent],
        "by_project": [
            {"project_id": str(pid), "name": name, "calls": n, "cost_usd": _money(cost)}
            for pid, name, n, cost in by_project
        ],
        "daily": [{"day": str(d), "calls": n, "cost_usd": _money(cost)} for d, n, cost in daily],
    }


@router.get("/delivery")
async def delivery(_: ViewerDep, session: SessionDep, project_id: uuid.UUID | None = None) -> dict[str, Any]:
    def scoped(stmt: Any, column: Any) -> Any:
        return stmt.where(column == project_id) if project_id else stmt

    tasks = dict(
        (
            await session.execute(
                scoped(
                    select(Task.status, func.count()).where(Task.kind == TaskKind.TASK).group_by(Task.status),
                    Task.project_id,
                )
            )
        ).all()
    )
    bugs = int(
        await session.scalar(
            scoped(select(func.count()).select_from(Task).where(Task.kind == TaskKind.BUG), Task.project_id)
        )
        or 0
    )
    prs = (
        await session.scalars(
            scoped(
                select(PullRequest).join(GitHubRepository, GitHubRepository.id == PullRequest.repository_id),
                GitHubRepository.project_id,
            )
        )
    ).all()
    ci_runs = (
        await session.scalars(
            scoped(
                select(TestRun)
                .join(Task, Task.id == TestRun.task_id)
                .where(TestRun.source == TestRunSource.CI)
                .order_by(TestRun.created_at),
                Task.project_id,
            )
        )
    ).all()
    first: dict[uuid.UUID, TestRun] = {}
    for r in ci_runs:
        if r.pull_request_id is not None:
            first.setdefault(r.pull_request_id, r)
    passed = sum(1 for r in ci_runs if r.status == TestRunStatus.PASSED)
    approvals = (
        await session.scalars(
            scoped(select(Approval).where(Approval.decided_at.is_not(None)), Approval.project_id)
        )
    ).all()
    latency: dict[str, list[float]] = {}
    for a in approvals:
        if a.status in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED, ApprovalStatus.CHANGES_REQUESTED):
            assert a.decided_at is not None
            latency.setdefault(a.type.value, []).append((a.decided_at - a.created_at).total_seconds() / 3600)
    tools = dict(
        (
            await session.execute(
                scoped(
                    select(ToolInvocation.decision, func.count())
                    .join(AgentExecution, AgentExecution.id == ToolInvocation.execution_id)
                    .group_by(ToolInvocation.decision),
                    AgentExecution.project_id,
                )
            )
        ).all()
    )
    return {
        "project_id": str(project_id) if project_id else None,
        "tasks_by_status": {k.value: v for k, v in tasks.items()},
        "rework_bugs": bugs,
        "pull_requests": {
            "total": len(prs),
            "open": sum(1 for p in prs if p.state == PullRequestState.OPEN),
            "merged": sum(1 for p in prs if p.state == PullRequestState.MERGED),
            "closed": sum(1 for p in prs if p.state == PullRequestState.CLOSED),
        },
        "ci": {
            "runs": len(ci_runs),
            "pass_rate": round(passed / len(ci_runs), 3) if ci_runs else None,
            "first_time_pass_rate": round(
                sum(1 for r in first.values() if r.status == TestRunStatus.PASSED) / len(first), 3
            )
            if first
            else None,
        },
        "approvals": [
            {"type": t, "decided": len(v), "median_hours": round(statistics.median(v), 2)}
            for t, v in sorted(latency.items())
        ],
        "tool_calls": {k.value: v for k, v in tools.items()},
    }
