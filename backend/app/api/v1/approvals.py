from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.api.deps import ApproverDep, SessionDep, ViewerDep
from app.domain.enums import ApprovalStatus, ApprovalType
from app.domain.schemas import ApprovalDecisionIn, ApprovalOut, ApprovalWithProject
from app.persistence.models import Project
from app.services import approvals as svc

router = APIRouter(tags=["approvals"])


@router.get("/approvals", response_model=list[ApprovalWithProject])
async def list_approvals(
    _: ViewerDep,
    session: SessionDep,
    status_: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
    type_: Annotated[ApprovalType | None, Query(alias="type")] = None,
    project_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[ApprovalWithProject]:
    rows = await svc.list_approvals(session, status=status_, type_=type_, project_id=project_id, limit=limit)
    names = dict(
        (
            await session.execute(
                select(Project.id, Project.name).where(Project.id.in_({r.project_id for r in rows}))
            )
        ).all()
    )
    return [
        ApprovalWithProject(
            **ApprovalOut.model_validate(r).model_dump(), project_name=names.get(r.project_id)
        )
        for r in rows
    ]


@router.get("/approvals/{approval_id}", response_model=ApprovalWithProject)
async def get_approval(approval_id: uuid.UUID, _: ViewerDep, session: SessionDep) -> ApprovalWithProject:
    a = await svc.get_approval(session, approval_id)
    project = await session.get(Project, a.project_id)
    return ApprovalWithProject(
        **ApprovalOut.model_validate(a).model_dump(), project_name=project.name if project else None
    )


@router.post(
    "/approvals/{approval_id}/decision",
    response_model=ApprovalOut,
    responses={
        403: {"description": "Service/agent tokens, non-approvers, or the requester themselves"},
        409: {"description": "Already decided, or the workflow is not waiting for it"},
    },
)
async def decide(
    approval_id: uuid.UUID, body: ApprovalDecisionIn, principal: ApproverDep, session: SessionDep
) -> ApprovalOut:
    """Human-only. Records the decision and re-queues the waiting workflow with it."""
    approval = await svc.decide(session, principal, approval_id, body.decision, body.comment)
    await session.commit()
    await session.refresh(approval)
    return ApprovalOut.model_validate(approval)
