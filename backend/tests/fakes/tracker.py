"""In-memory IssueTracker for unit tests (mirrors the Jira Cloud behaviour the sync relies on).

Enforces the free-plan hierarchy (Epic -> standard issue -> Sub-task) and workflow transitions, so a mapping
mistake in the sync fails here the way it would against Jira.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from app.integrations.jira.client import SUBTASK_TYPE
from app.integrations.jira.port import (
    IssueDraft,
    IssuePatch,
    RemoteIssue,
    TrackerError,
    TrackerNotFound,
    TrackerValidation,
)

STANDARD_TYPES = {"Story", "Task", "Bug"}


class FakeTracker:
    def __init__(self) -> None:
        self.issues: dict[int, RemoteIssue] = {}
        self.links: list[tuple[int, int]] = []  # (blocker, blocked)
        self.calls: list[str] = []
        self._next = 10000
        self.fail_next: list[Exception] = []  # raised (FIFO) by the next mutating calls
        self.lose_create_response = False  # simulate a create that succeeds remotely but errors locally
        self.statuses = {"To Do", "In Progress", "In Review", "Done"}  # the project's workflow (all-to-all)
        self.fail_transition: list[Exception] = []  # raised by the next transitions

    def _id(self) -> int:
        self._next += 1
        return self._next

    def _maybe_fail(self) -> None:
        if self.fail_next:
            raise self.fail_next.pop(0)

    def _check_parent(self, type_name: str, subtask: bool, parent_id: int | None) -> None:
        parent = self.issues.get(parent_id) if parent_id is not None else None
        if parent_id is not None and parent is None:
            raise TrackerValidation(f"parent {parent_id} does not exist", status=400)
        if type_name == "Epic" and parent is not None:
            raise TrackerValidation("an Epic cannot have a parent", status=400)
        if subtask and (parent is None or parent.subtask or parent.type_name == "Epic"):
            raise TrackerValidation("a sub-task needs a standard issue as parent", status=400)
        if not subtask and type_name != "Epic" and parent is not None and parent.type_name != "Epic":
            raise TrackerValidation("a standard issue's parent must be an Epic", status=400)

    async def check(self) -> dict[str, object]:
        return {"project": "AIEP", "issue_types": sorted([*STANDARD_TYPES, "Epic", "Subtask"])}

    async def find_issue_by_marker(self, label: str, marker: str) -> RemoteIssue | None:
        self.calls.append("find_issue")
        return next((i for i in self.issues.values() if label in i.labels and marker in i.description), None)

    async def create_issue(self, draft: IssueDraft) -> RemoteIssue:
        self.calls.append(f"create:{draft.summary}")
        self._maybe_fail()
        subtask = draft.type_name == SUBTASK_TYPE
        type_name = "Subtask" if subtask else draft.type_name
        if not subtask and type_name not in STANDARD_TYPES | {"Epic"}:
            raise TrackerValidation(f"unknown issue type {type_name}", status=400)
        self._check_parent(type_name, subtask, draft.parent_id)
        new_id = self._id()
        issue = RemoteIssue(
            id=new_id,
            key=f"AIEP-{new_id - 10000}",
            summary=draft.summary,
            type_name=type_name,
            status_name="To Do",
            priority_name=draft.priority_name or "Medium",
            parent_id=draft.parent_id,
            updated_at=datetime.now(UTC),
            labels=draft.labels,
            description=draft.description,
            subtask=subtask,
        )
        self.issues[issue.id] = issue
        if self.lose_create_response:
            self.lose_create_response = False
            raise TrackerError("connection reset", retryable=True)
        return issue

    async def get_issue(self, issue_id: int) -> RemoteIssue:
        if issue_id not in self.issues:
            raise TrackerNotFound("Issue does not exist or you do not have permission to see it.", status=404)
        return self.issues[issue_id]

    async def update_issue(self, issue_id: int, patch: IssuePatch) -> RemoteIssue:
        self.calls.append(f"update:{issue_id}")
        self._maybe_fail()
        issue = await self.get_issue(issue_id)
        if patch.parent_id is not None and patch.parent_id != issue.parent_id:
            if issue.subtask:
                raise TrackerValidation("a sub-task's parent cannot be changed by an edit", status=400)
            self._check_parent(issue.type_name, issue.subtask, patch.parent_id)
        new = replace(
            issue,
            summary=patch.summary if patch.summary is not None else issue.summary,
            description=patch.description if patch.description is not None else issue.description,
            priority_name=patch.priority_name or issue.priority_name,
            parent_id=patch.parent_id if patch.parent_id is not None else issue.parent_id,
            labels=patch.labels if patch.labels is not None else issue.labels,
            updated_at=datetime.now(UTC),
        )
        self.issues[issue_id] = new
        return new

    async def transition_issue(self, issue_id: int, status_names: list[str]) -> RemoteIssue:
        self.calls.append(f"transition:{issue_id}:{status_names[0] if status_names else ''}")
        issue = await self.get_issue(issue_id)
        if issue.status_name.lower() in (n.lower() for n in status_names):
            return issue
        if self.fail_transition:
            raise self.fail_transition.pop(0)
        target = next((n for n in status_names if n in self.statuses), None)
        if target is None:
            raise TrackerValidation(f"No transition to any of {status_names}", status=400)
        new = replace(issue, status_name=target, updated_at=datetime.now(UTC))
        self.issues[issue_id] = new
        return new

    async def create_link(self, blocker_id: int, blocked_id: int) -> int:
        self.calls.append(f"link:{blocker_id}->{blocked_id}")
        self._maybe_fail()
        if (blocker_id, blocked_id) not in self.links:
            self.links.append((blocker_id, blocked_id))
        return 500 + self.links.index((blocker_id, blocked_id))

    async def list_issues(self, label: str, updated_since: datetime | None = None) -> list[RemoteIssue]:
        return [
            i
            for i in self.issues.values()
            if label in i.labels and (updated_since is None or i.updated_at >= updated_since)
        ]

    def human_edit(self, issue_id: int, **changes: object) -> RemoteIssue:
        """Simulate a person editing the issue in Jira."""
        issue = self.issues[issue_id]
        new = replace(issue, updated_at=datetime.now(UTC), **changes)  # type: ignore[arg-type]
        self.issues[issue_id] = new
        return new

    def human_create(
        self, summary: str, type_name: str, labels: tuple[str, ...], **kw: object
    ) -> RemoteIssue:
        """Simulate a person creating an issue in Jira."""
        new_id = self._id()
        issue = RemoteIssue(
            id=new_id,
            key=f"AIEP-{new_id - 10000}",
            summary=summary,
            type_name=type_name,
            status_name=str(kw.pop("status_name", "To Do")),
            priority_name=str(kw.pop("priority_name", "Medium")),
            parent_id=kw.pop("parent_id", None),  # type: ignore[arg-type]
            updated_at=datetime.now(UTC),
            labels=labels,
            description=str(kw.pop("description", "")),
            subtask=bool(kw.pop("subtask", False)),
        )
        self.issues[issue.id] = issue
        return issue

    async def aclose(self) -> None:
        return None
