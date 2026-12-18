"""Platform <-> OpenProject vocabulary mapping.

Defaults match a stock OpenProject install. Status/type/priority *names* are configurable because they
vary per instance (OPENPROJECT_STATUS_MAP etc. as JSON in the environment).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.domain.enums import Priority, TaskKind, TaskStatus

DEFAULT_STATUS_MAP: dict[str, str] = {
    TaskStatus.NEW: "New",
    TaskStatus.READY: "Scheduled",
    TaskStatus.IN_PROGRESS: "In progress",
    TaskStatus.IN_REVIEW: "In testing",
    TaskStatus.BLOCKED: "On hold",
    TaskStatus.DONE: "Closed",
    TaskStatus.CANCELLED: "Rejected",
}

# OpenProject statuses with no 1:1 platform equivalent (inbound only).
DEFAULT_INBOUND_EXTRA: dict[str, str] = {
    "In specification": TaskStatus.NEW,
    "Specified": TaskStatus.NEW,
    "Confirmed": TaskStatus.READY,
    "To be scheduled": TaskStatus.READY,
    "Developed": TaskStatus.IN_REVIEW,
    "Tested": TaskStatus.IN_REVIEW,
    "Test failed": TaskStatus.IN_PROGRESS,
}

DEFAULT_TYPE_MAP: dict[str, str] = {
    TaskKind.EPIC: "Epic",
    TaskKind.STORY: "User story",
    TaskKind.TASK: "Task",
    TaskKind.BUG: "Bug",
    TaskKind.REWORK: "Bug",
}

DEFAULT_PRIORITY_MAP: dict[str, str] = {
    Priority.LOW: "Low",
    Priority.NORMAL: "Normal",
    Priority.HIGH: "High",
    Priority.CRITICAL: "Immediate",
}


@dataclass(frozen=True)
class Vocabulary:
    status: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_STATUS_MAP))
    inbound_extra: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_INBOUND_EXTRA))
    types: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TYPE_MAP))
    priority: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PRIORITY_MAP))

    def status_out(self, status: TaskStatus) -> str:
        return self.status[status]

    def status_in(self, name: str) -> TaskStatus | None:
        """Map an OpenProject status name to a platform status (case-insensitive); None if unknown."""
        key = name.strip().lower()
        for platform, op_name in self.status.items():
            if op_name.lower() == key:
                return TaskStatus(platform)
        for op_name, platform in self.inbound_extra.items():
            if op_name.lower() == key:
                return TaskStatus(platform)
        return None

    def type_out(self, kind: TaskKind) -> str:
        return self.types[kind]

    def priority_out(self, priority: Priority) -> str:
        return self.priority[priority]

    def priority_in(self, name: str) -> Priority | None:
        key = name.strip().lower()
        for platform, op_name in self.priority.items():
            if op_name.lower() == key:
                return Priority(platform)
        return None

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


def task_marker(task_id: object) -> str:
    """Stable marker embedded in work-package descriptions; used to find a WP after a lost create response."""
    return f"aiep-ref:{task_id}"


def project_identifier(slug: str) -> str:
    """OpenProject identifiers must start with a letter; the prefix also namespaces platform projects."""
    return f"aiep-{slug}"[:100]
