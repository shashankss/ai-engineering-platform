"""Task use cases. Every local change marks the task for Jira sync in the same transaction."""

from __future__ import annotations

import uuid
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, Conflict, NotFound, PreconditionFailed
from app.domain.enums import DependencyRelation, Priority, TaskKind, TaskStatus
from app.domain.principal import Principal
from app.events.outbox import record_event
from app.persistence.models import Task, TaskDependency
from app.services.health import recompute_health

# Which kinds may contain which (the platform hierarchy; mapped onto Jira levels by jira_sync).
ALLOWED_PARENT: dict[TaskKind, set[TaskKind]] = {
    TaskKind.EPIC: set(),
    TaskKind.STORY: {TaskKind.EPIC},
    TaskKind.TASK: {TaskKind.EPIC, TaskKind.STORY},
    TaskKind.BUG: {TaskKind.EPIC, TaskKind.STORY, TaskKind.TASK},
    TaskKind.REWORK: {TaskKind.EPIC, TaskKind.STORY, TaskKind.TASK},
}


async def get_task(session: AsyncSession, task_id: uuid.UUID, *, for_update: bool = False) -> Task:
    task = await session.get(Task, task_id, with_for_update=for_update or None)
    if task is None:
        raise NotFound(f"Task {task_id} not found")
    return task


async def list_tasks(session: AsyncSession, project_id: uuid.UUID) -> list[Task]:
    return list(
        (
            await session.scalars(
                select(Task).where(Task.project_id == project_id).order_by(Task.created_at, Task.id)
            )
        ).all()
    )


async def list_dependencies(session: AsyncSession, project_id: uuid.UUID) -> list[TaskDependency]:
    stmt = (
        select(TaskDependency)
        .join(Task, Task.id == TaskDependency.task_id)
        .where(Task.project_id == project_id)
    )
    return list((await session.scalars(stmt)).all())


async def create_task(
    session: AsyncSession,
    actor: Principal,
    project_id: uuid.UUID,
    *,
    kind: TaskKind,
    title: str,
    description: str | None,
    priority: Priority,
    parent_id: uuid.UUID | None,
) -> Task:
    if parent_id is not None:
        parent = await get_task(session, parent_id)
        if parent.project_id != project_id:
            raise AppError("Parent task belongs to a different project")
        if parent.kind not in ALLOWED_PARENT[kind]:
            raise AppError(f"A {kind.value} cannot be placed under a {parent.kind.value}")
    elif kind not in (TaskKind.EPIC, TaskKind.TASK, TaskKind.BUG):
        raise AppError(f"A {kind.value} needs a parent")
    task = Task(
        project_id=project_id,
        parent_id=parent_id,
        kind=kind,
        title=title,
        description=description,
        priority=priority,
        status=TaskStatus.NEW,
        jira_sync_dirty=True,
    )
    session.add(task)
    await session.flush()
    record_event(
        session,
        event_type="task.created",
        actor=actor,
        entity_type="task",
        entity_id=task.id,
        project_id=project_id,
        data={"kind": kind.value, "title": title, "parent_id": str(parent_id) if parent_id else None},
    )
    await recompute_health(session, project_id)
    return task


async def update_task(
    session: AsyncSession,
    actor: Principal,
    task: Task,
    *,
    expected_version: int | None,
    title: str | None = None,
    description: str | None = None,
    status: TaskStatus | None = None,
    priority: Priority | None = None,
) -> Task:
    if expected_version is not None and expected_version != task.version:
        raise PreconditionFailed(f"Task version is {task.version}, not {expected_version}")
    changes: dict[str, dict[str, str | None]] = {}
    for field, new in (
        ("title", title),
        ("description", description),
        ("status", status),
        ("priority", priority),
    ):
        old = getattr(task, field)
        if new is not None and new != old:
            changes[field] = {"from": _s(old), "to": _s(new)}
            setattr(task, field, new)
    if not changes:
        return task
    task.version += 1
    task.jira_sync_dirty = True
    record_event(
        session,
        event_type="task.updated",
        actor=actor,
        entity_type="task",
        entity_id=task.id,
        project_id=task.project_id,
        data={"changes": changes},
    )
    if "status" in changes:
        record_event(
            session,
            event_type="task.status_changed",
            actor=actor,
            entity_type="task",
            entity_id=task.id,
            project_id=task.project_id,
            data=changes["status"],
        )
        await session.flush()
        await recompute_health(session, task.project_id)
    return task


def _s(v: object) -> str | None:
    if v is None:
        return None
    return str(getattr(v, "value", v))


async def add_dependency(
    session: AsyncSession,
    actor: Principal,
    task: Task,
    depends_on_id: uuid.UUID,
    relation: DependencyRelation,
) -> TaskDependency:
    other = await get_task(session, depends_on_id)
    if other.project_id != task.project_id:
        raise AppError("Dependencies must be within one project")
    if other.id == task.id:
        raise AppError("A task cannot depend on itself")
    if await _is_ancestor(session, task, other.id) or await _is_ancestor(session, other, task.id):
        # Parent/child already implies ordering (and trackers reject such links as circular).
        raise AppError("A task cannot depend on its own parent or child")
    if await session.get(TaskDependency, (task.id, other.id)):
        raise Conflict("Dependency already exists")
    edges = await list_dependencies(session, task.project_id)
    if _creates_cycle(edges, task.id, other.id):
        raise AppError("Dependency would create a cycle")
    dep = TaskDependency(task_id=task.id, depends_on_task_id=other.id, relation=relation)
    session.add(dep)
    record_event(
        session,
        event_type="task.updated",
        actor=actor,
        entity_type="task",
        entity_id=task.id,
        project_id=task.project_id,
        data={"dependency_added": {"depends_on": str(other.id), "relation": relation.value}},
    )
    return dep


async def _is_ancestor(session: AsyncSession, task: Task, candidate: uuid.UUID) -> bool:
    current = task.parent_id
    for _ in range(50):  # hierarchy depth is small (epic > story > task > bug)
        if current is None:
            return False
        if current == candidate:
            return True
        parent = await session.get(Task, current)
        current = parent.parent_id if parent else None
    return False


def _creates_cycle(edges: list[TaskDependency], frm: uuid.UUID, to: uuid.UUID) -> bool:
    """Adding frm -> to creates a cycle iff frm is reachable from `to`."""
    graph: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for e in edges:
        graph[e.task_id].append(e.depends_on_task_id)
    stack, seen = [to], set()
    while stack:
        node = stack.pop()
        if node == frm:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(graph[node])
    return False
