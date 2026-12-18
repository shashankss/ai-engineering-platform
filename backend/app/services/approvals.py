"""Approvals. Agents and workflows may *request* them; only authenticated human approvers *decide* them.

A decision is recorded and the waiting workflow run is re-queued with the decision as its resume payload, in
one transaction. The API never runs the workflow itself.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, Forbidden, NotFound
from app.domain.enums import ApprovalDecision, ApprovalStatus, ApprovalType, WorkflowStatus
from app.domain.principal import Principal
from app.events.outbox import record_event
from app.persistence.base import utcnow
from app.persistence.models import Approval, WorkflowRun

_STATUS = {
    ApprovalDecision.APPROVE: ApprovalStatus.APPROVED,
    ApprovalDecision.REQUEST_CHANGES: ApprovalStatus.CHANGES_REQUESTED,
    ApprovalDecision.REJECT: ApprovalStatus.REJECTED,
}


async def ensure_pending(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    workflow_run_id: uuid.UUID,
    type_: ApprovalType,
    subject_key: str,
    context: dict[str, Any],
    requested_by: str,
    actor: Principal,
) -> Approval:
    """Idempotent: a replayed workflow node finds the approval it already requested for the same subject."""
    existing = (
        await session.scalars(
            select(Approval).where(
                Approval.workflow_run_id == workflow_run_id,
                Approval.type == type_,
            )
        )
    ).all()
    for a in existing:
        if a.context.get("subject_key") == subject_key:
            return a
    approval = Approval(
        project_id=project_id,
        workflow_run_id=workflow_run_id,
        type=type_,
        status=ApprovalStatus.PENDING,
        requested_by=requested_by,
        context={**context, "subject_key": subject_key},
    )
    session.add(approval)
    await session.flush()
    record_event(
        session,
        event_type="approval.requested",
        actor=actor,
        entity_type="approval",
        entity_id=approval.id,
        project_id=project_id,
        data={"type": type_.value, "requested_by": requested_by},
    )
    return approval


async def list_approvals(
    session: AsyncSession,
    *,
    status: ApprovalStatus | None,
    type_: ApprovalType | None,
    project_id: uuid.UUID | None,
    limit: int,
) -> list[Approval]:
    stmt = select(Approval).order_by(Approval.created_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(Approval.status == status)
    if type_:
        stmt = stmt.where(Approval.type == type_)
    if project_id:
        stmt = stmt.where(Approval.project_id == project_id)
    return list((await session.scalars(stmt)).all())


async def get_approval(
    session: AsyncSession, approval_id: uuid.UUID, *, for_update: bool = False
) -> Approval:
    a = await session.get(Approval, approval_id, with_for_update=for_update or None)
    if a is None:
        raise NotFound(f"Approval {approval_id} not found")
    return a


async def decide(
    session: AsyncSession,
    actor: Principal,
    approval_id: uuid.UUID,
    decision: ApprovalDecision,
    comment: str | None,
) -> Approval:
    if not actor.is_user:  # defence in depth: the router already requires a human approver
        raise Forbidden("Only people can decide approvals")
    approval = await get_approval(session, approval_id, for_update=True)
    if approval.status != ApprovalStatus.PENDING:
        raise Conflict(f"Approval is already {approval.status.value}")
    if approval.requested_by == actor.actor_id:
        raise Forbidden("You cannot decide an approval you requested")
    if decision == ApprovalDecision.REQUEST_CHANGES and not (comment or "").strip():
        raise Conflict("Requesting changes needs a comment saying what to change")
    run: WorkflowRun | None = None
    if approval.workflow_run_id is not None:
        run = await session.get(WorkflowRun, approval.workflow_run_id, with_for_update=True)
        waiting = (run.pending_interrupt or {}).get("approval_id") if run else None
        if run is None or run.status != WorkflowStatus.INTERRUPTED or waiting != str(approval.id):
            raise Conflict("The workflow is not waiting for this approval (yet); try again shortly")

    approval.status = _STATUS[decision]
    approval.decided_by = uuid.UUID(actor.actor_id)
    approval.decided_at = utcnow()
    approval.decision_comment = (comment or "").strip() or None
    record_event(
        session,
        event_type="approval.decided",
        actor=actor,
        entity_type="approval",
        entity_id=approval.id,
        project_id=approval.project_id,
        data={"type": approval.type.value, "decision": decision.value},
    )
    if run is not None:
        run.status = WorkflowStatus.QUEUED
        run.resume_payload = {
            "approval_id": str(approval.id),
            "decision": decision.value,
            "comment": approval.decision_comment,
            "decided_by": actor.actor_id,
        }
        record_event(
            session,
            event_type="workflow.resumed",
            actor=actor,
            entity_type="workflow_run",
            entity_id=run.id,
            project_id=run.project_id,
            data={"reason": "approval", "approval_id": str(approval.id), "decision": decision.value},
        )
    return approval
