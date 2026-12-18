"""Two-way synchronisation between platform tasks and OpenProject work packages.

Outbound (push): rows marked `openproject_sync_dirty` are pushed; creates are protected against duplicates by
an `external_sync_log` row written *before* the remote call plus a description marker searched on retry.
Push conflicts (stale lockVersion) are retried with the fresh lockVersion.

Inbound (webhooks + periodic reconcile): OpenProject wins for tasks without pending local changes.
Applying a remote state that equals the local one is a no-op, so our own pushes echoing back never loop.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.enums import ActorType, DependencyRelation, ExternalSystem, Priority, TaskKind, TaskStatus
from app.domain.principal import SYSTEM, Principal
from app.events.outbox import record_event
from app.integrations.openproject.mapping import Vocabulary, project_identifier, task_marker
from app.integrations.openproject.port import (
    ProjectTracker,
    RemoteWorkPackage,
    TrackerConflict,
    TrackerError,
    WorkPackageDraft,
    WorkPackagePatch,
)
from app.persistence.models import ExternalSyncLog, Project, Task, TaskDependency
from app.services.health import recompute_health

log = structlog.get_logger(__name__)
OPENPROJECT_ACTOR = Principal(ActorType.WEBHOOK, "openproject")
RECONCILE_OVERLAP = timedelta(minutes=2)
CREATE_IN_FLIGHT_GRACE = timedelta(minutes=2)


@dataclass
class SyncReport:
    projects: int = 0
    tasks: int = 0
    relations: int = 0
    failures: list[str] = field(default_factory=list)


def _now() -> datetime:
    return datetime.now(UTC)


def _short(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:500]


class OpenProjectSync:
    def __init__(self, tracker: ProjectTracker, vocab: Vocabulary | None = None) -> None:
        self.tracker = tracker
        self.vocab = vocab or Vocabulary()

    # ================================================================== outbound

    async def push_all(self, sessionmaker: async_sessionmaker[AsyncSession], limit: int = 200) -> SyncReport:
        """Push every dirty project, task and pending relation. Each item commits on its own."""
        report = SyncReport()
        async with sessionmaker() as s:
            project_ids = list(
                (
                    await s.scalars(
                        select(Project.id).where(Project.openproject_sync_dirty.is_(True)).limit(limit)
                    )
                ).all()
            )
            task_ids = list(
                (
                    await s.scalars(
                        select(Task.id)
                        .where(Task.openproject_sync_dirty.is_(True))
                        .order_by(Task.created_at)
                        .limit(limit)
                    )
                ).all()
            )
        for pid in project_ids:
            async with sessionmaker() as s:
                if await self._guard(s, report, f"project {pid}", self.push_project(s, pid)):
                    report.projects += 1
        for tid in task_ids:
            async with sessionmaker() as s:
                if await self._guard(s, report, f"task {tid}", self.push_task(s, tid)):
                    report.tasks += 1
        async with sessionmaker() as s:
            deps = list(
                (
                    await s.execute(
                        select(TaskDependency.task_id, TaskDependency.depends_on_task_id)
                        .where(
                            TaskDependency.openproject_relation_id.is_(None),
                            TaskDependency.openproject_sync_error.is_(None),
                        )
                        .limit(limit)
                    )
                ).all()
            )
        for task_id, dep_id in deps:
            async with sessionmaker() as s:
                if await self._guard(
                    s, report, f"relation {task_id}->{dep_id}", self.push_dependency(s, task_id, dep_id)
                ):
                    report.relations += 1
        return report

    async def _guard(self, s: AsyncSession, report: SyncReport, label: str, coro: object) -> bool:
        try:
            done = await coro  # type: ignore[misc]
            await s.commit()
            return bool(done)
        except Exception as exc:
            await s.rollback()
            report.failures.append(f"{label}: {_short(exc)}")
            log.warning("openproject_push_failed", item=label, error=_short(exc))
            return False

    async def push_project(self, s: AsyncSession, project_id: uuid.UUID) -> bool:
        project = await s.get(Project, project_id)
        if project is None:
            return False
        try:
            if project.openproject_id is None:
                ident = project_identifier(project.slug)
                remote = await self.tracker.find_project(ident)
                if remote is None:
                    remote = await self.tracker.create_project(
                        identifier=ident,
                        name=project.name,
                        description=(project.description or "") + "\n\nManaged by AI Engineering Platform.",
                    )
                project.openproject_id = remote.id
            project.openproject_sync_dirty = False
            project.openproject_synced_at = _now()
            project.openproject_sync_error = None
            record_event(
                s,
                event_type="openproject.sync_succeeded",
                actor=SYSTEM,
                entity_type="project",
                entity_id=project.id,
                project_id=project.id,
                data={"openproject_id": project.openproject_id},
            )
            return True
        except TrackerError as exc:
            await self._fail_project(s, project, exc)
            return False

    async def _fail_project(self, s: AsyncSession, project: Project, exc: TrackerError) -> None:
        project.openproject_sync_error = _short(exc)
        project.openproject_sync_dirty = exc.retryable  # permanent errors wait for a manual "sync now"
        record_event(
            s,
            event_type="openproject.sync_failed",
            actor=SYSTEM,
            entity_type="project",
            entity_id=project.id,
            project_id=project.id,
            data={"error": project.openproject_sync_error, "retryable": exc.retryable},
        )
        await recompute_health(s, project.id)

    async def push_task(self, s: AsyncSession, task_id: uuid.UUID, _depth: int = 0) -> bool:
        task = await s.get(Task, task_id)
        if task is None or _depth > 10:
            return False
        project = await s.get(Project, task.project_id)
        assert project is not None
        if project.openproject_id is None:
            await self.push_project(s, project.id)
            if project.openproject_id is None:
                return False  # project failed; it reports its own error
        parent_wp: int | None = None
        if task.parent_id:
            parent = await s.get(Task, task.parent_id)
            if parent is not None and parent.openproject_id is None:
                await self.push_task(s, parent.id, _depth + 1)
            parent_wp = parent.openproject_id if parent else None
        try:
            if task.openproject_id is None:
                remote = await self._create_wp(s, project.openproject_id, task, parent_wp)
            else:
                remote = await self._update_wp(task, parent_wp)
            # After a create, status needs its own PATCH: OpenProject applies its workflow on transitions.
            want = self.vocab.status_out(task.status)
            if remote.status_name.lower() != want.lower():
                remote = await self._patch(
                    task.openproject_id or remote.id, remote.lock_version, WorkPackagePatch(status_name=want)
                )
            task.openproject_id = remote.id
            task.openproject_lock_version = remote.lock_version
            task.openproject_sync_dirty = False
            task.openproject_sync_error = None
            task.synced_at = _now()
            record_event(
                s,
                event_type="openproject.sync_succeeded",
                actor=SYSTEM,
                entity_type="task",
                entity_id=task.id,
                project_id=task.project_id,
                data={"openproject_id": remote.id},
            )
            await recompute_health(s, task.project_id)
            return True
        except TrackerError as exc:
            task.openproject_sync_error = _short(exc)
            task.openproject_sync_dirty = exc.retryable
            record_event(
                s,
                event_type="openproject.sync_failed",
                actor=SYSTEM,
                entity_type="task",
                entity_id=task.id,
                project_id=task.project_id,
                data={"error": task.openproject_sync_error, "retryable": exc.retryable},
            )
            await recompute_health(s, task.project_id)
            return False

    async def _create_wp(
        self, s: AsyncSession, op_project: int, task: Task, parent_wp: int | None
    ) -> RemoteWorkPackage:
        key = f"openproject:wp:create:{task.id}"
        marker = task_marker(task.id)
        prior = await s.scalar(select(ExternalSyncLog).where(ExternalSyncLog.idempotency_key == key))
        if prior is not None:
            started = prior.created_at if prior.created_at.tzinfo else prior.created_at.replace(tzinfo=UTC)
            if prior.status == "started" and _now() - started < CREATE_IN_FLIGHT_GRACE:
                # Another attempt may still be waiting for OpenProject's answer: creating now could duplicate.
                raise TrackerError("create already in flight; retrying later", retryable=True)
            # An earlier attempt may have created it but lost the response: look before creating again.
            found = await self.tracker.find_work_package_by_marker(op_project, marker)
            if found is not None:
                prior.external_id, prior.status = str(found.id), "adopted"
                task.openproject_id = found.id
                task.openproject_lock_version = found.lock_version
                await s.commit()
                return found
            prior.created_at, prior.status = _now(), "started"  # re-claim before the side effect
            await s.commit()
        else:
            prior = ExternalSyncLog(
                system=ExternalSystem.OPENPROJECT,
                idempotency_key=key,
                operation="create_work_package",
                status="started",
            )
            s.add(prior)
            await s.commit()  # persist intent BEFORE the side effect
        try:
            remote = await self.tracker.create_work_package(
                op_project,
                WorkPackageDraft(
                    subject=task.title,
                    type_name=self.vocab.type_out(task.kind),
                    description=_description(task.description, marker),
                    priority_name=self.vocab.priority_out(task.priority),
                    parent_id=parent_wp,
                ),
            )
        except TrackerError as exc:
            if exc.status is not None:
                # OpenProject answered with an error, so nothing was created: the next attempt need not wait
                # out the in-flight grace. (Timeouts and dropped connections stay "started".)
                prior.status = "failed"
                await s.commit()
            raise
        # Persist the link immediately in its own commit: nothing that fails later in this push (status patch,
        # health recompute, ...) may roll it back, or the next attempt would create a duplicate.
        prior.external_id, prior.status = str(remote.id), "completed"
        task.openproject_id = remote.id
        task.openproject_lock_version = remote.lock_version
        await s.commit()
        return remote

    async def _update_wp(self, task: Task, parent_wp: int | None) -> RemoteWorkPackage:
        assert task.openproject_id is not None
        patch = WorkPackagePatch(
            subject=task.title,
            description=_description(task.description, task_marker(task.id)),
            status_name=self.vocab.status_out(task.status),
            priority_name=self.vocab.priority_out(task.priority),
            parent_id=parent_wp,
            clear_parent=parent_wp is None,
        )
        return await self._patch(task.openproject_id, task.openproject_lock_version or 0, patch)

    async def _patch(self, wp_id: int, lock_version: int, patch: WorkPackagePatch) -> RemoteWorkPackage:
        try:
            return await self.tracker.update_work_package(wp_id, lock_version, patch)
        except TrackerConflict:
            fresh = await self.tracker.get_work_package(wp_id)  # local pending change is the newer intent
            return await self.tracker.update_work_package(wp_id, fresh.lock_version, patch)

    async def push_dependency(self, s: AsyncSession, task_id: uuid.UUID, dep_id: uuid.UUID) -> bool:
        dep = await s.get(TaskDependency, (task_id, dep_id))
        if dep is None or dep.openproject_relation_id is not None:
            return False
        a, b = await s.get(Task, task_id), await s.get(Task, dep_id)
        if a is None or b is None or a.openproject_id is None or b.openproject_id is None:
            return False  # tasks not pushed yet; retried on a later run
        try:
            if dep.relation == DependencyRelation.FOLLOWS:
                rel = await self.tracker.create_relation(a.openproject_id, b.openproject_id, "follows")
            else:  # b blocks a
                rel = await self.tracker.create_relation(b.openproject_id, a.openproject_id, "blocks")
            dep.openproject_relation_id = rel
            return True
        except TrackerError as exc:
            if exc.retryable:
                raise
            dep.openproject_sync_error = _short(exc)
            record_event(
                s,
                event_type="openproject.sync_failed",
                actor=SYSTEM,
                entity_type="task",
                entity_id=a.id,
                project_id=a.project_id,
                data={"relation_error": dep.openproject_sync_error},
            )
            return False

    # ================================================================== inbound

    async def apply_remote(self, s: AsyncSession, wp: RemoteWorkPackage) -> str:
        """Apply an OpenProject work-package state. Returns: updated | unchanged | imported | skipped_* ."""
        task = await s.scalar(select(Task).where(Task.openproject_id == wp.id))
        if task is None:
            own = _marker_task_id(wp.description)
            if own is not None:
                # Our own work package. Its webhook can arrive before the push that created it has committed
                # the link; never import it as a new task. The push (or the reconciler) completes the link.
                mine = await s.get(Task, own)
                if mine is None or mine.openproject_id is None:
                    return "skipped_own_pending"
                return "skipped_marker_mismatch"  # linked to a different WP (e.g. a manual copy); leave it
            return await self._import(s, wp)
        if task.openproject_sync_dirty:
            return "skipped_local_pending"  # our push will overwrite; then the echo is a no-op
        changes: dict[str, dict[str, str | None]] = {}
        status = self.vocab.status_in(wp.status_name)
        if status is not None and status != task.status:
            changes["status"] = {"from": task.status.value, "to": status.value}
            task.status = status
        if wp.subject and wp.subject != task.title:
            changes["title"] = {"from": task.title, "to": wp.subject}
            task.title = wp.subject
        prio = self.vocab.priority_in(wp.priority_name)
        if prio is not None and prio != task.priority:
            changes["priority"] = {"from": task.priority.value, "to": prio.value}
            task.priority = prio
        if wp.parent_id is not None:
            parent = await s.scalar(select(Task).where(Task.openproject_id == wp.parent_id))
            if parent is not None and parent.id != task.parent_id:
                changes["parent_id"] = {"from": _str(task.parent_id), "to": str(parent.id)}
                task.parent_id = parent.id
        task.openproject_lock_version = wp.lock_version
        task.synced_at = _now()
        if not changes:
            return "unchanged"
        task.version += 1  # content changed by a person in OpenProject
        record_event(
            s,
            event_type="task.updated",
            actor=OPENPROJECT_ACTOR,
            entity_type="task",
            entity_id=task.id,
            project_id=task.project_id,
            data={"changes": changes, "source": "openproject"},
        )
        if "status" in changes:
            record_event(
                s,
                event_type="task.status_changed",
                actor=OPENPROJECT_ACTOR,
                entity_type="task",
                entity_id=task.id,
                project_id=task.project_id,
                data=changes["status"],
            )
        await s.flush()
        await recompute_health(s, task.project_id)
        return "updated"

    async def _import(self, s: AsyncSession, wp: RemoteWorkPackage) -> str:
        project = await s.scalar(select(Project).where(Project.openproject_id == wp.project_id))
        if project is None:
            return "skipped_unknown_project"
        parent = None
        if wp.parent_id is not None:
            parent = await s.scalar(select(Task).where(Task.openproject_id == wp.parent_id))
        task = Task(
            project_id=project.id,
            parent_id=parent.id if parent else None,
            kind=_kind_from_type(self.vocab, wp.type_name),
            title=wp.subject or f"OpenProject #{wp.id}",
            description=wp.description or None,
            status=self.vocab.status_in(wp.status_name) or TaskStatus.NEW,
            priority=self.vocab.priority_in(wp.priority_name) or Priority.NORMAL,
            openproject_id=wp.id,
            openproject_lock_version=wp.lock_version,
            openproject_sync_dirty=False,
            synced_at=_now(),
        )
        s.add(task)
        await s.flush()
        record_event(
            s,
            event_type="task.created",
            actor=OPENPROJECT_ACTOR,
            entity_type="task",
            entity_id=task.id,
            project_id=project.id,
            data={"source": "openproject", "openproject_id": wp.id},
        )
        await recompute_health(s, project.id)
        return "imported"

    async def reconcile(self, sessionmaker: async_sessionmaker[AsyncSession]) -> SyncReport:
        """Pull work packages changed since the last reconcile, per linked project (covers lost webhooks)."""
        report = SyncReport()
        async with sessionmaker() as s:
            projects = list(
                (
                    await s.execute(
                        select(Project.id, Project.openproject_id, Project.openproject_reconciled_at).where(
                            Project.openproject_id.is_not(None)
                        )
                    )
                ).all()
            )
        for pid, op_id, since in projects:
            if op_id is None:
                continue
            started = _now()
            if since is not None and since.tzinfo is None:  # SQLite drops tzinfo; values are stored in UTC
                since = since.replace(tzinfo=UTC)
            try:
                wps = await self.tracker.list_work_packages(
                    op_id, since - RECONCILE_OVERLAP if since else None
                )
            except TrackerError as exc:
                report.failures.append(f"project {pid}: {_short(exc)}")
                continue
            # Parents first so children can be linked on import.
            for wp in sorted(wps, key=lambda w: (w.parent_id is not None, w.id)):
                async with sessionmaker() as s:
                    try:
                        result = await self.apply_remote(s, wp)
                        await s.commit()
                        if result in ("updated", "imported"):
                            report.tasks += 1
                    except Exception as exc:
                        await s.rollback()
                        report.failures.append(f"wp {wp.id}: {_short(exc)}")
            async with sessionmaker() as s:
                project = await s.get(Project, pid)
                if project is not None:
                    project.openproject_reconciled_at = started
                    await s.commit()
            report.projects += 1
        return report


_MARKER_RE = re.compile(r"aiep-ref:([0-9a-fA-F-]{36})")


def _marker_task_id(description: str) -> uuid.UUID | None:
    m = _MARKER_RE.search(description or "")
    if not m:
        return None
    try:
        return uuid.UUID(m.group(1))
    except ValueError:
        return None


def _description(text: str | None, marker: str) -> str:
    body = (text or "").rstrip()
    footer = f"---\n_Managed by AI Engineering Platform. Ref: `{marker}`_"
    return f"{body}\n\n{footer}" if body else footer


def _kind_from_type(vocab: Vocabulary, type_name: str) -> TaskKind:
    for kind in (TaskKind.EPIC, TaskKind.STORY, TaskKind.BUG, TaskKind.TASK):
        if vocab.types[kind].lower() == type_name.lower():
            return kind
    return TaskKind.TASK


def _str(v: object) -> str | None:
    return None if v is None else str(v)
