"""Internal event envelope (docs/architecture/api-contracts.md §4)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import ActorType


class Actor(BaseModel):
    type: ActorType
    id: str


class EntityRef(BaseModel):
    type: str
    id: uuid.UUID | None = None


class EventEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True)

    event_id: uuid.UUID
    event_type: str = Field(pattern=r"^[a-z0-9_]+(\.[a-z0-9_]+)+$")
    version: int = 1
    occurred_at: datetime
    actor: Actor
    project_id: uuid.UUID | None = None
    entity: EntityRef
    trace_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


# Event catalogue (v1) — producers must use one of these; consumers ignore unknown types.
EVENT_TYPES: frozenset[str] = frozenset(
    {
        "project.created",
        "project.status_changed",
        "project.health_changed",
        "project.completed",
        "project.cancelled",
        "requirement.submitted",
        "requirement.analysed",
        "requirement.approved",
        "plan.applied",
        "task.created",
        "task.updated",
        "task.status_changed",
        "task.assigned",
        "task.rework_created",
        "task.no_change_needed",
        "workflow.started",
        "workflow.node_entered",
        "workflow.interrupted",
        "workflow.resumed",
        "workflow.completed",
        "workflow.failed",
        "agent.execution.queued",
        "agent.execution.started",
        "agent.execution.progress",
        "agent.execution.succeeded",
        "agent.execution.failed",
        "agent.execution.retrying",
        "agent.execution.cancelled",
        "agent.llm_call.completed",
        "agent.tool.invoked",
        "agent.tool.denied",
        "a2a.task.submitted",
        "a2a.task.state_changed",
        "a2a.task.artifact_received",
        "artifact.created",
        "approval.requested",
        "approval.decided",
        "approval.expired",
        "github.branch_created",
        "github.pr_opened",
        "github.pr_updated",
        "github.pr_merged",
        "github.ci_completed",
        "github.repository_linked",
        "github.repository_unlinked",
        "workspace.created",
        "workspace.destroyed",
        "task.qa_completed",
        "github.pr_merge_failed",
        "release.prepared",
        "notification.sent",
        "testrun.started",
        "testrun.completed",
        "jira.sync_succeeded",
        "jira.sync_failed",
        "jira.drift_detected",
        "webhook.received",
        "webhook.rejected",
        "webhook.processed",
        "budget.threshold_reached",
        "budget.exceeded",
        "user.login_succeeded",
        "user.login_failed",
        "user.created",
    }
)
