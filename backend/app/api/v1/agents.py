"""Agent Control Center: registered agents, executions, and execution detail (LLM calls, A2A messages)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select

from app.api.deps import SessionDep, ViewerDep
from app.core.circuit import CircuitBreaker
from app.core.errors import NotFound
from app.domain.enums import ExecutionStatus
from app.domain.schemas import (
    A2AMessageOut,
    A2ATaskOut,
    AgentOut,
    ArtifactOut,
    ExecutionDetail,
    ExecutionOut,
    LLMCallOut,
    ToolInvocationOut,
)
from app.persistence.base import utcnow
from app.persistence.models import (
    A2AMessage,
    A2ATask,
    AgentDefinition,
    AgentExecution,
    Artifact,
    LLMCall,
    ToolInvocation,
)
from app.services.agents import card_skills
from app.services.projects import ACTIVE_EXECUTION_STATES

router = APIRouter(tags=["agents"])


@router.get("/agents", response_model=list[AgentOut])
async def list_agents(_: ViewerDep, session: SessionDep, request: Request) -> list[AgentOut]:
    settings = request.app.state.settings
    agents = (await session.scalars(select(AgentDefinition).order_by(AgentDefinition.name))).all()
    active = dict(
        (
            await session.execute(
                select(AgentExecution.agent_id, func.count())
                .where(AgentExecution.status.in_(ACTIVE_EXECUTION_STATES))
                .group_by(AgentExecution.agent_id)
            )
        ).all()
    )
    failed = dict(
        (
            await session.execute(
                select(AgentExecution.agent_id, func.count())
                .where(
                    AgentExecution.status == ExecutionStatus.FAILED,
                    AgentExecution.created_at >= utcnow() - timedelta(hours=24),
                )
                .group_by(AgentExecution.agent_id)
            )
        ).all()
    )
    return [
        AgentOut(
            **{
                k: getattr(a, k)
                for k in ("id", "name", "role", "card_url", "default_model", "enabled", "last_seen_at")
            },
            skills=card_skills(a),
            description=(a.card or {}).get("description"),
            version=(a.card or {}).get("version"),
            active_executions=active.get(a.id, 0),
            failed_last_24h=failed.get(a.id, 0),
            circuit=await CircuitBreaker(
                request.app.state.redis, a.name, cooldown_seconds=settings.circuit_breaker_cooldown_seconds
            ).state(),
        )
        for a in agents
    ]


@router.get("/executions", response_model=list[ExecutionOut])
async def list_executions(
    _: ViewerDep,
    session: SessionDep,
    project_id: uuid.UUID | None = None,
    agent: str | None = None,
    status_: Annotated[ExecutionStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[ExecutionOut]:
    stmt = (
        select(AgentExecution, AgentDefinition.name)
        .join(AgentDefinition, AgentDefinition.id == AgentExecution.agent_id)
        .order_by(AgentExecution.created_at.desc())
        .limit(limit)
    )
    if project_id:
        stmt = stmt.where(AgentExecution.project_id == project_id)
    if agent:
        stmt = stmt.where(AgentDefinition.name == agent)
    if status_:
        stmt = stmt.where(AgentExecution.status == status_)
    rows = (await session.execute(stmt)).all()
    return [ExecutionOut.model_validate(ex).model_copy(update={"agent_name": name}) for ex, name in rows]


@router.get("/executions/{execution_id}", response_model=ExecutionDetail)
async def get_execution(execution_id: uuid.UUID, _: ViewerDep, session: SessionDep) -> ExecutionDetail:
    ex = await session.get(AgentExecution, execution_id)
    if ex is None:
        raise NotFound(f"Execution {execution_id} not found")
    agent = await session.get(AgentDefinition, ex.agent_id)
    calls = (
        await session.scalars(
            select(LLMCall).where(LLMCall.execution_id == ex.id).order_by(LLMCall.created_at)
        )
    ).all()
    tasks = (await session.scalars(select(A2ATask).where(A2ATask.execution_id == ex.id))).all()
    task_out = []
    for t in tasks:
        msgs = (
            await session.scalars(
                select(A2AMessage).where(A2AMessage.a2a_task_id == t.id).order_by(A2AMessage.created_at)
            )
        ).all()
        task_out.append(
            A2ATaskOut.model_validate(t).model_copy(
                update={"messages": [A2AMessageOut.model_validate(m) for m in msgs]}
            )
        )
    base = ExecutionOut.model_validate(ex).model_dump()
    base["agent_name"] = agent.name if agent else None
    arts = (
        (await session.scalars(select(Artifact).where(Artifact.a2a_task_id.in_([t.id for t in tasks])))).all()
        if tasks
        else []
    )
    tools = (
        await session.scalars(
            select(ToolInvocation)
            .where(ToolInvocation.execution_id == ex.id)
            .order_by(ToolInvocation.created_at)
        )
    ).all()
    return ExecutionDetail(
        **base,
        llm_calls=[LLMCallOut.model_validate(c) for c in calls],
        a2a_tasks=task_out,
        artifacts=[ArtifactOut.model_validate(a) for a in arts],
        tool_invocations=[ToolInvocationOut.model_validate(t) for t in tools],
    )
