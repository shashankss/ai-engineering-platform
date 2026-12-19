"""Two-way Jira sync against the in-memory tracker: hierarchy, transitions, retries, duplicates, echoes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from app.domain.enums import ActorType, DependencyRelation, Priority, ProjectHealth, TaskKind, TaskStatus
from app.domain.principal import Principal
from app.integrations.jira.mapping import task_marker
from app.integrations.jira.port import IssueDraft, TrackerError, TrackerValidation
from app.persistence.db import Database
from app.persistence.models import AuditEvent, ExternalSyncLog, Project, Task, TaskDependency, User
from app.services import tasks as task_svc
from app.services.jira_sync import JiraSync
from tests.fakes.tracker import FakeTracker

ACTOR = Principal(ActorType.USER, "00000000-0000-0000-0000-000000000001")
LABEL = "aiep-demo"


@pytest.fixture
def tracker() -> FakeTracker:
    return FakeTracker()


@pytest.fixture
def sync(tracker: FakeTracker) -> JiraSync:
    return JiraSync(tracker)


async def seed(db: Database) -> uuid.UUID:
    async with db.sessionmaker() as s:
        u = User(id=uuid.UUID(ACTOR.actor_id), email="o@x.io", display_name="o", password_hash=None)
        p = Project(slug="demo", name="Demo", owner_id=u.id)
        s.add_all([u, p])
        await s.commit()
        return p.id


async def add(
    db: Database, pid: uuid.UUID, kind: TaskKind, title: str, parent: uuid.UUID | None = None
) -> uuid.UUID:
    async with db.sessionmaker() as s:
        t = await task_svc.create_task(
            s,
            ACTOR,
            pid,
            kind=kind,
            title=title,
            description=None,
            priority=Priority.NORMAL,
            parent_id=parent,
        )
        await s.commit()
        return t.id


async def task(db: Database, tid: uuid.UUID) -> Task:
    async with db.sessionmaker() as s:
        t = await s.get(Task, tid)
        assert t is not None
        return t


async def issue_id(db: Database, tid: uuid.UUID) -> int:
    iid = (await task(db, tid)).jira_issue_id
    assert iid is not None
    return iid


async def events(db: Database, event_type: str) -> int:
    async with db.sessionmaker() as s:
        return int(
            await s.scalar(
                select(func.count()).select_from(AuditEvent).where(AuditEvent.event_type == event_type)
            )
            or 0
        )


async def set_status(db: Database, tid: uuid.UUID, status: TaskStatus) -> None:
    async with db.sessionmaker() as s:
        t = await s.get(Task, tid)
        assert t is not None
        await task_svc.update_task(s, ACTOR, t, expected_version=None, status=status)
        await s.commit()


async def age_create_intents(db: Database) -> None:
    async with db.sessionmaker() as s:
        for row in (await s.scalars(select(ExternalSyncLog))).all():
            row.created_at = datetime.now(UTC) - timedelta(minutes=10)
        await s.commit()


class TestPush:
    async def test_hierarchy_maps_onto_jira_levels(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        epic = await add(db, pid, TaskKind.EPIC, "Auth")
        story = await add(db, pid, TaskKind.STORY, "Login", epic)
        sub = await add(db, pid, TaskKind.TASK, "Login form", story)
        bug = await add(db, pid, TaskKind.BUG, "Form crash", sub)  # under a sub-task: goes to the story
        direct = await add(db, pid, TaskKind.TASK, "Auth docs", epic)
        loose = await add(db, pid, TaskKind.TASK, "Housekeeping")
        report = await sync.push_all(db.sessionmaker)
        assert report.failures == []
        i = {t: tracker.issues[await issue_id(db, t)] for t in (epic, story, sub, bug, direct, loose)}
        assert (i[epic].type_name, i[epic].parent_id) == ("Epic", None)
        assert (i[story].type_name, i[story].parent_id) == ("Story", i[epic].id)
        assert (i[sub].subtask, i[sub].parent_id) == (True, i[story].id)
        assert (i[bug].subtask, i[bug].parent_id) == (True, i[story].id)
        assert (i[direct].type_name, i[direct].parent_id) == ("Task", i[epic].id)
        assert (i[loose].type_name, i[loose].parent_id) == ("Task", None)
        assert all(x.labels == (LABEL,) for x in i.values())
        assert f"aiep-ref:{story}" in i[story].description
        t = await task(db, story)
        assert (t.jira_issue_key, t.jira_sync_dirty) == (i[story].key, False)
        async with db.sessionmaker() as s:
            assert (await s.get(Project, pid)).jira_label == LABEL  # type: ignore[union-attr]
        # second run: nothing dirty, no remote calls
        n = len(tracker.calls)
        await sync.push_all(db.sessionmaker)
        assert len(tracker.calls) == n

    async def test_sync_bookkeeping_does_not_bump_user_version(self, db: Database, sync: JiraSync) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        before = (await task(db, tid)).version
        await sync.push_all(db.sessionmaker)
        after = await task(db, tid)
        assert after.jira_issue_id is not None
        assert after.version == before  # an editor holding `before` must not get a 412

    async def test_status_change_is_transitioned_and_echo_is_noop(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "Build API")
        await sync.push_all(db.sessionmaker)
        await set_status(db, tid, TaskStatus.IN_PROGRESS)
        await sync.push_all(db.sessionmaker)
        remote = tracker.issues[await issue_id(db, tid)]
        assert remote.status_name == "In Progress"
        before = await events(db, "task.status_changed")
        async with db.sessionmaker() as s:  # the webhook echo of our own change
            assert await sync.apply_remote(s, remote) == "unchanged"
            await s.commit()
        assert await events(db, "task.status_changed") == before

    async def test_ready_and_new_share_to_do_without_flapping(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await set_status(db, tid, TaskStatus.READY)
        await sync.push_all(db.sessionmaker)
        remote = tracker.issues[await issue_id(db, tid)]
        assert remote.status_name == "To Do"
        assert not any(c.startswith("transition") for c in tracker.calls)  # already in To Do
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, remote) == "unchanged"  # not downgraded to NEW
            await s.commit()
        assert (await task(db, tid)).status == TaskStatus.READY

    async def test_new_task_with_non_default_status_is_transitioned(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await set_status(db, tid, TaskStatus.DONE)
        await sync.push_all(db.sessionmaker)
        assert tracker.issues[await issue_id(db, tid)].status_name == "Done"

    async def test_missing_status_falls_back_to_coarser_one(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        tracker.statuses = {"To Do", "In Progress", "Done"}  # no "In Review" in this workflow
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await set_status(db, tid, TaskStatus.IN_REVIEW)
        await sync.push_all(db.sessionmaker)
        remote = tracker.issues[await issue_id(db, tid)]
        assert remote.status_name == "In Progress"
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, remote) == "unchanged"  # IN_REVIEW stays IN_REVIEW
        assert (await task(db, tid)).status == TaskStatus.IN_REVIEW

    async def test_unreachable_status_is_not_a_sync_failure(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await sync.push_all(db.sessionmaker)
        await set_status(db, tid, TaskStatus.BLOCKED)  # the default workflow has no "Blocked"
        report = await sync.push_all(db.sessionmaker)
        assert report.failures == []
        t = await task(db, tid)
        assert (t.status, t.jira_sync_dirty, t.jira_sync_error) == (TaskStatus.BLOCKED, False, None)
        assert tracker.issues[await issue_id(db, tid)].status_name == "To Do"

    async def test_lost_create_response_does_not_duplicate(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "Fragile")
        tracker.lose_create_response = True
        r1 = await sync.push_all(db.sessionmaker)
        assert (await task(db, tid)).jira_sync_dirty  # retryable: still pending
        assert r1.tasks == 0
        # Outcome unknown: within the in-flight grace nothing is retried (another run may be creating it).
        await sync.push_all(db.sessionmaker)
        assert (await task(db, tid)).jira_issue_id is None
        await age_create_intents(db)
        await sync.push_all(db.sessionmaker)
        assert (await task(db, tid)).jira_issue_id is not None  # adopted via its marker, not created again
        assert len([i for i in tracker.issues.values() if i.summary == "Fragile"]) == 1

    async def test_error_response_retries_without_waiting(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "Busy")
        real_create = tracker.create_issue
        calls = 0

        async def unavailable_once(*a: Any, **kw: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TrackerError("503", status=503, retryable=True)  # definitely not created
            return await real_create(*a, **kw)

        tracker.create_issue = unavailable_once  # type: ignore[method-assign]
        await sync.push_all(db.sessionmaker)
        await sync.push_all(db.sessionmaker)
        assert (await task(db, tid)).jira_issue_id is not None
        assert len([i for i in tracker.issues.values() if i.summary == "Busy"]) == 1

    async def test_failure_after_create_keeps_link_no_duplicate(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        """A failure after the remote create (here: the transition) must not lose the link."""
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await set_status(db, tid, TaskStatus.IN_PROGRESS)  # forces a transition right after the create
        tracker.fail_transition.append(TrackerError("503", status=503, retryable=True))

        async def search_lags(label: str, marker: str) -> None:
            return None  # search index not ready: the marker lookup cannot be relied on

        tracker.find_issue_by_marker = search_lags  # type: ignore[method-assign,assignment]
        await sync.push_all(db.sessionmaker)
        t = await task(db, tid)
        assert t.jira_issue_id is not None  # link survived the failure
        assert t.jira_sync_dirty  # status still to be pushed
        await sync.push_all(db.sessionmaker)
        assert len([i for i in tracker.issues.values() if i.summary == "T"]) == 1
        assert tracker.issues[t.jira_issue_id].status_name == "In Progress"

    async def test_local_edit_overwrites_remote_edit(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await sync.push_all(db.sessionmaker)
        iid = await issue_id(db, tid)
        tracker.human_edit(iid, summary="Edited remotely")
        async with db.sessionmaker() as s:
            t = await s.get(Task, tid)
            assert t
            await task_svc.update_task(s, ACTOR, t, expected_version=None, title="Edited locally")
            await s.commit()
        report = await sync.push_all(db.sessionmaker)
        assert report.failures == []
        assert tracker.issues[iid].summary == "Edited locally"  # local pending change is the newer intent

    async def test_permanent_error_recorded_and_not_retried(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        tracker.fail_next.append(TrackerValidation("Field 'summary' is too long", status=400))
        await sync.push_all(db.sessionmaker)
        t = await task(db, tid)
        assert t.jira_sync_error
        assert "too long" in t.jira_sync_error
        assert not t.jira_sync_dirty
        async with db.sessionmaker() as s:
            assert (await s.get(Project, pid)).health == ProjectHealth.AMBER  # type: ignore[union-attr]
        assert await events(db, "jira.sync_failed") == 1

    async def test_retryable_error_stays_dirty(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await sync.push_all(db.sessionmaker)
        await set_status(db, tid, TaskStatus.IN_PROGRESS)
        tracker.fail_next.append(TrackerError("503", status=503, retryable=True))
        await sync.push_all(db.sessionmaker)
        assert (await task(db, tid)).jira_sync_dirty
        await sync.push_all(db.sessionmaker)
        assert not (await task(db, tid)).jira_sync_dirty

    async def test_dependencies_become_blocks_links(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        a = await add(db, pid, TaskKind.TASK, "API")
        b = await add(db, pid, TaskKind.TASK, "DB schema")
        c = await add(db, pid, TaskKind.TASK, "Docs")
        async with db.sessionmaker() as s:
            ta, tc = await s.get(Task, a), await s.get(Task, c)
            assert ta
            assert tc
            await task_svc.add_dependency(s, ACTOR, ta, b, DependencyRelation.BLOCKS)  # b blocks a
            await task_svc.add_dependency(s, ACTOR, tc, a, DependencyRelation.FOLLOWS)  # c follows a
            await s.commit()
        await sync.push_all(db.sessionmaker)
        ids = {x: await issue_id(db, x) for x in (a, b, c)}
        assert (ids[b], ids[a]) in tracker.links
        assert (ids[a], ids[c]) in tracker.links
        async with db.sessionmaker() as s:
            assert all(d.jira_link_id for d in (await s.scalars(select(TaskDependency))).all())
        await sync.push_all(db.sessionmaker)  # idempotent
        assert len(tracker.links) == 2


class TestInbound:
    async def test_remote_status_change_applied_with_event(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await sync.push_all(db.sessionmaker)
        issue = tracker.human_edit(await issue_id(db, tid), status_name="On Hold", priority_name="Highest")
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, issue) == "updated"
            await s.commit()
        t = await task(db, tid)
        assert (t.status, t.priority) == (TaskStatus.BLOCKED, Priority.CRITICAL)
        assert not t.jira_sync_dirty  # inbound changes are not pushed back
        assert await events(db, "task.status_changed") == 1
        async with db.sessionmaker() as s:
            assert (await s.get(Project, pid)).health == ProjectHealth.RED  # type: ignore[union-attr]

    async def test_local_pending_change_wins(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await sync.push_all(db.sessionmaker)
        await set_status(db, tid, TaskStatus.IN_REVIEW)  # not yet pushed
        issue = tracker.human_edit(await issue_id(db, tid), status_name="Done")
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, issue) == "skipped_local_pending"
        assert (await task(db, tid)).status == TaskStatus.IN_REVIEW

    async def test_story_moved_to_another_epic_in_jira(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        e1 = await add(db, pid, TaskKind.EPIC, "E1")
        e2 = await add(db, pid, TaskKind.EPIC, "E2")
        story = await add(db, pid, TaskKind.STORY, "S", e1)
        sub = await add(db, pid, TaskKind.TASK, "Sub", story)
        await sync.push_all(db.sessionmaker)
        issue = tracker.human_edit(await issue_id(db, story), parent_id=await issue_id(db, e2))
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, issue) == "updated"
            await s.commit()
        assert (await task(db, story)).parent_id == e2
        # A sub-task's Jira parent is its story, which is what the platform expects: no change.
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, tracker.issues[await issue_id(db, sub)]) == "unchanged"

    async def test_issue_created_in_jira_with_project_label_is_imported(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        story = await add(db, pid, TaskKind.STORY, "S", await add(db, pid, TaskKind.EPIC, "E"))
        await sync.push_all(db.sessionmaker)
        epic = tracker.human_create("Created in Jira", "Epic", (LABEL, "frontend"))
        sub = tracker.human_create(
            "Jira sub-task", "Subtask", (LABEL,), subtask=True, parent_id=await issue_id(db, story)
        )
        tracker.human_create("Other team's issue", "Task", ("someone-else",))
        report = await sync.reconcile(db.sessionmaker)
        assert report.tasks == 2
        async with db.sessionmaker() as s:
            t = await s.scalar(select(Task).where(Task.jira_issue_id == epic.id))
            assert t is not None
            assert (t.kind, t.title, t.jira_issue_key, t.jira_sync_dirty) == (
                TaskKind.EPIC,
                "Created in Jira",
                epic.key,
                False,
            )
            st = await s.scalar(select(Task).where(Task.jira_issue_id == sub.id))
            assert st is not None
            assert (st.kind, st.parent_id) == (TaskKind.TASK, story)
        assert (await sync.reconcile(db.sessionmaker)).tasks == 0  # idempotent

    async def test_own_webhook_racing_the_push_is_not_imported(
        self, db: Database, sync: JiraSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        await sync.push_all(db.sessionmaker)  # label the project
        tid = await add(db, pid, TaskKind.TASK, "Racy")
        # The issue exists remotely (our create) but the platform has not committed the link yet.
        issue = await tracker.create_issue(IssueDraft("Racy", "Task", (LABEL,), f"x {task_marker(tid)}"))
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, issue) == "skipped_own_pending"
            await s.commit()
        async with db.sessionmaker() as s:
            assert await s.scalar(select(func.count()).select_from(Task)) == 1  # no duplicate import

    async def test_issue_without_a_platform_label_is_skipped(self, db: Database, sync: JiraSync) -> None:
        issue = FakeTracker().human_create("Elsewhere", "Task", ("other",))
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, issue) == "skipped_unknown_project"
