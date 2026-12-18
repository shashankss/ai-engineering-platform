"""ProjectTracker port: what the platform needs from a project-management system.

The sync service depends only on this Protocol. `OpenProjectClient` is the production adapter;
unit tests use an in-memory fake (tests/fakes/tracker.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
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


class TrackerConflict(TrackerError):
    """Optimistic-lock conflict (stale lockVersion)."""


class TrackerValidation(TrackerError):
    """The tracker rejected the request (e.g. a status transition its workflow forbids)."""


@dataclass(frozen=True)
class RemoteProject:
    id: int
    identifier: str
    name: str


@dataclass(frozen=True)
class RemoteWorkPackage:
    id: int
    project_id: int
    lock_version: int
    subject: str
    type_name: str
    status_name: str
    priority_name: str
    parent_id: int | None
    updated_at: datetime
    description: str = ""


@dataclass(frozen=True)
class WorkPackageDraft:
    subject: str
    type_name: str
    description: str = ""
    priority_name: str | None = None
    parent_id: int | None = None


@dataclass(frozen=True)
class WorkPackagePatch:
    subject: str | None = None
    description: str | None = None
    status_name: str | None = None
    priority_name: str | None = None
    parent_id: int | None = None
    clear_parent: bool = False
    extra: dict[str, object] = field(default_factory=dict)


class ProjectTracker(Protocol):
    async def find_project(self, identifier: str) -> RemoteProject | None: ...

    async def create_project(self, *, identifier: str, name: str, description: str) -> RemoteProject: ...

    async def find_work_package_by_marker(self, project_id: int, marker: str) -> RemoteWorkPackage | None: ...

    async def create_work_package(self, project_id: int, draft: WorkPackageDraft) -> RemoteWorkPackage: ...

    async def get_work_package(self, wp_id: int) -> RemoteWorkPackage: ...

    async def update_work_package(
        self, wp_id: int, lock_version: int, patch: WorkPackagePatch
    ) -> RemoteWorkPackage: ...

    async def create_relation(self, from_id: int, to_id: int, relation_type: str) -> int: ...

    async def list_work_packages(
        self, project_id: int, updated_since: datetime | None = None
    ) -> list[RemoteWorkPackage]: ...

    async def aclose(self) -> None: ...
