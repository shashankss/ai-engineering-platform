"""API-facing Pydantic schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, StringConstraints

from app.domain.enums import (
    A2ATaskState,
    AgentRole,
    ApprovalDecision,
    ApprovalStatus,
    ApprovalType,
    ArtifactKind,
    DependencyRelation,
    ExecutionStatus,
    Priority,
    ProjectHealth,
    ProjectStatus,
    RequirementStatus,
    TaskKind,
    TaskStatus,
    UserRole,
    WorkflowStatus,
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
    jira_label: str | None
    budget_usd: Money | None
    spent_usd: Money
    version: int
    created_at: datetime
    updated_at: datetime


class JiraLink(BaseModel):
    enabled: bool
    label: str | None
    url: str | None  # Jira issue search for this project's label
    synced_at: datetime | None
    sync_pending: bool
    error: str | None


class ProjectSummary(BaseModel):
    tasks_by_status: dict[str, int]
    pending_approvals: int
    active_executions: int


class ProjectDetail(ProjectOut):
    summary: ProjectSummary
    jira: JiraLink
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
    jira_link_id: int | None
    jira_sync_error: str | None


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
    jira_issue_id: int | None
    jira_issue_key: str | None
    jira_sync_dirty: bool
    jira_sync_error: str | None
    synced_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime


class TaskBoard(BaseModel):
    tasks: list[TaskOut]
    dependencies: list[DependencyOut]
    jira_browse_url: str | None  # issue link = jira_browse_url + jira_issue_key


# ---------------------------------------------------------------- workflow, approvals, agents, artifacts


class WorkflowRunOut(ORM):
    id: uuid.UUID
    project_id: uuid.UUID
    graph_name: str
    status: WorkflowStatus
    current_node: str | None
    pending_interrupt: dict[str, Any] | None
    outcome: str | None
    error: str | None
    attempts: int
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ApprovalOut(ORM):
    id: uuid.UUID
    project_id: uuid.UUID
    workflow_run_id: uuid.UUID | None
    type: ApprovalType
    status: ApprovalStatus
    requested_by: str
    decided_by: uuid.UUID | None
    decision_comment: str | None
    context: dict[str, Any]
    due_at: datetime | None
    decided_at: datetime | None
    created_at: datetime


class ApprovalWithProject(ApprovalOut):
    project_name: str | None = None


class ApprovalDecisionIn(BaseModel):
    decision: ApprovalDecision
    comment: Annotated[str, StringConstraints(max_length=10_000)] | None = None


class AgentOut(ORM):
    id: uuid.UUID
    name: str
    role: AgentRole
    card_url: str
    default_model: str | None
    enabled: bool
    last_seen_at: datetime | None
    skills: list[str] = []
    description: str | None = None
    version: str | None = None
    active_executions: int = 0
    failed_last_24h: int = 0
    circuit: str = "closed"


class ExecutionOut(ORM):
    id: uuid.UUID
    project_id: uuid.UUID
    task_id: uuid.UUID | None
    agent_id: uuid.UUID
    agent_name: str | None = None
    skill: str
    workflow_node: str | None
    status: ExecutionStatus
    attempt: int
    model: str | None
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Money
    started_at: datetime | None
    finished_at: datetime | None
    error_class: str | None
    error_message: str | None
    created_at: datetime


class LLMCallOut(ORM):
    id: uuid.UUID
    model: str
    provider: str | None
    generation_id: str | None
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Money | None
    latency_ms: int | None
    status: str
    created_at: datetime


class A2AMessageOut(ORM):
    message_id: str
    direction: str
    role: str
    parts_summary: dict[str, Any]
    created_at: datetime


class A2ATaskOut(ORM):
    id: uuid.UUID
    remote_task_id: str
    context_id: str | None
    agent_url: str
    state: A2ATaskState
    last_event_at: datetime | None
    messages: list[A2AMessageOut] = []


class ArtifactOut(ORM):
    id: uuid.UUID
    project_id: uuid.UUID
    kind: ArtifactKind
    name: str
    version: int
    sha256: str
    size_bytes: int
    content_type: str
    created_at: datetime


class ToolInvocationOut(ORM):
    id: uuid.UUID
    server: str
    tool: str
    decision: str
    reason: str | None
    args_redacted: dict[str, Any] | None
    exit_code: int | None
    duration_ms: int | None
    result_summary: str | None
    error: str | None
    workspace_key: str | None
    created_at: datetime


class ExecutionDetail(ExecutionOut):
    llm_calls: list[LLMCallOut]
    a2a_tasks: list[A2ATaskOut]
    artifacts: list[ArtifactOut] = []
    tool_invocations: list[ToolInvocationOut] = []


# --------------------------------------------------------------------------- development (Phase 5)


class RepositoryLink(BaseModel):
    full_name: str = Field(min_length=3, max_length=200, description="owner/name")
    default_branch: str | None = Field(default=None, max_length=200)


class RepositoryOut(ORM):
    id: uuid.UUID
    project_id: uuid.UUID
    full_name: str
    default_branch: str
    github_repo_id: int
    created_at: datetime


class TestRunOut(ORM):
    __test__ = False
    id: uuid.UUID
    task_id: uuid.UUID
    source: str
    head_sha: str | None
    status: str
    total: int | None
    failed: int | None
    created_at: datetime


class PullRequestOut(ORM):
    id: uuid.UUID
    task_id: uuid.UUID | None
    task_title: str | None = None
    project_id: uuid.UUID | None = None
    project_name: str | None = None
    number: int
    url: str | None
    title: str | None
    head_branch: str
    base_branch: str | None
    head_sha: str
    state: str
    ci_status: str
    created_at: datetime
    test_runs: list[TestRunOut] = []


class WorkspaceOut(ORM):
    id: uuid.UUID
    task_id: uuid.UUID | None
    key: str
    repo_full_name: str
    branch: str
    base_branch: str
    status: str
    created_at: datetime
    destroyed_at: datetime | None


class DevelopmentOut(BaseModel):
    repository: RepositoryOut | None
    github_configured: bool
    tools_configured: bool
    pull_requests: list[PullRequestOut]
    workspaces: list[WorkspaceOut]
    sandbox_test_runs: list[TestRunOut]
