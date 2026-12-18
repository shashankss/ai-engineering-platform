from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, status

from app.api.deps import MemberDep, SessionDep, SettingsDep, ViewerDep
from app.domain.schemas import DependencyCreate, DependencyOut, TaskBoard, TaskCreate, TaskOut, TaskUpdate
from app.services import projects as project_svc
from app.services import tasks as svc
from app.services.projects import commit_or_conflict

router = APIRouter(tags=["tasks"])


def _op_url(base: str, op_project_id: int | None) -> str | None:
    return f"{base.rstrip('/')}/projects/{op_project_id}/work_packages" if base and op_project_id else None


@router.get("/projects/{project_id}/tasks", response_model=TaskBoard)
async def list_tasks(
    project_id: uuid.UUID, _: ViewerDep, session: SessionDep, settings: SettingsDep
) -> TaskBoard:
    project = await project_svc.get_project(session, project_id)
    tasks = await svc.list_tasks(session, project_id)
    deps = await svc.list_dependencies(session, project_id)
    return TaskBoard(
        tasks=[TaskOut.model_validate(t) for t in tasks],
        dependencies=[DependencyOut.model_validate(d) for d in deps],
        openproject_url=_op_url(settings.openproject_public_url, project.openproject_id),
    )


@router.post("/projects/{project_id}/tasks", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
async def create_task(
    project_id: uuid.UUID, body: TaskCreate, principal: MemberDep, session: SessionDep
) -> TaskOut:
    await project_svc.get_project(session, project_id)
    task = await svc.create_task(
        session,
        principal,
        project_id,
        kind=body.kind,
        title=body.title,
        description=body.description,
        priority=body.priority,
        parent_id=body.parent_id,
    )
    await commit_or_conflict(session, "Concurrent change; retry")
    return TaskOut.model_validate(task)


@router.get("/tasks/{task_id}", response_model=TaskOut)
async def get_task(task_id: uuid.UUID, _: ViewerDep, session: SessionDep) -> TaskOut:
    return TaskOut.model_validate(await svc.get_task(session, task_id))


@router.patch(
    "/tasks/{task_id}",
    response_model=TaskOut,
    responses={412: {"description": "If-Match version does not match"}},
)
async def update_task(
    task_id: uuid.UUID,
    body: TaskUpdate,
    principal: MemberDep,
    session: SessionDep,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> TaskOut:
    task = await svc.get_task(session, task_id, for_update=True)  # row lock makes the If-Match check atomic
    expected = int(if_match.strip('"W/ ')) if if_match and if_match.strip('"W/ ').isdigit() else None
    task = await svc.update_task(
        session, principal, task, expected_version=expected, **body.model_dump(exclude_unset=True)
    )
    await commit_or_conflict(session, "Task was changed concurrently; reload and retry")
    return TaskOut.model_validate(task)


@router.post(
    "/tasks/{task_id}/dependencies", response_model=DependencyOut, status_code=status.HTTP_201_CREATED
)
async def add_dependency(
    task_id: uuid.UUID, body: DependencyCreate, principal: MemberDep, session: SessionDep
) -> DependencyOut:
    task = await svc.get_task(session, task_id)
    dep = await svc.add_dependency(session, principal, task, body.depends_on_task_id, body.relation)
    await commit_or_conflict(session, "Dependency already exists")
    return DependencyOut.model_validate(dep)


@router.post("/projects/{project_id}/openproject/sync", status_code=status.HTTP_202_ACCEPTED)
async def request_sync(project_id: uuid.UUID, _: MemberDep, session: SessionDep) -> dict[str, str]:
    """Mark the project and its tasks for a fresh push (clears permanent errors so they are retried)."""
    project = await project_svc.get_project(session, project_id)
    project.openproject_sync_dirty = True
    project.openproject_sync_error = None
    for t in await svc.list_tasks(session, project_id):
        if t.openproject_sync_error or t.openproject_id is None:
            t.openproject_sync_dirty = True
            t.openproject_sync_error = None
    for d in await svc.list_dependencies(session, project_id):
        d.openproject_sync_error = None
    await session.commit()
    return {"status": "scheduled"}
