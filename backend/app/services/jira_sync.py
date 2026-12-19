"""Two-way synchronisation between platform tasks and Jira issues.

Layout in Jira: one project (JIRA_PROJECT_KEY). Every issue of a platform project carries its label
(`aiep-<slug>`). Platform epics are Jira Epics; a task under an epic (or with no parent) is a standard issue
(Story/Task/Bug); anything deeper is a Sub-task of its nearest standard ancestor (see mapping.level_of).

Outbound (push): rows marked `jira_sync_dirty` are pushed; creates are protected against duplicates by an
`external_sync_log` row written *before* the remote call plus a description marker searched on retry. Status
changes go through Jira workflow transitions; a status the workflow cannot reach is left as is (logged), not
treated as a sync failure.

Inbound (webhooks + periodic reconcile): Jira wins for tasks without pending local changes. Applying a remote
state that equals the local one is a no-op, so our own pushes echoing back never loop.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.domain.enums import ActorType, ExternalSystem, Priority, TaskKind, TaskStatus
from app.domain.principal import SYSTEM, Principal
from app.events.outbox import record_event
from app.integrations.jira.client import SUBTASK_TYPE
from app.integrations.jira.mapping import (
    LEVEL_EPIC,
    LEVEL_STANDARD,
    LEVEL_SUBTASK,
    Vocabulary,
    level_of,
    project_label,
    task_marker,
)
from app.integrations.jira.port import (
    IssueDraft,
    IssuePatch,
    IssueTracker,
    RemoteIssue,
    TrackerError,
    TrackerValidation,
)
from app.persistence.models import ExternalSyncLog, Project, Task, TaskDependency
from app.services.health import recompute_health
from app.services.tasks import ALLOWED_PARENT

log = structlog.get_logger(__name__)
JIRA_ACTOR = Principal(ActorType.WEBHOOK, "jira")
RECONCILE_OVERLAP = timedelta(minutes=2)
CREATE_IN_FLIGHT_GRACE = timedelta(minutes=2)
MAX_DEPTH = 10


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


class JiraSync:
    def __init__(self, tracker: IssueTracker, vocab: Vocabulary | None = None) -> None:
        self.tracker = tracker
        self.vocab = vocab or Vocabulary()

    # ================================================================== hierarchy

    async def _level(self, s: AsyncSession, task: Task, _depth: int = 0) -> int:
        if task.parent_id is None or _depth > MAX_DEPTH:
            return level_of(task.kind, None)
        parent = await s.get(Task, task.parent_id)
        if parent is None:
            return level_of(task.kind, None)
        return level_of(task.kind, await self._level(s, parent, _depth + 1))

    async def _jira_parent(self, s: AsyncSession, task: Task, level: int) -> Task | None:
        """The platform task whose Jira issue should be this task's Jira parent."""
        if level == LEVEL_EPIC or task.parent_id is None:
            return None
        parent = await s.get(Task, task.parent_id)
        if level == LEVEL_STANDARD:
            return parent  # an epic (level_of only gives STANDARD under an epic or no parent)
        # Sub-task: the nearest ancestor that is a standard issue (Jira sub-tasks cannot nest).
        node, depth = parent, 0
        while node is not None and depth <= MAX_DEPTH:
            if await self._level(s, node) == LEVEL_STANDARD:
                return node
            node = await s.get(Task, node.parent_id) if node.parent_id else None
            depth += 1
        return None

    # ================================================================== outbound

    async def push_all(self, sessionmaker: async_sessionmaker[AsyncSession], limit: int = 200) -> SyncReport:
        """Push every dirty project, task and pending link. Each item commits on its own."""
        report = SyncReport()
        async with sessionmaker() as s:
            project_ids = list(
                (
                    await s.scalars(select(Project.id).where(Project.jira_sync_dirty.is_(True)).limit(limit))
                ).all()
            )
            task_ids = list(
                (
                    await s.scalars(
                        select(Task.id)
                        .where(Task.jira_sync_dirty.is_(True))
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
            a, b = aliased(Task), aliased(Task)
            deps = list(
                (
                    await s.execute(
                        select(TaskDependency.task_id, TaskDependency.depends_on_task_id)
                        .join(a, a.id == TaskDependency.task_id)
                        .join(b, b.id == TaskDependency.depends_on_task_id)
                        .where(
                            TaskDependency.jira_link_id.is_(None),
                            TaskDependency.jira_sync_error.is_(None),
                            a.jira_issue_id.is_not(None),
                            b.jira_issue_id.is_not(None),
                        )
                        .limit(limit)
                    )
                ).all()
            )
        for task_id, dep_id in deps:
            async with sessionmaker() as s:
                if await self._guard(
                    s, report, f"link {task_id}->{dep_id}", self.push_dependency(s, task_id, dep_id)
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
            log.warning("jira_push_failed", item=label, error=_short(exc))
            return False

    async def push_project(self, s: AsyncSession, project_id: uuid.UUID) -> bool:
        """A platform project is a label in Jira: nothing to create remotely, only the label to fix."""
        project = await s.get(Project, project_id)
        if project is None:
            return False
        if project.jira_label is None:
            project.jira_label = project_label(project.slug)
        project.jira_sync_dirty = False
        project.jira_synced_at = _now()
        project.jira_sync_error = None
        record_event(
            s,
            event_type="jira.sync_succeeded",
            actor=SYSTEM,
            entity_type="project",
            entity_id=project.id,
            project_id=project.id,
            data={"jira_label": project.jira_label},
        )
        await recompute_health(s, project.id)
        return True

    async def push_task(self, s: AsyncSession, task_id: uuid.UUID, _depth: int = 0) -> bool:
        task = await s.get(Task, task_id)
        if task is None or _depth > MAX_DEPTH:
            return False
        project = await s.get(Project, task.project_id)
        assert project is not None
        if project.jira_label is None:
            await self.push_project(s, project.id)
        assert project.jira_label is not None
        level = await self._level(s, task)
        jira_parent = await self._jira_parent(s, task, level)
        if jira_parent is not None and jira_parent.jira_issue_id is None:
            await self.push_task(s, jira_parent.id, _depth + 1)
        parent_issue = jira_parent.jira_issue_id if jira_parent is not None else None
        try:
            if level == LEVEL_SUBTASK and parent_issue is None:
                raise TrackerError("parent issue not in Jira yet; retrying later", retryable=True)
            if task.jira_issue_id is None:
                remote = await self._create_issue(s, project.jira_label, task, level, parent_issue)
            else:
                remote = await self.tracker.update_issue(
                    task.jira_issue_id,
                    IssuePatch(
                        summary=task.title,
                        description=_description(task.description, task_marker(task.id)),
                        priority_name=self.vocab.priority_out(task.priority),
                        # Only a standard issue's parent (its epic) can be changed by an edit in Jira.
                        parent_id=parent_issue if level == LEVEL_STANDARD else None,
                    ),
                )
            remote = await self._transition(task, remote)
            task.jira_issue_id = remote.id
            task.jira_issue_key = remote.key
            task.jira_sync_dirty = False
            task.jira_sync_error = None
            task.synced_at = _now()
            record_event(
                s,
                event_type="jira.sync_succeeded",
                actor=SYSTEM,
                entity_type="task",
                entity_id=task.id,
                project_id=task.project_id,
                data={"jira_issue_id": remote.id, "jira_key": remote.key},
            )
            await recompute_health(s, task.project_id)
            return True
        except TrackerError as exc:
            task.jira_sync_error = _short(exc)
            task.jira_sync_dirty = exc.retryable  # permanent errors wait for a manual "sync now"
            record_event(
                s,
                event_type="jira.sync_failed",
                actor=SYSTEM,
                entity_type="task",
                entity_id=task.id,
                project_id=task.project_id,
                data={"error": task.jira_sync_error, "retryable": exc.retryable},
            )
            await recompute_health(s, task.project_id)
            return False

    async def _transition(self, task: Task, remote: RemoteIssue) -> RemoteIssue:
        if self.vocab.status_matches(task.status, remote.status_name):
            return remote
        candidates = self.vocab.status_candidates(task.status)
        try:
            return await self.tracker.transition_issue(remote.id, candidates)
        except TrackerValidation as exc:
            # The project's workflow has no way to this status from where the issue is (e.g. no "Blocked"
            # status). Not a sync failure: the issue keeps its status and the platform keeps the real one.
            log.warning("jira_status_unreachable", key=remote.key, wanted=candidates, error=str(exc)[:200])
            return remote

    async def _create_issue(
        self, s: AsyncSession, label: str, task: Task, level: int, parent_issue: int | None
    ) -> RemoteIssue:
        key = f"jira:issue:create:{task.id}"
        marker = task_marker(task.id)
        prior = await s.scalar(select(ExternalSyncLog).where(ExternalSyncLog.idempotency_key == key))
        if prior is not None:
            started = prior.created_at if prior.created_at.tzinfo else prior.created_at.replace(tzinfo=UTC)
            if prior.status == "started" and _now() - started < CREATE_IN_FLIGHT_GRACE:
                # Another attempt may still be waiting for Jira's answer: creating now could duplicate.
                raise TrackerError("create already in flight; retrying later", retryable=True)
            # An earlier attempt may have created it but lost the response: look before creating again.
            found = await self.tracker.find_issue_by_marker(label, marker)
            if found is not None:
                prior.external_id, prior.status = str(found.id), "adopted"
                task.jira_issue_id, task.jira_issue_key = found.id, found.key
                await s.commit()
                return found
            prior.created_at, prior.status = _now(), "started"  # re-claim before the side effect
            await s.commit()
        else:
            prior = ExternalSyncLog(
                system=ExternalSystem.JIRA, idempotency_key=key, operation="create_issue", status="started"
            )
            s.add(prior)
            await s.commit()  # persist intent BEFORE the side effect
        try:
            remote = await self.tracker.create_issue(
                IssueDraft(
                    summary=task.title,
                    type_name=SUBTASK_TYPE if level == LEVEL_SUBTASK else self.vocab.type_out(task.kind),
                    labels=(label,),
                    description=_description(task.description, marker),
                    priority_name=self.vocab.priority_out(task.priority),
                    parent_id=parent_issue,
                )
            )
        except TrackerError as exc:
            if exc.status is not None:
                # Jira answered with an error, so nothing was created: the next attempt need not wait out the
                # in-flight grace. (Timeouts and dropped connections stay "started".)
                prior.status = "failed"
                await s.commit()
            raise
        # Persist the link immediately in its own commit: nothing that fails later in this push (transition,
        # health recompute, ...) may roll it back, or the next attempt would create a duplicate.
        prior.external_id, prior.status = str(remote.id), "completed"
        task.jira_issue_id, task.jira_issue_key = remote.id, remote.key
        await s.commit()
        return remote

    async def push_dependency(self, s: AsyncSession, task_id: uuid.UUID, dep_id: uuid.UUID) -> bool:
        dep = await s.get(TaskDependency, (task_id, dep_id))
        if dep is None or dep.jira_link_id is not None:
            return False
        a, b = await s.get(Task, task_id), await s.get(Task, dep_id)
        if a is None or b is None or a.jira_issue_id is None or b.jira_issue_id is None:
            return False  # tasks not pushed yet; retried on a later run
        try:
            # Both BLOCKS and FOLLOWS mean "a waits for b": b blocks a. Jira has no "follows" link type.
            dep.jira_link_id = await self.tracker.create_link(b.jira_issue_id, a.jira_issue_id)
            return True
        except TrackerError as exc:
            if exc.retryable:
                raise
            dep.jira_sync_error = _short(exc)
            record_event(
                s,
                event_type="jira.sync_failed",
                actor=SYSTEM,
                entity_type="task",
                entity_id=a.id,
                project_id=a.project_id,
                data={"link_error": dep.jira_sync_error},
            )
            return False

    # ================================================================== inbound

    async def apply_remote(self, s: AsyncSession, issue: RemoteIssue) -> str:
        """Apply a Jira issue state. Returns: updated | unchanged | imported | skipped_* ."""
        task = await s.scalar(select(Task).where(Task.jira_issue_id == issue.id))
        if task is None:
            own = _marker_task_id(issue.description)
            if own is not None:
                # Our own issue. Its webhook can arrive before the push that created it committed the link;
                # never import it as a new task. The push (or the reconciler) completes the link.
                mine = await s.get(Task, own)
                if mine is None or mine.jira_issue_id is None:
                    return "skipped_own_pending"
                return (
                    "skipped_marker_mismatch"  # linked to a different issue (e.g. a manual clone); leave it
                )
            return await self._import(s, issue)
        if task.jira_sync_dirty:
            return "skipped_local_pending"  # our push will overwrite; then the echo is a no-op
        changes: dict[str, dict[str, str | None]] = {}
        if not self.vocab.status_matches(task.status, issue.status_name):
            status = self.vocab.status_in(issue.status_name)
            if status is not None and status != task.status:
                changes["status"] = {"from": task.status.value, "to": status.value}
                task.status = status
        if issue.summary and issue.summary != task.title:
            changes["title"] = {"from": task.title, "to": issue.summary}
            task.title = issue.summary
        if (
            issue.priority_name
            and issue.priority_name.lower() != self.vocab.priority_out(task.priority).lower()
        ):
            prio = self.vocab.priority_in(issue.priority_name)
            if prio is not None and prio != task.priority:
                changes["priority"] = {"from": task.priority.value, "to": prio.value}
                task.priority = prio
        if issue.parent_id is not None:
            expected = await self._jira_parent(s, task, await self._level(s, task))
            if expected is None or expected.jira_issue_id != issue.parent_id:
                parent = await s.scalar(select(Task).where(Task.jira_issue_id == issue.parent_id))
                if (
                    parent is not None
                    and parent.id != task.parent_id
                    and parent.kind in ALLOWED_PARENT[task.kind]
                ):
                    changes["parent_id"] = {"from": _str(task.parent_id), "to": str(parent.id)}
                    task.parent_id = parent.id
        task.jira_issue_key = issue.key or task.jira_issue_key
        task.synced_at = _now()
        if not changes:
            return "unchanged"
        task.version += 1  # content changed by a person in Jira
        record_event(
            s,
            event_type="task.updated",
            actor=JIRA_ACTOR,
            entity_type="task",
            entity_id=task.id,
            project_id=task.project_id,
            data={"changes": changes, "source": "jira"},
        )
        if "status" in changes:
            record_event(
                s,
                event_type="task.status_changed",
                actor=JIRA_ACTOR,
                entity_type="task",
                entity_id=task.id,
                project_id=task.project_id,
                data=changes["status"],
            )
        await s.flush()
        await recompute_health(s, task.project_id)
        return "updated"

    async def _import(self, s: AsyncSession, issue: RemoteIssue) -> str:
        """An issue a person created in Jira with a platform project's label becomes a platform task."""
        project = None
        if issue.labels:
            project = await s.scalar(select(Project).where(Project.jira_label.in_(list(issue.labels))))
        if project is None:
            return "skipped_unknown_project"
        kind = TaskKind.TASK if issue.subtask else self.vocab.kind_in(issue.type_name)
        parent = None
        if issue.parent_id is not None:
            parent = await s.scalar(select(Task).where(Task.jira_issue_id == issue.parent_id))
            if parent is not None and parent.kind not in ALLOWED_PARENT[kind]:
                parent = None
        task = Task(
            project_id=project.id,
            parent_id=parent.id if parent else None,
            kind=kind,
            title=issue.summary or f"Jira {issue.key}",
            description=issue.description or None,
            status=self.vocab.status_in(issue.status_name) or TaskStatus.NEW,
            priority=self.vocab.priority_in(issue.priority_name) or Priority.NORMAL,
            jira_issue_id=issue.id,
            jira_issue_key=issue.key,
            jira_sync_dirty=False,
            synced_at=_now(),
        )
        s.add(task)
        await s.flush()
        record_event(
            s,
            event_type="task.created",
            actor=JIRA_ACTOR,
            entity_type="task",
            entity_id=task.id,
            project_id=project.id,
            data={"source": "jira", "jira_issue_id": issue.id, "jira_key": issue.key},
        )
        await recompute_health(s, project.id)
        return "imported"

    async def reconcile(self, sessionmaker: async_sessionmaker[AsyncSession]) -> SyncReport:
        """Pull issues changed since the last reconcile, per linked project (covers missed webhooks)."""
        report = SyncReport()
        async with sessionmaker() as s:
            projects = list(
                (
                    await s.execute(
                        select(Project.id, Project.jira_label, Project.jira_reconciled_at).where(
                            Project.jira_label.is_not(None)
                        )
                    )
                ).all()
            )
        for pid, label, since in projects:
            if label is None:
                continue
            started = _now()
            if since is not None and since.tzinfo is None:  # SQLite drops tzinfo; values are stored in UTC
                since = since.replace(tzinfo=UTC)
            try:
                issues = await self.tracker.list_issues(label, since - RECONCILE_OVERLAP if since else None)
            except TrackerError as exc:
                report.failures.append(f"project {pid}: {_short(exc)}")
                continue

            # Parents first so children can be linked on import: epics, then standard issues, then sub-tasks.
            def rank(i: RemoteIssue) -> tuple[int, int]:
                return (2 if i.subtask else 0 if i.type_name.lower() == "epic" else 1, i.id)

            for issue in sorted(issues, key=rank):
                async with sessionmaker() as s:
                    try:
                        result = await self.apply_remote(s, issue)
                        await s.commit()
                        if result in ("updated", "imported"):
                            report.tasks += 1
                    except Exception as exc:
                        await s.rollback()
                        report.failures.append(f"issue {issue.key or issue.id}: {_short(exc)}")
            async with sessionmaker() as s:
                project = await s.get(Project, pid)
                if project is not None:
                    project.jira_reconciled_at = started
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
    footer = f"---\nManaged by AI Engineering Platform. Ref: {marker}"
    return f"{body}\n\n{footer}" if body else footer


def _str(v: object) -> str | None:
    return None if v is None else str(v)
