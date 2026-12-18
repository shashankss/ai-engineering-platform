"""In-memory ProjectTracker for unit tests (mirrors OpenProject behaviour that the sync relies on)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from app.integrations.openproject.port import (
    RemoteProject,
    RemoteWorkPackage,
    TrackerConflict,
    TrackerError,
    TrackerNotFound,
    TrackerValidation,
    WorkPackageDraft,
    WorkPackagePatch,
)


class FakeTracker:
    def __init__(self) -> None:
        self.projects: dict[str, RemoteProject] = {}
        self.wps: dict[int, RemoteWorkPackage] = {}
        self.relations: list[tuple[int, int, str]] = []
        self.calls: list[str] = []
        self._next = 100
        self.fail_next: list[Exception] = []  # raised (FIFO) by the next mutating calls
        self.lose_create_response = False  # simulate a create that succeeds remotely but errors locally
        self.forbidden_statuses: set[str] = set()
        self.fail_status_patch: list[Exception] = []  # raised by the next status-changing PATCHes

    def _id(self) -> int:
        self._next += 1
        return self._next

    def _maybe_fail(self) -> None:
        if self.fail_next:
            raise self.fail_next.pop(0)

    async def find_project(self, identifier: str) -> RemoteProject | None:
        self.calls.append(f"find_project:{identifier}")
        return self.projects.get(identifier)

    async def create_project(self, *, identifier: str, name: str, description: str) -> RemoteProject:
        self.calls.append(f"create_project:{identifier}")
        self._maybe_fail()
        p = RemoteProject(id=self._id(), identifier=identifier, name=name)
        self.projects[identifier] = p
        return p

    async def find_work_package_by_marker(self, project_id: int, marker: str) -> RemoteWorkPackage | None:
        self.calls.append("find_wp")
        return next(
            (w for w in self.wps.values() if w.project_id == project_id and marker in w.description), None
        )

    async def create_work_package(self, project_id: int, draft: WorkPackageDraft) -> RemoteWorkPackage:
        self.calls.append(f"create_wp:{draft.subject}")
        self._maybe_fail()
        wp = RemoteWorkPackage(
            id=self._id(),
            project_id=project_id,
            lock_version=0,
            subject=draft.subject,
            type_name=draft.type_name,
            status_name="New",
            priority_name=draft.priority_name or "Normal",
            parent_id=draft.parent_id,
            updated_at=datetime.now(UTC),
            description=draft.description,
        )
        self.wps[wp.id] = wp
        if self.lose_create_response:
            self.lose_create_response = False
            raise TrackerError("connection reset", retryable=True)
        return wp

    async def get_work_package(self, wp_id: int) -> RemoteWorkPackage:
        if wp_id not in self.wps:
            raise TrackerNotFound("nope", status=404)
        return self.wps[wp_id]

    async def update_work_package(
        self, wp_id: int, lock_version: int, patch: WorkPackagePatch
    ) -> RemoteWorkPackage:
        self.calls.append(f"update_wp:{wp_id}")
        self._maybe_fail()
        wp = await self.get_work_package(wp_id)
        if lock_version != wp.lock_version:
            raise TrackerConflict("stale", status=409)
        if patch.status_name and self.fail_status_patch:
            raise self.fail_status_patch.pop(0)
        if patch.status_name and patch.status_name in self.forbidden_statuses:
            raise TrackerValidation(f"Status {patch.status_name} is not allowed", status=422)
        new = replace(
            wp,
            lock_version=wp.lock_version + 1,
            subject=patch.subject if patch.subject is not None else wp.subject,
            description=patch.description if patch.description is not None else wp.description,
            status_name=patch.status_name or wp.status_name,
            priority_name=patch.priority_name or wp.priority_name,
            parent_id=None if patch.clear_parent else (patch.parent_id or wp.parent_id),
            updated_at=datetime.now(UTC),
        )
        self.wps[wp_id] = new
        return new

    async def create_relation(self, from_id: int, to_id: int, relation_type: str) -> int:
        self.calls.append(f"relation:{from_id}-{relation_type}->{to_id}")
        self._maybe_fail()
        self.relations.append((from_id, to_id, relation_type))
        return len(self.relations)

    async def list_work_packages(
        self, project_id: int, updated_since: datetime | None = None
    ) -> list[RemoteWorkPackage]:
        return [
            w
            for w in self.wps.values()
            if w.project_id == project_id and (updated_since is None or w.updated_at >= updated_since)
        ]

    def human_edit(self, wp_id: int, **changes: object) -> RemoteWorkPackage:
        """Simulate a person editing the work package in the OpenProject UI."""
        wp = self.wps[wp_id]
        new = replace(wp, lock_version=wp.lock_version + 1, updated_at=datetime.now(UTC), **changes)  # type: ignore[arg-type]
        self.wps[wp_id] = new
        return new

    async def aclose(self) -> None:
        return None
