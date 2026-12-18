"""Project use cases. Long-running work (the lifecycle workflow) is enqueued, never run inline."""

from __future__ import annotations

import base64
import re
import uuid
from datetime import datetime

from sqlalchemy import func, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.domain.enums import (
    ApprovalStatus,
    ExecutionStatus,
    ProjectHealth,
    ProjectStatus,
    RequirementStatus,
    TaskStatus,
)
from app.domain.principal import Principal
from app.domain.schemas import ProjectCreate, ProjectSummary
from app.events.outbox import record_event
from app.persistence.models import AgentExecution, Approval, AuditEvent, Project, Requirement, Task

ACTIVE_EXECUTION_STATES = (ExecutionStatus.QUEUED, ExecutionStatus.RUNNING, ExecutionStatus.WAITING)


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return (slug or "project")[:60]


async def create_project(
    session: AsyncSession, actor: Principal, data: ProjectCreate, default_budget: float
) -> tuple[Project, Requirement]:
    base = slugify(data.name)
    slug = base
    for n in range(2, 50):
        if not await session.scalar(select(Project.id).where(Project.slug == slug)):
            break
        slug = f"{base}-{n}"
    else:
        slug = f"{base}-{uuid.uuid4().hex[:6]}"

    project = Project(
        slug=slug,
        name=data.name,
        description=data.description,
        status=ProjectStatus.DRAFT,
        health=ProjectHealth.GREEN,
        owner_id=uuid.UUID(actor.actor_id),
        budget_usd=data.budget_usd if data.budget_usd is not None else default_budget,
    )
    session.add(project)
    await session.flush()
    requirement = Requirement(
        project_id=project.id, revision=1, raw_text=data.requirement_text, status=RequirementStatus.SUBMITTED
    )
    session.add(requirement)
    await session.flush()
    record_event(
        session,
        event_type="project.created",
        actor=actor,
        entity_type="project",
        entity_id=project.id,
        project_id=project.id,
        data={
            "name": project.name,
            "slug": project.slug,
            "repo": data.repo.model_dump() if data.repo else None,
        },
    )
    record_event(
        session,
        event_type="requirement.submitted",
        actor=actor,
        entity_type="requirement",
        entity_id=requirement.id,
        project_id=project.id,
        data={"revision": 1},
    )
    # Caller commits, so it can add related rows (e.g. the idempotency record) in the same transaction.
    return project, requirement


async def commit_or_conflict(session: AsyncSession, message: str) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise Conflict(message) from exc


def _encode_cursor(created_at: datetime, pid: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{pid}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        ts, pid = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        return datetime.fromisoformat(ts), uuid.UUID(pid)
    except Exception as exc:
        from app.core.errors import AppError

        raise AppError("Invalid cursor") from exc


async def list_projects(
    session: AsyncSession,
    *,
    limit: int,
    cursor: str | None,
    status: ProjectStatus | None = None,
    health: ProjectHealth | None = None,
    owner_id: uuid.UUID | None = None,
) -> tuple[list[Project], str | None]:
    stmt = select(Project).order_by(Project.created_at.desc(), Project.id.desc()).limit(limit + 1)
    if status:
        stmt = stmt.where(Project.status == status)
    if health:
        stmt = stmt.where(Project.health == health)
    if owner_id:
        stmt = stmt.where(Project.owner_id == owner_id)
    if cursor:
        ts, pid = _decode_cursor(cursor)
        stmt = stmt.where(tuple_(Project.created_at, Project.id) < tuple_(ts, pid))
    rows = list((await session.scalars(stmt)).all())
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = _encode_cursor(rows[-1].created_at, rows[-1].id)
    return rows, next_cursor


async def get_project(session: AsyncSession, project_id: uuid.UUID) -> Project:
    project = await session.get(Project, project_id)
    if not project:
        raise NotFound(f"Project {project_id} not found")
    return project


async def project_summary(session: AsyncSession, project_id: uuid.UUID) -> ProjectSummary:
    by_status = dict(
        (
            await session.execute(
                select(Task.status, func.count()).where(Task.project_id == project_id).group_by(Task.status)
            )
        ).all()
    )
    pending = await session.scalar(
        select(func.count())
        .select_from(Approval)
        .where(Approval.project_id == project_id, Approval.status == ApprovalStatus.PENDING)
    )
    active = await session.scalar(
        select(func.count())
        .select_from(AgentExecution)
        .where(AgentExecution.project_id == project_id, AgentExecution.status.in_(ACTIVE_EXECUTION_STATES))
    )
    return ProjectSummary(
        tasks_by_status={str(k.value if hasattr(k, "value") else k): v for k, v in by_status.items()},
        pending_approvals=pending or 0,
        active_executions=active or 0,
    )


async def latest_requirement(session: AsyncSession, project_id: uuid.UUID) -> Requirement | None:
    return await session.scalar(
        select(Requirement)
        .where(Requirement.project_id == project_id)
        .order_by(Requirement.revision.desc())
        .limit(1)
    )


async def project_timeline(
    session: AsyncSession, project_id: uuid.UUID, limit: int, before_id: int | None
) -> list[AuditEvent]:
    stmt = select(AuditEvent).where(AuditEvent.project_id == project_id).order_by(AuditEvent.id.desc())
    if before_id:
        stmt = stmt.where(AuditEvent.id < before_id)
    return list((await session.scalars(stmt.limit(limit))).all())


async def portfolio_overview(session: AsyncSession) -> dict[str, object]:
    by_status = dict(
        (await session.execute(select(Project.status, func.count()).group_by(Project.status))).all()
    )
    by_health = dict(
        (await session.execute(select(Project.health, func.count()).group_by(Project.health))).all()
    )
    pending = await session.scalar(
        select(func.count()).select_from(Approval).where(Approval.status == ApprovalStatus.PENDING)
    )
    blocked = await session.scalar(
        select(func.count()).select_from(Task).where(Task.status == TaskStatus.BLOCKED)
    )
    active = await session.scalar(
        select(func.count())
        .select_from(AgentExecution)
        .where(AgentExecution.status.in_(ACTIVE_EXECUTION_STATES))
    )
    return {
        "projects_by_status": {str(k): v for k, v in by_status.items()},
        "projects_by_health": {str(k): v for k, v in by_health.items()},
        "pending_approvals": pending or 0,
        "blocked_tasks": blocked or 0,
        "active_executions": active or 0,
    }
