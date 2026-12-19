"""Platform <-> Jira vocabulary and hierarchy mapping.

Defaults match a new Jira Cloud software project (statuses To Do / In Progress / In Review / Done, priorities
Highest..Lowest). Names are configurable because workflows differ per project (JIRA_STATUS_MAP etc. as JSON).

Jira statuses are coarser than the platform's, so outbound mapping is many-to-one with fallbacks: a status the
project's workflow does not have falls back to a coarser one (e.g. In Review -> In Progress). Inbound, a Jira
status that is one of the local status's candidates is "no change", so READY is not downgraded to NEW just
because both show as To Do in Jira.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import quote

from app.domain.enums import Priority, TaskKind, TaskStatus

DEFAULT_STATUS_MAP: dict[str, str] = {
    TaskStatus.NEW: "To Do",
    TaskStatus.READY: "To Do",
    TaskStatus.IN_PROGRESS: "In Progress",
    TaskStatus.IN_REVIEW: "In Review",
    TaskStatus.BLOCKED: "Blocked",
    TaskStatus.DONE: "Done",
    TaskStatus.CANCELLED: "Cancelled",
}

# If the preferred status is not reachable in the project's workflow, try these platform statuses next.
STATUS_FALLBACK: dict[str, list[str]] = {
    TaskStatus.READY: [TaskStatus.NEW],
    TaskStatus.IN_REVIEW: [TaskStatus.IN_PROGRESS],
    TaskStatus.BLOCKED: [],  # no coarser equivalent: leave the Jira status as it is
    TaskStatus.CANCELLED: [TaskStatus.DONE],
}

# Jira statuses with no 1:1 platform equivalent (inbound only).
DEFAULT_INBOUND_EXTRA: dict[str, str] = {
    "Backlog": TaskStatus.NEW,
    "Open": TaskStatus.NEW,
    "Selected for Development": TaskStatus.READY,
    "In Development": TaskStatus.IN_PROGRESS,
    "Code Review": TaskStatus.IN_REVIEW,
    "In Testing": TaskStatus.IN_REVIEW,
    "QA": TaskStatus.IN_REVIEW,
    "On Hold": TaskStatus.BLOCKED,
    "Closed": TaskStatus.DONE,
    "Resolved": TaskStatus.DONE,
    "Won't Do": TaskStatus.CANCELLED,
    "Rejected": TaskStatus.CANCELLED,
}

DEFAULT_TYPE_MAP: dict[str, str] = {
    TaskKind.EPIC: "Epic",
    TaskKind.STORY: "Story",
    TaskKind.TASK: "Task",
    TaskKind.BUG: "Bug",
    TaskKind.REWORK: "Bug",
}

DEFAULT_PRIORITY_MAP: dict[str, str] = {
    Priority.LOW: "Low",
    Priority.NORMAL: "Medium",
    Priority.HIGH: "High",
    Priority.CRITICAL: "Highest",
}

DEFAULT_PRIORITY_INBOUND_EXTRA: dict[str, str] = {"Lowest": Priority.LOW}

# Jira hierarchy levels (free plan): Epic 1, standard issue 0, sub-task -1.
LEVEL_EPIC, LEVEL_STANDARD, LEVEL_SUBTASK = 1, 0, -1


@dataclass(frozen=True)
class Vocabulary:
    status: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_STATUS_MAP))
    inbound_extra: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_INBOUND_EXTRA))
    types: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TYPE_MAP))
    priority: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PRIORITY_MAP))

    def status_candidates(self, status: TaskStatus) -> list[str]:
        """Jira status names for a platform status, preferred first, without duplicates."""
        out: list[str] = []
        for s in [status, *STATUS_FALLBACK.get(status, [])]:
            name = self.status[TaskStatus(s)]
            if name.lower() not in (n.lower() for n in out):
                out.append(name)
        return out

    def status_matches(self, status: TaskStatus, jira_name: str) -> bool:
        key = jira_name.strip().lower()
        return any(n.lower() == key for n in self.status_candidates(status))

    def status_in(self, name: str) -> TaskStatus | None:
        """Map a Jira status name to a platform status (case-insensitive); None if unknown.

        Many platform statuses can share a Jira name (NEW and READY are both To Do): the first one wins, which
        is why inbound applies only when `status_matches` is false."""
        key = name.strip().lower()
        for platform, jira_name in self.status.items():
            if jira_name.lower() == key:
                return TaskStatus(platform)
        for jira_name, platform in self.inbound_extra.items():
            if jira_name.lower() == key:
                return TaskStatus(platform)
        return None

    def type_out(self, kind: TaskKind) -> str:
        return self.types[kind]

    def priority_out(self, priority: Priority) -> str:
        return self.priority[priority]

    def priority_in(self, name: str) -> Priority | None:
        key = name.strip().lower()
        for platform, jira_name in self.priority.items():
            if jira_name.lower() == key:
                return Priority(platform)
        for jira_name, platform in DEFAULT_PRIORITY_INBOUND_EXTRA.items():
            if jira_name.lower() == key:
                return Priority(platform)
        return None

    def kind_in(self, type_name: str) -> TaskKind:
        for kind in (TaskKind.EPIC, TaskKind.STORY, TaskKind.BUG, TaskKind.TASK):
            if self.types[kind].lower() == type_name.lower():
                return kind
        return TaskKind.TASK

    @classmethod
    def from_overrides(
        cls,
        status: dict[str, str] | None = None,
        types: dict[str, str] | None = None,
        priority: dict[str, str] | None = None,
    ) -> Vocabulary:
        v = cls()
        v.status.update({TaskStatus(k): val for k, val in (status or {}).items()})
        v.types.update({TaskKind(k): val for k, val in (types or {}).items()})
        v.priority.update({Priority(k): val for k, val in (priority or {}).items()})
        return v


def level_of(kind: TaskKind, parent_level: int | None) -> int:
    """Jira hierarchy level for a platform task, given its parent's level (None: no parent).

    Platform epics are Jira Epics. A task directly under an epic (or with no parent) is a standard issue.
    Anything under a standard issue or a sub-task is a sub-task: Jira sub-tasks cannot have children."""
    if kind == TaskKind.EPIC:
        return LEVEL_EPIC
    if parent_level is None or parent_level == LEVEL_EPIC:
        return LEVEL_STANDARD
    return LEVEL_SUBTASK


def task_marker(task_id: object) -> str:
    """Stable marker embedded in issue descriptions; used to find an issue after a lost create response."""
    return f"aiep-ref:{task_id}"


def project_label(slug: str) -> str:
    """Jira label grouping a platform project's issues. Labels cannot contain spaces; max 255 characters."""
    return f"aiep-{slug}".replace(" ", "-")[:255]


def browse_base(jira_url: str) -> str | None:
    """Prefix for issue links: `<browse_base><KEY-123>`."""
    return f"{jira_url.rstrip('/')}/browse/" if jira_url else None


def label_search_url(jira_url: str, project_key: str, label: str | None) -> str | None:
    """Jira issue search showing one platform project's issues."""
    if not (jira_url and project_key and label):
        return None
    jql = f'project = "{project_key}" AND labels = "{label}" ORDER BY created ASC'
    return f"{jira_url.rstrip('/')}/issues/?jql={quote(jql)}"
