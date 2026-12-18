from __future__ import annotations

import uuid

from fastapi import APIRouter, status

from app.api.deps import MemberDep, SessionDep, ViewerDep
from app.domain.schemas import WorkflowRunOut
from app.services import projects as project_svc
from app.services import workflows as svc

router = APIRouter(tags=["workflow"])


@router.get("/projects/{project_id}/workflow", response_model=WorkflowRunOut | None)
async def get_workflow(project_id: uuid.UUID, _: ViewerDep, session: SessionDep) -> WorkflowRunOut | None:
    await project_svc.get_project(session, project_id)
    run = await svc.latest_run(session, project_id)
    return WorkflowRunOut.model_validate(run) if run else None


@router.post(
    "/projects/{project_id}/workflow/retry",
    response_model=WorkflowRunOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses={409: {"description": "The workflow is not in a failed state"}},
)
async def retry_workflow(project_id: uuid.UUID, principal: MemberDep, session: SessionDep) -> WorkflowRunOut:
    """Re-queue a failed run; it continues from its last checkpoint. Starts one if the project has none."""
    await project_svc.get_project(session, project_id)
    run = await svc.retry_or_start(session, project_id, principal)
    await session.commit()
    await session.refresh(run)
    return WorkflowRunOut.model_validate(run)
