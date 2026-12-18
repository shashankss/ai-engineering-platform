"""Artifacts: content in the ArtifactStore, metadata (URI, SHA-256, size, version) in `artifacts`."""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.domain.enums import ArtifactKind
from app.domain.principal import SYSTEM, Principal
from app.events.outbox import record_event
from app.integrations.storage.port import ArtifactStore
from app.persistence.models import Artifact


async def next_version(session: AsyncSession, project_id: uuid.UUID, kind: ArtifactKind) -> int:
    current = await session.scalar(
        select(func.max(Artifact.version)).where(Artifact.project_id == project_id, Artifact.kind == kind)
    )
    return int(current or 0) + 1


async def save_json_artifact(
    session: AsyncSession,
    store: ArtifactStore,
    *,
    project_id: uuid.UUID,
    kind: ArtifactKind,
    name: str,
    payload: dict[str, Any],
    actor: Principal = SYSTEM,
    extra: dict[str, Any] | None = None,
    a2a_task_id: uuid.UUID | None = None,
) -> Artifact:
    """Write the JSON to the store, then add the metadata row and event to the caller's transaction.
    With `a2a_task_id`, idempotent: the artifact already saved for that agent task is returned."""
    if a2a_task_id is not None:
        existing = await session.scalar(
            select(Artifact).where(Artifact.a2a_task_id == a2a_task_id, Artifact.kind == kind)
        )
        if existing is not None:
            return existing
    version = await next_version(session, project_id, kind)
    artifact_id = uuid.uuid4()
    data = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode()
    obj = await store.put(
        f"projects/{project_id}/{kind.value}/{artifact_id}/v{version}/{kind.value}.json",
        data,
        "application/json",
    )
    row = Artifact(
        id=artifact_id,
        project_id=project_id,
        a2a_task_id=a2a_task_id,
        kind=kind,
        name=name,
        version=version,
        uri=obj.uri,
        sha256=obj.sha256,
        size_bytes=obj.size_bytes,
        content_type="application/json",
    )
    session.add(row)
    await session.flush()
    record_event(
        session,
        event_type="artifact.created",
        actor=actor,
        entity_type="artifact",
        entity_id=row.id,
        project_id=project_id,
        data={
            "kind": kind.value,
            "name": name,
            "version": version,
            "size_bytes": obj.size_bytes,
            **(extra or {}),
        },
    )
    return row


async def list_artifacts(
    session: AsyncSession, project_id: uuid.UUID, kind: ArtifactKind | None = None
) -> list[Artifact]:
    stmt = select(Artifact).where(Artifact.project_id == project_id)
    if kind is not None:
        stmt = stmt.where(Artifact.kind == kind)
    return list((await session.scalars(stmt.order_by(Artifact.kind, Artifact.version.desc()))).all())


async def get_artifact(session: AsyncSession, artifact_id: uuid.UUID) -> Artifact:
    row = await session.get(Artifact, artifact_id)
    if row is None:
        raise NotFound(f"Artifact {artifact_id} not found")
    return row


async def read_json(store: ArtifactStore, artifact: Artifact) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(await store.get(artifact.uri))
    return data
