"""Tool-call audit (Phase 5): the MCP gateway records every tool call here BEFORE running it (allowed or
denied) and completes the record afterwards. The gateway refuses a call it cannot record."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, NotFound
from app.domain.enums import ActorType, ToolDecision
from app.domain.principal import Principal
from app.events.outbox import record_event
from app.persistence.base import utcnow
from app.persistence.models import AgentExecution, ToolInvocation


class ToolCallStarted(BaseModel):
    execution_id: uuid.UUID
    project_id: uuid.UUID
    workspace_id: str = Field(max_length=64)
    agent: str = Field(max_length=120)
    server: str = Field(max_length=64)
    tool: str = Field(max_length=120)
    args_digest: str = Field(min_length=64, max_length=64)
    args_redacted: dict[str, Any] | None = None
    decision: Literal["allowed", "denied"]
    reason: str | None = Field(default=None, max_length=2000)


class ToolCallFinished(BaseModel):
    exit_code: int | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    result_summary: str | None = Field(default=None, max_length=4000)
    error: str | None = Field(default=None, max_length=4000)


async def start(s: AsyncSession, body: ToolCallStarted) -> ToolInvocation:
    ex = await s.get(AgentExecution, body.execution_id)
    if ex is None:
        raise NotFound("Unknown execution")
    if ex.project_id != body.project_id:
        raise AppError("Execution does not belong to this project")
    inv = ToolInvocation(
        execution_id=ex.id,
        server=body.server,
        tool=body.tool,
        args_digest=body.args_digest,
        args_redacted=body.args_redacted,
        decision=ToolDecision(body.decision),
        workspace_key=body.workspace_id,
        agent=body.agent,
        reason=body.reason,
    )
    s.add(inv)
    await s.flush()
    record_event(
        s,
        event_type="agent.tool.denied" if body.decision == "denied" else "agent.tool.invoked",
        actor=Principal(ActorType.AGENT, body.agent),
        entity_type="tool_invocation",
        entity_id=inv.id,
        project_id=ex.project_id,
        data={
            "execution_id": str(ex.id),
            "server": body.server,
            "tool": body.tool,
            "workspace": body.workspace_id,
            **({"reason": body.reason} if body.reason else {}),
        },
    )
    return inv


async def finish(s: AsyncSession, invocation_id: uuid.UUID, body: ToolCallFinished) -> ToolInvocation:
    inv = await s.get(ToolInvocation, invocation_id, with_for_update=True)
    if inv is None:
        raise NotFound("Unknown tool invocation")
    if inv.finished_at is None:  # first completion wins (a retried PATCH changes nothing)
        inv.exit_code = body.exit_code
        inv.duration_ms = body.duration_ms
        inv.result_summary = body.result_summary
        inv.error = body.error
        inv.finished_at = utcnow()
    return inv
