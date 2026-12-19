"""IssueTracker port: what the platform needs from its issue tracker (Jira Cloud).

The sync service depends only on this Protocol. `JiraClient` is the production adapter; unit tests use an
in-memory fake (tests/fakes/tracker.py).

The platform uses one Jira project (JIRA_PROJECT_KEY). A platform project is a Jira *label* on every issue
created for it, so the platform's whole Epic -> Story -> Task hierarchy fits Jira's Epic -> Story/Task/Bug ->
Sub-task levels.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class TrackerError(Exception):
    """Base class for tracker failures."""

    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class TrackerNotFound(TrackerError):
    pass


class TrackerValidation(TrackerError):
    """The tracker rejected the request (bad field, unknown type, a transition its workflow forbids...)."""


@dataclass(frozen=True)
class RemoteIssue:
    id: int
    key: str
    summary: str
    type_name: str
    status_name: str
    priority_name: str
    parent_id: int | None
    updated_at: datetime
    labels: tuple[str, ...] = ()
    description: str = ""
    subtask: bool = False


@dataclass(frozen=True)
class IssueDraft:
    summary: str
    type_name: str
    labels: tuple[str, ...]
    description: str = ""
    priority_name: str | None = None
    parent_id: int | None = None


@dataclass(frozen=True)
class IssuePatch:
    """Fields to change; None means "leave as is". Status is not a field in Jira: see `transition_issue`."""

    summary: str | None = None
    description: str | None = None
    priority_name: str | None = None
    parent_id: int | None = None
    labels: tuple[str, ...] | None = None


class IssueTracker(Protocol):
    async def check(self) -> dict[str, object]:
        """Verify credentials and the configured project; returns a short description (no secrets)."""
        ...

    async def find_issue_by_marker(self, label: str, marker: str) -> RemoteIssue | None: ...

    async def create_issue(self, draft: IssueDraft) -> RemoteIssue: ...

    async def get_issue(self, issue_id: int) -> RemoteIssue: ...

    async def update_issue(self, issue_id: int, patch: IssuePatch) -> RemoteIssue: ...

    async def transition_issue(self, issue_id: int, status_names: list[str]) -> RemoteIssue:
        """Move the issue to the first status in `status_names` its workflow allows from where it is.

        Returns the issue unchanged when it is already in one of them; raises TrackerValidation if none is
        reachable."""
        ...

    async def create_link(self, blocker_id: int, blocked_id: int) -> int:
        """`blocker_id` blocks `blocked_id`. Returns the link id; idempotent (returns an existing link)."""
        ...

    async def list_issues(self, label: str, updated_since: datetime | None = None) -> list[RemoteIssue]: ...

    async def aclose(self) -> None: ...
