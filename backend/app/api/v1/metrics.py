"""Prometheus metrics (Phase 6). Internal network only: Traefik blocks this path from outside.

HTTP metrics are collected in-process by middleware (`observe_request`). Platform metrics (workflows, agent
executions, LLM usage and cost, tool calls, approvals, PRs, test runs, webhook backlog) are read from the
database at scrape time, so every API replica reports the same numbers and nothing is lost on restart.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from sqlalchemy import func, select

from app.api.deps import SessionDep, SettingsDep
from app.core.errors import NotFound
from app.domain.enums import ApprovalStatus, WebhookStatus
from app.persistence.models import (
    AgentDefinition,
    AgentExecution,
    Approval,
    LLMCall,
    PullRequest,
    TestRun,
    ToolInvocation,
    WebhookEvent,
    WorkflowRun,
)

router = APIRouter(tags=["metrics"], include_in_schema=False)

HTTP_REQUESTS = Counter("aiep_http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_LATENCY = Histogram(
    "aiep_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)


def observe_request(method: str, route: str, status: int, seconds: float) -> None:
    HTTP_REQUESTS.labels(method, route, str(status)).inc()
    HTTP_LATENCY.labels(method, route).observe(seconds)


@router.get("/metrics")
async def metrics(session: SessionDep, settings: SettingsDep) -> Response:
    if not settings.metrics_enabled:
        raise NotFound("metrics are disabled")
    reg = CollectorRegistry()

    def gauge(name: str, doc: str, labels: list[str], rows: Sequence[tuple[Any, ...]]) -> None:
        g = Gauge(name, doc, labels, registry=reg)
        for *keys, value in rows:
            g.labels(*[str(k.value if hasattr(k, "value") else k) for k in keys]).set(float(value or 0))

    gauge(
        "aiep_workflow_runs",
        "Workflow runs by status",
        ["status"],
        list(
            (
                await session.execute(select(WorkflowRun.status, func.count()).group_by(WorkflowRun.status))
            ).all()
        ),
    )
    gauge(
        "aiep_agent_executions",
        "Agent executions by agent, skill and status",
        ["agent", "skill", "status"],
        list(
            (
                await session.execute(
                    select(AgentDefinition.name, AgentExecution.skill, AgentExecution.status, func.count())
                    .join(AgentDefinition, AgentDefinition.id == AgentExecution.agent_id)
                    .group_by(AgentDefinition.name, AgentExecution.skill, AgentExecution.status)
                )
            ).all()
        ),
    )
    usage = (
        await session.execute(
            select(
                LLMCall.model,
                func.count(),
                func.coalesce(func.sum(LLMCall.prompt_tokens), 0),
                func.coalesce(func.sum(LLMCall.completion_tokens), 0),
                func.coalesce(func.sum(LLMCall.cost_usd), 0),
            ).group_by(LLMCall.model)
        )
    ).all()
    gauge("aiep_llm_calls", "LLM calls by model", ["model"], [(m, n) for m, n, *_ in usage])
    gauge(
        "aiep_llm_tokens",
        "LLM tokens by model and kind",
        ["model", "kind"],
        [(m, "prompt", p) for m, _, p, _, _ in usage] + [(m, "completion", c) for m, _, _, c, _ in usage],
    )
    gauge("aiep_llm_cost_usd", "LLM cost in USD by model", ["model"], [(m, cost) for m, *_, cost in usage])
    gauge(
        "aiep_tool_calls",
        "MCP tool calls by server, tool and decision",
        ["server", "tool", "decision"],
        list(
            (
                await session.execute(
                    select(
                        ToolInvocation.server, ToolInvocation.tool, ToolInvocation.decision, func.count()
                    ).group_by(ToolInvocation.server, ToolInvocation.tool, ToolInvocation.decision)
                )
            ).all()
        ),
    )
    gauge(
        "aiep_approvals_pending",
        "Pending approvals by type",
        ["type"],
        list(
            (
                await session.execute(
                    select(Approval.type, func.count())
                    .where(Approval.status == ApprovalStatus.PENDING)
                    .group_by(Approval.type)
                )
            ).all()
        ),
    )
    gauge(
        "aiep_pull_requests",
        "Pull requests by state and CI status",
        ["state", "ci_status"],
        list(
            (
                await session.execute(
                    select(PullRequest.state, PullRequest.ci_status, func.count()).group_by(
                        PullRequest.state, PullRequest.ci_status
                    )
                )
            ).all()
        ),
    )
    gauge(
        "aiep_test_runs",
        "Test runs by source and status",
        ["source", "status"],
        list(
            (
                await session.execute(
                    select(TestRun.source, TestRun.status, func.count()).group_by(
                        TestRun.source, TestRun.status
                    )
                )
            ).all()
        ),
    )
    gauge(
        "aiep_webhook_backlog",
        "Webhooks waiting to be processed, by source",
        ["source"],
        list(
            (
                await session.execute(
                    select(WebhookEvent.source, func.count())
                    .where(WebhookEvent.status.in_((WebhookStatus.RECEIVED, WebhookStatus.FAILED)))
                    .group_by(WebhookEvent.source)
                )
            ).all()
        ),
    )
    body = generate_latest(REGISTRY) + generate_latest(reg)
    return Response(body, media_type=CONTENT_TYPE_LATEST)
