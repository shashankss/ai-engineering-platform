"""API-facing Pydantic schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, StringConstraints

from app.domain.enums import (
    DependencyRelation,
    Priority,
    ProjectHealth,
    ProjectStatus,
    RequirementStatus,
    TaskKind,
    TaskStatus,
    UserRole,
)

# Money is always serialised as a 2-dp string (no float rounding, stable across DB/in-memory values).
Money = Annotated[Decimal, PlainSerializer(lambda v: f"{v:.2f}", return_type=str, when_used="json")]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------- auth / users


class LoginRequest(BaseModel):
    # Not EmailStr: login only needs to match a stored account, and strict validation rejects internal
    # domains (e.g. admin@corp.local) that self-hosted installs commonly use.
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=320)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=256)]


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 (OAuth2 token type, not a secret)
    expires_in: int


class UserOut(ORM):
    id: uuid.UUID
    email: str
    display_name: str
    role: UserRole


# ---------------------------------------------------------------- projects

FullRepoName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=200)]


class RepoSpec(BaseModel):
    mode: Literal["create", "existing"]
    full_name: FullRepoName | None = None


class ProjectCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=120)]
    requirement_text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=20, max_length=50_000)
    ]
    description: Annotated[str, StringConstraints(max_length=2000)] | None = None
    repo: RepoSpec | None = None
    budget_usd: Annotated[Decimal, Field(gt=0, max_digits=10, decimal_places=2)] | None = None


class RequirementOut(ORM):
    id: uuid.UUID
    revision: int
    raw_text: str
    status: RequirementStatus
    created_at: datetime


class ProjectOut(ORM):
    id: uuid.UUID
    slug: str
    name: str
    description: str | None
    status: ProjectStatus
    health: ProjectHealth
    owner_id: uuid.UUID
    openproject_id: int | None
    budget_usd: Money | None
    spent_usd: Money
    version: int
    created_at: datetime
    updated_at: datetime


class OpenProjectLink(BaseModel):
    enabled: bool
    project_id: int | None
    url: str | None
    synced_at: datetime | None
    sync_pending: bool
    error: str | None


class ProjectSummary(BaseModel):
    tasks_by_status: dict[str, int]
    pending_approvals: int
    active_executions: int


class ProjectDetail(ProjectOut):
    summary: ProjectSummary
    openproject: OpenProjectLink
    latest_requirement: RequirementOut | None


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None


class TimelineEvent(BaseModel):
    event_id: uuid.UUID
    event_type: str
    occurred_at: datetime
    actor_type: str
    actor_id: str
    entity_type: str
    entity_id: uuid.UUID | None
    data: dict[str, object]


class PortfolioOverview(BaseModel):
    projects_by_status: dict[str, int]
    projects_by_health: dict[str, int]
    pending_approvals: int
    blocked_tasks: int
    active_executions: int


# ---------------------------------------------------------------- tasks

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
LongText = Annotated[str, StringConstraints(max_length=20_000)]


class TaskCreate(BaseModel):
    kind: TaskKind
    title: Title
    description: LongText | None = None
    priority: Priority = Priority.NORMAL
    parent_id: uuid.UUID | None = None


class TaskUpdate(BaseModel):
    title: Title | None = None
    description: LongText | None = None
    status: TaskStatus | None = None
    priority: Priority | None = None


class DependencyCreate(BaseModel):
    depends_on_task_id: uuid.UUID
    relation: DependencyRelation = DependencyRelation.BLOCKS


class DependencyOut(ORM):
    task_id: uuid.UUID
    depends_on_task_id: uuid.UUID
    relation: DependencyRelation
    openproject_relation_id: int | None
    openproject_sync_error: str | None


class TaskOut(ORM):
    id: uuid.UUID
    project_id: uuid.UUID
    parent_id: uuid.UUID | None
    kind: TaskKind
    title: str
    description: str | None
    status: TaskStatus
    priority: Priority
    assigned_agent: str | None
    openproject_id: int | None
    openproject_sync_dirty: bool
    openproject_sync_error: str | None
    synced_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime


class TaskBoard(BaseModel):
    tasks: list[TaskOut]
    dependencies: list[DependencyOut]
    openproject_url: str | None
