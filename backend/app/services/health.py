"""Project health: a simple, explainable rule set (refined in Phase 6 with CI/defect signals)."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import ProjectHealth, TaskStatus
from app.domain.principal import SYSTEM
from app.events.outbox import record_event
from app.persistence.models import Project, Task

OPEN_STATES = (
    TaskStatus.NEW,
    TaskStatus.READY,
    TaskStatus.IN_PROGRESS,
    TaskStatus.IN_REVIEW,
    TaskStatus.BLOCKED,
)


def classify(open_tasks: int, blocked: int, sync_errors: int, project_sync_error: bool) -> ProjectHealth:
    if project_sync_error or (blocked and open_tasks and blocked / open_tasks >= 0.25):
        return ProjectHealth.RED
    if blocked or sync_errors:
        return ProjectHealth.AMBER
    return ProjectHealth.GREEN


async def recompute_health(session: AsyncSession, project_id: uuid.UUID) -> ProjectHealth:
    """Recompute and (if changed) store project health + emit an event. Caller commits."""
    project = await session.get(Project, project_id)
    if project is None:
        raise ValueError(f"project {project_id} not found")
    open_tasks = await session.scalar(
        select(func.count())
        .select_from(Task)
        .where(Task.project_id == project_id, Task.status.in_(OPEN_STATES))
    )
    blocked = await session.scalar(
        select(func.count())
        .select_from(Task)
        .where(Task.project_id == project_id, Task.status == TaskStatus.BLOCKED)
    )
    errors = await session.scalar(
        select(func.count())
        .select_from(Task)
        .where(Task.project_id == project_id, Task.openproject_sync_error.is_not(None))
    )
    health = classify(open_tasks or 0, blocked or 0, errors or 0, bool(project.openproject_sync_error))
    if health != project.health:
        old = project.health
        project.health = health
        record_event(
            session,
            event_type="project.health_changed",
            actor=SYSTEM,
            entity_type="project",
            entity_id=project.id,
            project_id=project.id,
            data={
                "from": old.value,
                "to": health.value,
                "open": open_tasks,
                "blocked": blocked,
                "sync_errors": errors,
            },
        )
    return health
