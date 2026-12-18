"""Workflow run bookkeeping (`workflow_runs`). The graph itself runs in the worker (app/workflows).

The API never runs or enqueues workflow code: it inserts or updates a run with status `queued` in the same
transaction as the user's action, and the worker's dispatcher picks it up (same pattern as the OpenProject
row-level outbox).
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.domain.enums import WorkflowStatus
from app.domain.principal import Principal
from app.events.outbox import record_event
from app.persistence.base import utcnow
from app.persistence.models import WorkflowRun

LIFECYCLE = "lifecycle"


def enqueue_run(session: AsyncSession, project_id: uuid.UUID, actor: Principal) -> WorkflowRun:
    run_id = uuid.uuid4()
    run = WorkflowRun(
        id=run_id,
        project_id=project_id,
        graph_name=LIFECYCLE,
        thread_id=f"{LIFECYCLE}:{run_id}",
        status=WorkflowStatus.QUEUED,
    )
    session.add(run)
    record_event(
        session,
        event_type="workflow.started",
        actor=actor,
        entity_type="workflow_run",
        entity_id=run_id,
        project_id=project_id,
        data={"graph": LIFECYCLE, "status": "queued"},
    )
    return run


async def latest_run(session: AsyncSession, project_id: uuid.UUID) -> WorkflowRun | None:
    return await session.scalar(
        select(WorkflowRun)
        .where(WorkflowRun.project_id == project_id)
        .order_by(WorkflowRun.created_at.desc(), WorkflowRun.id.desc())
        .limit(1)
    )


async def retry_or_start(session: AsyncSession, project_id: uuid.UUID, actor: Principal) -> WorkflowRun:
    """Re-queue a failed run (it continues from its last checkpoint), or start one if none exists."""
    run = await latest_run(session, project_id)
    if run is None:
        return enqueue_run(session, project_id, actor)
    if run.status != WorkflowStatus.FAILED:
        raise Conflict(f"The workflow is {run.status.value}; only a failed workflow can be retried")
    run.status = WorkflowStatus.QUEUED
    run.error = None
    record_event(
        session,
        event_type="workflow.resumed",
        actor=actor,
        entity_type="workflow_run",
        entity_id=run.id,
        project_id=project_id,
        data={"reason": "retry"},
    )
    return run


async def get_run(session: AsyncSession, run_id: uuid.UUID, *, for_update: bool = False) -> WorkflowRun:
    run = await session.get(WorkflowRun, run_id, with_for_update=for_update or None)
    if run is None:
        raise NotFound(f"Workflow run {run_id} not found")
    return run


async def claim_queued(session: AsyncSession, limit: int = 10) -> list[uuid.UUID]:
    """Atomically move queued runs to running. Safe with several dispatchers (conditional UPDATE)."""
    stmt = (
        select(WorkflowRun.id)
        .where(WorkflowRun.status == WorkflowStatus.QUEUED)
        .order_by(WorkflowRun.updated_at)
        .limit(limit)
    )
    if session.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)
    claimed: list[uuid.UUID] = []
    for run_id in (await session.scalars(stmt)).all():
        res = await session.execute(
            update(WorkflowRun)
            .where(WorkflowRun.id == run_id, WorkflowRun.status == WorkflowStatus.QUEUED)
            .values(status=WorkflowStatus.RUNNING, updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        if res.rowcount:  # type: ignore[attr-defined]
            claimed.append(run_id)
    return claimed


async def stale_running(session: AsyncSession, older_than_seconds: int) -> list[uuid.UUID]:
    cutoff = utcnow() - timedelta(seconds=older_than_seconds)
    return list(
        (
            await session.scalars(
                select(WorkflowRun.id).where(
                    WorkflowRun.status == WorkflowStatus.RUNNING, WorkflowRun.updated_at < cutoff
                )
            )
        ).all()
    )


async def requeue(session: AsyncSession, run_id: uuid.UUID) -> bool:
    res = await session.execute(
        update(WorkflowRun)
        .where(WorkflowRun.id == run_id, WorkflowRun.status == WorkflowStatus.RUNNING)
        .values(status=WorkflowStatus.QUEUED, updated_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    return bool(res.rowcount)  # type: ignore[attr-defined]
