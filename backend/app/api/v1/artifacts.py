from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from app.api.deps import SessionDep, ViewerDep
from app.core.errors import NotFound
from app.domain.enums import ArtifactKind
from app.domain.schemas import ArtifactOut
from app.integrations.storage.port import ArtifactNotFound, ArtifactStore
from app.services import artifacts as svc
from app.services import projects as project_svc

router = APIRouter(tags=["artifacts"])


def get_store(request: Request) -> ArtifactStore:
    store: ArtifactStore = request.app.state.artifacts
    return store


@router.get("/projects/{project_id}/artifacts", response_model=list[ArtifactOut])
async def list_artifacts(
    project_id: uuid.UUID, _: ViewerDep, session: SessionDep, kind: ArtifactKind | None = None
) -> list[ArtifactOut]:
    await project_svc.get_project(session, project_id)
    return [ArtifactOut.model_validate(a) for a in await svc.list_artifacts(session, project_id, kind)]


@router.get("/artifacts/{artifact_id}", response_model=ArtifactOut)
async def get_artifact(artifact_id: uuid.UUID, _: ViewerDep, session: SessionDep) -> ArtifactOut:
    return ArtifactOut.model_validate(await svc.get_artifact(session, artifact_id))


@router.get("/artifacts/{artifact_id}/content")
async def artifact_content(
    artifact_id: uuid.UUID, _: ViewerDep, session: SessionDep, store: ArtifactStore = Depends(get_store)
) -> Response:
    a = await svc.get_artifact(session, artifact_id)
    try:
        data = await store.get(a.uri)
    except ArtifactNotFound as exc:
        raise NotFound("Artifact content is missing from the store") from exc
    return Response(
        data,
        media_type=a.content_type,
        headers={
            "ETag": f'"{a.sha256}"',
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )
