"""API-facing Pydantic schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, PlainSerializer, StringConstraints

from app.domain.enums import ProjectHealth, ProjectStatus, RequirementStatus, UserRole

# Money is always serialised as a 2-dp string (no float rounding, stable across DB/in-memory values).
Money = Annotated[Decimal, PlainSerializer(lambda v: f"{v:.2f}", return_type=str, when_used="json")]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------- auth / users


class LoginRequest(BaseModel):
    email: EmailStr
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


class ProjectSummary(BaseModel):
    tasks_by_status: dict[str, int]
    pending_approvals: int
    active_executions: int


class ProjectDetail(ProjectOut):
    summary: ProjectSummary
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
