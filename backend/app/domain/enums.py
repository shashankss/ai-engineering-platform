"""Domain enumerations. Stored as text + CHECK constraints in PostgreSQL."""

from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    ADMIN = "admin"
    APPROVER = "approver"
    MEMBER = "member"
    VIEWER = "viewer"

    @property
    def rank(self) -> int:
        return _ROLE_RANK[self]


_ROLE_RANK = {UserRole.VIEWER: 0, UserRole.MEMBER: 1, UserRole.APPROVER: 2, UserRole.ADMIN: 3}


class ProjectStatus(StrEnum):
    DRAFT = "draft"
    PLANNING = "planning"
    ARCHITECTURE = "architecture"
    DEVELOPMENT = "development"
    QA = "qa"
    RELEASE = "release"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


class ProjectHealth(StrEnum):
    GREEN = "green"
    AMBER = "amber"
    RED = "red"


class RequirementStatus(StrEnum):
    SUBMITTED = "submitted"
    ANALYSED = "analysed"
    APPROVED = "approved"
    SUPERSEDED = "superseded"


class TaskKind(StrEnum):
    EPIC = "epic"
    STORY = "story"
    TASK = "task"
    BUG = "bug"
    REWORK = "rework"


class TaskStatus(StrEnum):
    NEW = "new"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    IN_REVIEW = "in_review"
    BLOCKED = "blocked"
    DONE = "done"
    CANCELLED = "cancelled"


class Priority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    CRITICAL = "critical"


class DependencyRelation(StrEnum):
    BLOCKS = "blocks"
    FOLLOWS = "follows"


class AgentRole(StrEnum):
    SUPERVISOR = "supervisor"
    ENGINEERING = "engineering"
    QA = "qa"
    SECURITY = "security"
    DEVOPS = "devops"
    DOCS = "docs"


class ExecutionStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING = "waiting"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class A2ATaskState(StrEnum):
    SUBMITTED = "submitted"
    WORKING = "working"
    INPUT_REQUIRED = "input_required"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    REJECTED = "rejected"


class MessageDirection(StrEnum):
    OUTBOUND = "outbound"
    INBOUND = "inbound"


class ToolDecision(StrEnum):
    ALLOWED = "allowed"
    DENIED = "denied"


class ArtifactKind(StrEnum):
    ANALYSIS = "analysis"
    SRS = "srs"
    PLAN = "plan"
    REVIEW = "review"
    ARCHITECTURE = "architecture"
    SCHEMA = "schema"
    API_SPEC = "api_spec"
    TEST_REPORT = "test_report"
    LOG = "log"
    LLM_TRACE = "llm_trace"
    DEPLOY_DOC = "deploy_doc"


class WorkspaceStatus(StrEnum):
    ACTIVE = "active"
    DESTROYED = "destroyed"


class PullRequestState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    MERGED = "merged"


class CIStatus(StrEnum):
    PENDING = "pending"
    SUCCESS = "success"
    FAILURE = "failure"
    NEUTRAL = "neutral"


class TestRunSource(StrEnum):
    __test__ = False  # not a pytest class

    CI = "ci"
    SANDBOX = "sandbox"
    QA_AGENT = "qa_agent"


class TestRunStatus(StrEnum):
    __test__ = False

    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"


class ApprovalType(StrEnum):
    SRS = "srs"
    ARCHITECTURE = "architecture"
    CODE_REVIEW = "code_review"
    SECURITY = "security"
    RELEASE = "release"
    DEPLOYMENT = "deployment"
    INTERVENTION = "intervention"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    CHANGES_REQUESTED = "changes_requested"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class WorkflowStatus(StrEnum):
    QUEUED = "queued"  # waiting for a worker (new, resumed after a decision, or retried)
    RUNNING = "running"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ActorType(StrEnum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"
    WEBHOOK = "webhook"


class WebhookSource(StrEnum):
    GITHUB = "github"
    OPENPROJECT = "openproject"


class WebhookStatus(StrEnum):
    RECEIVED = "received"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"
    IGNORED = "ignored"


class ExternalSystem(StrEnum):
    OPENPROJECT = "openproject"
    GITHUB = "github"


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    REQUEST_CHANGES = "request_changes"
    REJECT = "reject"
