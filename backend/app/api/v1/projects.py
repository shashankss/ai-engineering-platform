from __future__ import annotations

import hashlib
import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, Response, status
from fastapi.responses import JSONResponse

from app.api.deps import MemberDep, SessionDep, SettingsDep, ViewerDep
from app.core.errors import Conflict
from app.domain.enums import ProjectHealth, ProjectStatus
from app.domain.schemas import (
    OpenProjectLink,
    Page,
    PortfolioOverview,
    ProjectCreate,
    ProjectDetail,
    ProjectOut,
    RequirementOut,
    TimelineEvent,
)
from app.persistence.models import IdempotencyRecord
from app.services import projects as svc
from app.services import workflows as wf_svc

router = APIRouter(tags=["projects"])


@router.post(
    "/projects",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ProjectOut,
    responses={409: {"description": "Idempotency-Key reused with a different body"}},
)
async def create_project(
    body: ProjectCreate,
    principal: MemberDep,
    session: SessionDep,
    settings: SettingsDep,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=255)] = None,
) -> JSONResponse | ProjectOut:
    request_hash = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    if idempotency_key:
        prior = await session.get(IdempotencyRecord, (idempotency_key, principal.actor_id))
        if prior:
            if prior.request_hash != request_hash:
                raise Conflict("Idempotency-Key was already used with a different request body")
            return JSONResponse(
                prior.response_body, status_code=prior.status_code, headers={"Idempotent-Replayed": "true"}
            )

    project, _req = await svc.create_project(session, principal, body, settings.default_project_budget_usd)
    run = wf_svc.enqueue_run(session, project.id, principal) if settings.workflow_autostart else None
    out = ProjectOut.model_validate(project)
    if idempotency_key:
        session.add(
            IdempotencyRecord(
                key=idempotency_key,
                principal=principal.actor_id,
                request_hash=request_hash,
                status_code=202,
                response_body=out.model_dump(mode="json"),
            )
        )
    await svc.commit_or_conflict(session, "Concurrent request conflict (slug or Idempotency-Key); retry")
    response.headers["Location"] = f"/api/v1/projects/{project.id}"
    if run is not None:  # the worker picks the queued run up within seconds
        response.headers["X-Workflow-Run-Id"] = str(run.id)
        response.headers["X-Workflow-Status-Url"] = f"/api/v1/projects/{project.id}/workflow"
    return out


@router.get("/projects", response_model=Page[ProjectOut])
async def list_projects(
    _: ViewerDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
    status_: Annotated[ProjectStatus | None, Query(alias="status")] = None,
    health: ProjectHealth | None = None,
    owner: uuid.UUID | None = None,
) -> Page[ProjectOut]:
    rows, nxt = await svc.list_projects(
        session, limit=limit, cursor=cursor, status=status_, health=health, owner_id=owner
    )
    return Page[ProjectOut](items=[ProjectOut.model_validate(r) for r in rows], next_cursor=nxt)


@router.get("/projects/{project_id}", response_model=ProjectDetail)
async def get_project(
    project_id: uuid.UUID, _: ViewerDep, session: SessionDep, settings: SettingsDep
) -> ProjectDetail:
    project = await svc.get_project(session, project_id)
    summary = await svc.project_summary(session, project_id)
    req = await svc.latest_requirement(session, project_id)
    op_url = (
        f"{settings.openproject_public_url.rstrip('/')}/projects/{project.openproject_id}"
        if settings.openproject_public_url and project.openproject_id
        else None
    )
    return ProjectDetail(
        **ProjectOut.model_validate(project).model_dump(),
        summary=summary,
        openproject=OpenProjectLink(
            enabled=settings.openproject_enabled,
            project_id=project.openproject_id,
            url=op_url,
            synced_at=project.openproject_synced_at,
            sync_pending=project.openproject_sync_dirty,
            error=project.openproject_sync_error,
        ),
        latest_requirement=RequirementOut.model_validate(req) if req else None,
    )


@router.get("/projects/{project_id}/timeline", response_model=Page[TimelineEvent])
async def project_timeline(
    project_id: uuid.UUID,
    _: ViewerDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    cursor: Annotated[int | None, Query(description="Return events older than this audit id")] = None,
) -> Page[TimelineEvent]:
    await svc.get_project(session, project_id)
    rows = await svc.project_timeline(session, project_id, limit + 1, cursor)
    nxt = str(rows[limit - 1].id) if len(rows) > limit else None
    items = [
        TimelineEvent(
            event_id=r.event_id,
            event_type=r.event_type,
            occurred_at=r.occurred_at,
            actor_type=r.actor_type.value,
            actor_id=r.actor_id,
            entity_type=r.entity_type,
            entity_id=r.entity_id,
            data=r.payload,
        )
        for r in rows[:limit]
    ]
    return Page[TimelineEvent](items=items, next_cursor=nxt)


@router.get("/analytics/overview", response_model=PortfolioOverview, tags=["analytics"])
async def overview(_: ViewerDep, session: SessionDep) -> PortfolioOverview:
    return PortfolioOverview.model_validate(await svc.portfolio_overview(session))
