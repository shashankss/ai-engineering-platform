"""SQLAlchemy models for the platform ERD (docs/architecture/data-model.md)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.domain.enums import (
    A2ATaskState,
    ActorType,
    AgentRole,
    ApprovalStatus,
    ApprovalType,
    ArtifactKind,
    CIStatus,
    DependencyRelation,
    ExecutionStatus,
    ExternalSystem,
    MessageDirection,
    Priority,
    ProjectHealth,
    ProjectStatus,
    PullRequestState,
    RequirementStatus,
    TaskKind,
    TaskStatus,
    TestRunSource,
    TestRunStatus,
    ToolDecision,
    UserRole,
    WebhookSource,
    WebhookStatus,
    WorkflowStatus,
    WorkspaceStatus,
)
from app.persistence.base import (
    Base,
    BigIntPK,
    TimestampMixin,
    UUIDPKMixin,
    enum_text,
    utcnow,
    uuid7,
)

Money = Numeric(12, 4)
TZ = DateTime(timezone=True)


def _fk(target: str, *, nullable: bool = False, ondelete: str | None = "CASCADE") -> Any:
    return mapped_column(ForeignKey(target, ondelete=ondelete), nullable=nullable)


# --------------------------------------------------------------------------- users & projects


class User(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        Index(
            "uq_users_oidc_subject",
            "oidc_subject",
            unique=True,
            postgresql_where=text("oidc_subject IS NOT NULL"),
            sqlite_where=text("oidc_subject IS NOT NULL"),
        ),
    )

    email: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str] = mapped_column(String(200))
    role: Mapped[UserRole] = mapped_column(enum_text(UserRole), default=UserRole.MEMBER)
    password_hash: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    oidc_subject: Mapped[str | None] = mapped_column(
        String(512)
    )  # "<issuer>|<sub>" after the first SSO login


class Project(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (
        Index("ix_projects_status", "status"),
        Index("ix_projects_owner_id", "owner_id"),
        Index(
            "uq_projects_openproject_id",
            "openproject_id",
            unique=True,
            postgresql_where=text("openproject_id IS NOT NULL"),
            sqlite_where=text("openproject_id IS NOT NULL"),
        ),
        CheckConstraint("budget_usd IS NULL OR budget_usd > 0", name="budget_positive"),
    )

    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[ProjectStatus] = mapped_column(enum_text(ProjectStatus), default=ProjectStatus.DRAFT)
    health: Mapped[ProjectHealth] = mapped_column(enum_text(ProjectHealth), default=ProjectHealth.GREEN)
    owner_id: Mapped[uuid.UUID] = _fk("users.id", ondelete="RESTRICT")
    openproject_id: Mapped[int | None] = mapped_column(Integer)
    openproject_sync_dirty: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    openproject_synced_at: Mapped[datetime | None] = mapped_column(TZ)
    openproject_reconciled_at: Mapped[datetime | None] = mapped_column(TZ)
    openproject_sync_error: Mapped[str | None] = mapped_column(Text)
    budget_usd: Mapped[Decimal | None] = mapped_column(Money)
    spent_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal(0), server_default=text("0"))
    # Bumped explicitly on user-visible edits; not an ORM version_id_col, because background jobs (health,
    # sync bookkeeping) update projects concurrently and must not fail each other with StaleDataError.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))

    owner: Mapped[User] = relationship(lazy="raise")
    requirements: Mapped[list[Requirement]] = relationship(
        back_populates="project", lazy="raise", order_by="Requirement.revision"
    )


class Requirement(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "requirements"
    __table_args__ = (UniqueConstraint("project_id", "revision"),)

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    raw_text: Mapped[str] = mapped_column(Text)
    srs_artifact_id: Mapped[uuid.UUID | None] = _fk("artifacts.id", nullable=True, ondelete="SET NULL")
    acceptance_criteria: Mapped[list[Any] | None] = mapped_column()
    status: Mapped[RequirementStatus] = mapped_column(
        enum_text(RequirementStatus), default=RequirementStatus.SUBMITTED
    )

    project: Mapped[Project] = relationship(back_populates="requirements", lazy="raise")


# --------------------------------------------------------------------------- tasks


class Task(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_project_id_status", "project_id", "status"),
        Index("ix_tasks_parent_id", "parent_id"),
        Index(
            "ix_tasks_sync_dirty",
            "project_id",
            postgresql_where=text("openproject_sync_dirty"),
            sqlite_where=text("openproject_sync_dirty = 1"),
        ),
        Index(
            "uq_tasks_openproject_id",
            "openproject_id",
            unique=True,
            postgresql_where=text("openproject_id IS NOT NULL"),
            sqlite_where=text("openproject_id IS NOT NULL"),
        ),
    )

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    parent_id: Mapped[uuid.UUID | None] = _fk("tasks.id", nullable=True)
    kind: Mapped[TaskKind] = mapped_column(enum_text(TaskKind))
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[TaskStatus] = mapped_column(enum_text(TaskStatus), default=TaskStatus.NEW)
    priority: Mapped[Priority] = mapped_column(enum_text(Priority), default=Priority.NORMAL)
    assigned_agent: Mapped[str | None] = mapped_column(String(120))
    openproject_id: Mapped[int | None] = mapped_column(Integer)
    openproject_lock_version: Mapped[int | None] = mapped_column(Integer)
    # Row-level outbox: set in the same transaction as a local change; the worker pushes and clears it.
    openproject_sync_dirty: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    openproject_sync_error: Mapped[str | None] = mapped_column(Text)
    synced_at: Mapped[datetime | None] = mapped_column(TZ)
    # User-facing optimistic-lock version (If-Match). Bumped explicitly on content changes only, so background
    # sync bookkeeping (openproject_* / synced_at) never causes spurious 412s for people editing the task.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))


class TaskDependency(Base):
    __tablename__ = "task_dependencies"
    __table_args__ = (
        CheckConstraint("task_id <> depends_on_task_id", name="no_self_dependency"),
        Index("ix_task_dependencies_depends_on_task_id", "depends_on_task_id"),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    depends_on_task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True
    )
    relation: Mapped[DependencyRelation] = mapped_column(
        enum_text(DependencyRelation), default=DependencyRelation.BLOCKS
    )
    openproject_relation_id: Mapped[int | None] = mapped_column(Integer)
    openproject_sync_error: Mapped[str | None] = mapped_column(Text)


# --------------------------------------------------------------------------- agents & executions


class AgentDefinition(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "agent_definitions"

    name: Mapped[str] = mapped_column(String(120), unique=True)
    role: Mapped[AgentRole] = mapped_column(enum_text(AgentRole))
    card_url: Mapped[str] = mapped_column(Text)
    card: Mapped[dict[str, Any]] = mapped_column(default=dict)
    card_sha256: Mapped[str | None] = mapped_column(String(64))
    default_model: Mapped[str | None] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    last_seen_at: Mapped[datetime | None] = mapped_column(TZ)


class AgentExecution(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "agent_executions"
    __table_args__ = (
        Index("ix_agent_executions_project_started", "project_id", "started_at"),
        Index("ix_agent_executions_agent_status", "agent_id", "status"),
        Index("ix_agent_executions_task_id", "task_id"),
        Index(
            "ix_agent_executions_active",
            "status",
            postgresql_where=text("status IN ('queued','running','waiting')"),
        ),
        CheckConstraint("attempt >= 1", name="attempt_positive"),
    )

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    task_id: Mapped[uuid.UUID | None] = _fk("tasks.id", nullable=True, ondelete="SET NULL")
    agent_id: Mapped[uuid.UUID] = _fk("agent_definitions.id", ondelete="RESTRICT")
    parent_execution_id: Mapped[uuid.UUID | None] = _fk(
        "agent_executions.id", nullable=True, ondelete="SET NULL"
    )
    skill: Mapped[str] = mapped_column(String(120))
    workflow_node: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[ExecutionStatus] = mapped_column(
        enum_text(ExecutionStatus), default=ExecutionStatus.QUEUED
    )
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    model: Mapped[str | None] = mapped_column(String(200))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    cost_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal(0), server_default=text("0"))
    started_at: Mapped[datetime | None] = mapped_column(TZ)
    finished_at: Mapped[datetime | None] = mapped_column(TZ)
    error_class: Mapped[str | None] = mapped_column(String(200))
    error_message: Mapped[str | None] = mapped_column(Text)


class LLMCall(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "llm_calls"
    __table_args__ = (
        Index("ix_llm_calls_execution_id", "execution_id"),
        Index("ix_llm_calls_model_created_at", "model", "created_at"),
    )

    execution_id: Mapped[uuid.UUID] = _fk("agent_executions.id")
    model: Mapped[str] = mapped_column(String(200))
    provider: Mapped[str | None] = mapped_column(String(120))
    generation_id: Mapped[str | None] = mapped_column(String(200))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal | None] = mapped_column(Money)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32))
    trace_artifact_id: Mapped[uuid.UUID | None] = _fk("artifacts.id", nullable=True, ondelete="SET NULL")


class ToolInvocation(UUIDPKMixin, TimestampMixin, Base):
    """One MCP tool call, recorded by the gateway before it runs (allowed or denied) and completed after."""

    __tablename__ = "tool_invocations"
    __table_args__ = (
        Index("ix_tool_invocations_execution_id", "execution_id"),
        Index("ix_tool_invocations_workspace", "workspace_key"),
    )

    execution_id: Mapped[uuid.UUID] = _fk("agent_executions.id")
    server: Mapped[str] = mapped_column(String(64))
    tool: Mapped[str] = mapped_column(String(120))
    args_digest: Mapped[str] = mapped_column(String(64))
    args_redacted: Mapped[dict[str, Any] | None] = mapped_column()
    decision: Mapped[ToolDecision] = mapped_column(enum_text(ToolDecision))
    exit_code: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    output_artifact_id: Mapped[uuid.UUID | None] = _fk("artifacts.id", nullable=True, ondelete="SET NULL")
    workspace_key: Mapped[str | None] = mapped_column(String(64))
    agent: Mapped[str | None] = mapped_column(String(120))
    reason: Mapped[str | None] = mapped_column(Text)  # why a call was denied
    result_summary: Mapped[str | None] = mapped_column(Text)  # content-free summary (sizes, counts, codes)
    error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(TZ)


class A2ATask(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "a2a_tasks"
    __table_args__ = (
        Index("ix_a2a_tasks_state_last_event_at", "state", "last_event_at"),
        Index(
            "uq_a2a_tasks_idempotency_key",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
            sqlite_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    execution_id: Mapped[uuid.UUID] = _fk("agent_executions.id")
    remote_task_id: Mapped[str] = mapped_column(String(200), unique=True)
    context_id: Mapped[str | None] = mapped_column(String(200))
    agent_url: Mapped[str] = mapped_column(Text)
    state: Mapped[A2ATaskState] = mapped_column(enum_text(A2ATaskState), default=A2ATaskState.SUBMITTED)
    callback_token_hash: Mapped[str | None] = mapped_column(String(128))
    last_event_at: Mapped[datetime | None] = mapped_column(TZ)
    # Async delegation (Phase 4): one live task per workflow step. Cleared when a failed task is superseded.
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    # The terminal A2A Task as received (callback or tasks/get); the skill result is read from it.
    result: Mapped[dict[str, Any] | None] = mapped_column()


class A2AMessage(UUIDPKMixin, Base):
    __tablename__ = "a2a_messages"
    __table_args__ = (Index("ix_a2a_messages_a2a_task_id", "a2a_task_id"),)

    a2a_task_id: Mapped[uuid.UUID] = _fk("a2a_tasks.id")
    message_id: Mapped[str] = mapped_column(String(200), unique=True)
    direction: Mapped[MessageDirection] = mapped_column(enum_text(MessageDirection))
    role: Mapped[str] = mapped_column(String(16))
    parts_summary: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(TZ, default=utcnow)


class Artifact(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        Index("ix_artifacts_project_kind_version", "project_id", "kind", "version"),
        CheckConstraint("size_bytes >= 0", name="size_non_negative"),
    )

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    a2a_task_id: Mapped[uuid.UUID | None] = _fk("a2a_tasks.id", nullable=True, ondelete="SET NULL")
    kind: Mapped[ArtifactKind] = mapped_column(enum_text(ArtifactKind))
    name: Mapped[str] = mapped_column(String(255))
    version: Mapped[int] = mapped_column(Integer, default=1)
    uri: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    content_type: Mapped[str] = mapped_column(String(200))


# --------------------------------------------------------------------------- source control & QA


class GitHubRepository(UUIDPKMixin, TimestampMixin, Base):
    """The repository a project develops in. Several projects may share one repo (e.g. a test repo): their
    branches are separated by the per-project prefix `ai/<project slug>/`."""

    __tablename__ = "github_repositories"
    __table_args__ = (Index("ix_github_repositories_repo_id", "github_repo_id"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), unique=True)
    github_repo_id: Mapped[int] = mapped_column(BigInteger)
    full_name: Mapped[str] = mapped_column(String(200))
    installation_id: Mapped[int | None] = mapped_column(BigInteger)
    default_branch: Mapped[str] = mapped_column(String(200), default="main")


class PullRequest(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "pull_requests"
    __table_args__ = (
        UniqueConstraint("repository_id", "number"),
        Index("ix_pull_requests_head_sha", "head_sha"),
    )

    repository_id: Mapped[uuid.UUID] = _fk("github_repositories.id")
    task_id: Mapped[uuid.UUID | None] = _fk("tasks.id", nullable=True, ondelete="SET NULL")
    number: Mapped[int] = mapped_column(Integer)
    github_pr_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    head_branch: Mapped[str] = mapped_column(String(255))
    head_sha: Mapped[str] = mapped_column(String(40))
    state: Mapped[PullRequestState] = mapped_column(
        enum_text(PullRequestState), default=PullRequestState.OPEN
    )
    ci_status: Mapped[CIStatus] = mapped_column(enum_text(CIStatus), default=CIStatus.PENDING)
    url: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(String(255))
    base_branch: Mapped[str | None] = mapped_column(String(255))
    ci_checked_at: Mapped[datetime | None] = mapped_column(TZ)


class Workspace(UUIDPKMixin, TimestampMixin, Base):
    """A task's working copy: a clone on the task branch plus a sandbox container, run by the MCP gateway."""

    __tablename__ = "workspaces"
    __table_args__ = (Index("ix_workspaces_project_task", "project_id", "task_id"),)

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    task_id: Mapped[uuid.UUID | None] = _fk("tasks.id", nullable=True, ondelete="SET NULL")
    key: Mapped[str] = mapped_column(String(64), unique=True)  # the gateway's workspace id
    repo_full_name: Mapped[str] = mapped_column(String(200))
    branch: Mapped[str] = mapped_column(String(255))
    base_branch: Mapped[str] = mapped_column(String(255))
    head_sha: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[WorkspaceStatus] = mapped_column(
        enum_text(WorkspaceStatus), default=WorkspaceStatus.ACTIVE
    )
    destroyed_at: Mapped[datetime | None] = mapped_column(TZ)


class TestRun(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "test_runs"
    __test__ = False  # not a pytest class
    __table_args__ = (
        Index("ix_test_runs_task_created", "task_id", "created_at"),
        Index("ix_test_runs_head_sha", "head_sha"),
    )

    task_id: Mapped[uuid.UUID] = _fk("tasks.id")
    pull_request_id: Mapped[uuid.UUID | None] = _fk("pull_requests.id", nullable=True, ondelete="SET NULL")
    source: Mapped[TestRunSource] = mapped_column(enum_text(TestRunSource))
    head_sha: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[TestRunStatus] = mapped_column(enum_text(TestRunStatus), default=TestRunStatus.RUNNING)
    total: Mapped[int | None] = mapped_column(Integer)
    failed: Mapped[int | None] = mapped_column(Integer)
    report_artifact_id: Mapped[uuid.UUID | None] = _fk("artifacts.id", nullable=True, ondelete="SET NULL")
    github_check_suite_id: Mapped[int | None] = mapped_column(BigInteger)


# --------------------------------------------------------------------------- workflow & governance


class WorkflowRun(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "workflow_runs"
    __table_args__ = (
        Index("ix_workflow_runs_project_id", "project_id"),
        Index("ix_workflow_runs_status", "status"),
    )

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    graph_name: Mapped[str] = mapped_column(String(120))
    thread_id: Mapped[str] = mapped_column(String(200), unique=True)
    status: Mapped[WorkflowStatus] = mapped_column(enum_text(WorkflowStatus), default=WorkflowStatus.QUEUED)
    current_node: Mapped[str | None] = mapped_column(String(120))
    pending_interrupt: Mapped[dict[str, Any] | None] = mapped_column()
    # Set together with status=queued when a human decision resumes an interrupted run.
    resume_payload: Mapped[dict[str, Any] | None] = mapped_column()
    outcome: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    started_at: Mapped[datetime | None] = mapped_column(TZ)
    finished_at: Mapped[datetime | None] = mapped_column(TZ)


class Approval(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "approvals"
    __table_args__ = (
        Index("ix_approvals_pending_project", "project_id", postgresql_where=text("status = 'pending'")),
        Index("ix_approvals_type_status", "type", "status"),
    )

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    workflow_run_id: Mapped[uuid.UUID | None] = _fk("workflow_runs.id", nullable=True, ondelete="SET NULL")
    type: Mapped[ApprovalType] = mapped_column(enum_text(ApprovalType))
    status: Mapped[ApprovalStatus] = mapped_column(enum_text(ApprovalStatus), default=ApprovalStatus.PENDING)
    requested_by: Mapped[str] = mapped_column(String(200))
    decided_by: Mapped[uuid.UUID | None] = _fk("users.id", nullable=True, ondelete="RESTRICT")
    decision_comment: Mapped[str | None] = mapped_column(Text)
    context: Mapped[dict[str, Any]] = mapped_column(default=dict)
    due_at: Mapped[datetime | None] = mapped_column(TZ)
    decided_at: Mapped[datetime | None] = mapped_column(TZ)


class AuditEvent(Base):
    """Append-only (UPDATE/DELETE rejected by trigger on PostgreSQL), except the outbox `published` flag."""

    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_project_occurred", "project_id", "occurred_at"),
        Index("ix_audit_events_entity", "entity_type", "entity_id"),
        Index(
            "ix_audit_events_unpublished",
            "id",
            postgresql_where=text("NOT published"),
            sqlite_where=text("published = 0"),
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    event_id: Mapped[uuid.UUID] = mapped_column(unique=True, default=uuid7)
    occurred_at: Mapped[datetime] = mapped_column(TZ, default=utcnow)
    actor_type: Mapped[ActorType] = mapped_column(enum_text(ActorType))
    actor_id: Mapped[str] = mapped_column(String(200))
    event_type: Mapped[str] = mapped_column(String(120))
    event_version: Mapped[int] = mapped_column(Integer, default=1)
    entity_type: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[uuid.UUID | None] = mapped_column()
    project_id: Mapped[uuid.UUID | None] = mapped_column()
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    trace_id: Mapped[str | None] = mapped_column(String(64))
    published: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))


class WebhookEvent(UUIDPKMixin, Base):
    __tablename__ = "webhook_events"
    __table_args__ = (
        UniqueConstraint("source", "delivery_id"),
        Index("ix_webhook_events_status_received", "status", "received_at"),
    )

    source: Mapped[WebhookSource] = mapped_column(enum_text(WebhookSource))
    delivery_id: Mapped[str] = mapped_column(String(200))
    event_type: Mapped[str] = mapped_column(String(120))
    signature_valid: Mapped[bool] = mapped_column(Boolean)
    payload: Mapped[dict[str, Any] | None] = mapped_column()
    status: Mapped[WebhookStatus] = mapped_column(enum_text(WebhookStatus), default=WebhookStatus.RECEIVED)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    project_id: Mapped[uuid.UUID | None] = _fk("projects.id", nullable=True, ondelete="SET NULL")
    received_at: Mapped[datetime] = mapped_column(TZ, default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(TZ)


class ExternalSyncLog(UUIDPKMixin, Base):
    __tablename__ = "external_sync_log"

    system: Mapped[ExternalSystem] = mapped_column(enum_text(ExternalSystem))
    idempotency_key: Mapped[str] = mapped_column(String(255), unique=True)
    operation: Mapped[str] = mapped_column(String(120))
    external_id: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(TZ, default=utcnow)


class IdempotencyRecord(Base):
    """Stored responses for `Idempotency-Key` on mutating API calls (24 h)."""

    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    principal: Mapped[str] = mapped_column(String(200), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int] = mapped_column(Integer)
    response_body: Mapped[dict[str, Any]] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(TZ, default=utcnow)


__all__ = [
    "A2AMessage",
    "A2ATask",
    "AgentDefinition",
    "AgentExecution",
    "Approval",
    "Artifact",
    "AuditEvent",
    "ExternalSyncLog",
    "GitHubRepository",
    "IdempotencyRecord",
    "LLMCall",
    "Project",
    "PullRequest",
    "Requirement",
    "Task",
    "TaskDependency",
    "TestRun",
    "ToolInvocation",
    "User",
    "WebhookEvent",
    "WorkflowRun",
    "uuid7",
]
