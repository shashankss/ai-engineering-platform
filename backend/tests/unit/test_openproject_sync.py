"""Two-way sync behaviour against the in-memory tracker, including retries, duplicates and echoes."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.domain.enums import ActorType, DependencyRelation, Priority, ProjectHealth, TaskKind, TaskStatus
from app.domain.principal import Principal
from app.integrations.openproject.port import TrackerError, TrackerValidation
from app.persistence.db import Database
from app.persistence.models import AuditEvent, Project, Task, TaskDependency, User
from app.services import tasks as task_svc
from app.services.openproject_sync import OpenProjectSync
from tests.fakes.tracker import FakeTracker

ACTOR = Principal(ActorType.USER, "00000000-0000-0000-0000-000000000001")


@pytest.fixture
def tracker() -> FakeTracker:
    return FakeTracker()


@pytest.fixture
def sync(tracker: FakeTracker) -> OpenProjectSync:
    return OpenProjectSync(tracker)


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


class TestPush:
    async def test_project_and_hierarchy_pushed_parent_first(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        epic = await add(db, pid, TaskKind.EPIC, "Auth")
        story = await add(db, pid, TaskKind.STORY, "Login", epic)
        report = await sync.push_all(db.sessionmaker)
        assert report.failures == []
        assert "create_project:aiep-demo" in tracker.calls
        e, st = await task(db, epic), await task(db, story)
        assert e.openproject_id
        assert st.openproject_id
        assert tracker.wps[st.openproject_id].parent_id == e.openproject_id
        assert tracker.wps[st.openproject_id].type_name == "User story"
        assert f"aiep-ref:{story}" in tracker.wps[st.openproject_id].description
        assert not st.openproject_sync_dirty
        # second run: nothing dirty, no remote calls
        n = len(tracker.calls)
        await sync.push_all(db.sessionmaker)
        assert len(tracker.calls) == n

    async def test_existing_remote_project_is_adopted(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        existing = await tracker.create_project(identifier="aiep-demo", name="Demo", description="")
        await sync.push_all(db.sessionmaker)
        async with db.sessionmaker() as s:
            assert (await s.get(Project, pid)).openproject_id == existing.id  # type: ignore[union-attr]
        assert tracker.calls.count("create_project:aiep-demo") == 1

    async def test_status_change_is_pushed_and_echo_is_noop(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "Build API")
        await sync.push_all(db.sessionmaker)
        await set_status(db, tid, TaskStatus.IN_PROGRESS)
        await sync.push_all(db.sessionmaker)
        t = await task(db, tid)
        assert t.openproject_id is not None
        remote = tracker.wps[t.openproject_id]
        assert remote.status_name == "In progress"
        assert t.openproject_lock_version == remote.lock_version
        before = await events(db, "task.status_changed")
        async with db.sessionmaker() as s:  # the webhook echo of our own change
            assert await sync.apply_remote(s, remote) == "unchanged"
            await s.commit()
        assert await events(db, "task.status_changed") == before

    async def test_new_task_with_non_default_status_gets_status_patch(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await set_status(db, tid, TaskStatus.DONE)
        await sync.push_all(db.sessionmaker)
        t = await task(db, tid)
        assert tracker.wps[t.openproject_id].status_name == "Closed"  # type: ignore[index]

    async def test_lost_create_response_does_not_duplicate(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "Fragile")
        tracker.lose_create_response = True
        r1 = await sync.push_all(db.sessionmaker)
        assert (await task(db, tid)).openproject_sync_dirty  # retryable: still pending
        assert r1.tasks == 0
        await sync.push_all(db.sessionmaker)
        t = await task(db, tid)
        assert t.openproject_id is not None
        assert len([w for w in tracker.wps.values() if w.subject == "Fragile"]) == 1

    async def test_conflict_retries_with_fresh_lock_version(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await sync.push_all(db.sessionmaker)
        wp_id = (await task(db, tid)).openproject_id
        assert wp_id
        tracker.human_edit(wp_id, subject="Edited remotely")  # bumps lockVersion behind our back
        async with db.sessionmaker() as s:
            t = await s.get(Task, tid)
            assert t
            await task_svc.update_task(s, ACTOR, t, expected_version=None, title="Edited locally")
            await s.commit()
        report = await sync.push_all(db.sessionmaker)
        assert report.failures == []
        assert tracker.wps[wp_id].subject == "Edited locally"  # local pending change is the newer intent

    async def test_permanent_error_recorded_and_not_retried(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await sync.push_all(db.sessionmaker)
        tracker.forbidden_statuses.add("Closed")
        await set_status(db, tid, TaskStatus.DONE)
        await sync.push_all(db.sessionmaker)
        t = await task(db, tid)
        assert t.openproject_sync_error
        assert "not allowed" in t.openproject_sync_error
        assert not t.openproject_sync_dirty
        async with db.sessionmaker() as s:
            assert (await s.get(Project, pid)).health == ProjectHealth.AMBER  # type: ignore[union-attr]
        assert await events(db, "openproject.sync_failed") == 1

    async def test_retryable_error_stays_dirty(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await sync.push_all(db.sessionmaker)  # project + task created
        await set_status(db, tid, TaskStatus.IN_PROGRESS)
        tracker.fail_next.append(TrackerError("503", status=503, retryable=True))
        await sync.push_all(db.sessionmaker)
        assert (await task(db, tid)).openproject_sync_dirty
        await sync.push_all(db.sessionmaker)
        assert not (await task(db, tid)).openproject_sync_dirty

    async def test_project_create_failure_marks_project(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tracker.fail_next.append(TrackerValidation("Identifier has already been taken", status=422))
        await sync.push_all(db.sessionmaker)
        async with db.sessionmaker() as s:
            p = await s.get(Project, pid)
            assert p is not None
            assert p.openproject_sync_error
            assert "taken" in p.openproject_sync_error
            assert p.health == ProjectHealth.RED

    async def test_dependencies_become_relations(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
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
        ids = {x: (await task(db, x)).openproject_id for x in (a, b, c)}
        assert (ids[b], ids[a], "blocks") in tracker.relations
        assert (ids[c], ids[a], "follows") in tracker.relations
        async with db.sessionmaker() as s:
            deps = (await s.scalars(select(TaskDependency))).all()
            assert all(d.openproject_relation_id for d in deps)
        await sync.push_all(db.sessionmaker)  # idempotent
        assert len(tracker.relations) == 2


class TestInbound:
    async def test_remote_status_change_applied_with_event(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await sync.push_all(db.sessionmaker)
        wp = tracker.human_edit((await task(db, tid)).openproject_id or 0, status_name="On hold")
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, wp) == "updated"
            await s.commit()
        t = await task(db, tid)
        assert t.status == TaskStatus.BLOCKED
        assert not t.openproject_sync_dirty  # inbound changes are not pushed back
        assert await events(db, "task.status_changed") == 1
        async with db.sessionmaker() as s:
            p = await s.get(Project, pid)
            assert p is not None
            assert p.health == ProjectHealth.RED  # 1 of 1 open tasks blocked

    async def test_local_pending_change_wins(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        tid = await add(db, pid, TaskKind.TASK, "T")
        await sync.push_all(db.sessionmaker)
        await set_status(db, tid, TaskStatus.IN_REVIEW)  # not yet pushed
        wp = tracker.human_edit((await task(db, tid)).openproject_id or 0, status_name="Closed")
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, wp) == "skipped_local_pending"
        assert (await task(db, tid)).status == TaskStatus.IN_REVIEW

    async def test_unknown_work_package_is_imported(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        pid = await seed(db)
        await sync.push_all(db.sessionmaker)
        async with db.sessionmaker() as s:
            op_id = (await s.get(Project, pid)).openproject_id  # type: ignore[union-attr]
        from app.integrations.openproject.port import WorkPackageDraft

        wp = await tracker.create_work_package(op_id, WorkPackageDraft("Created in OpenProject", "Epic"))  # type: ignore[arg-type]
        report = await sync.reconcile(db.sessionmaker)
        assert report.tasks == 1
        async with db.sessionmaker() as s:
            t = await s.scalar(select(Task).where(Task.openproject_id == wp.id))
            assert t is not None
            assert (t.kind, t.title, t.openproject_sync_dirty) == (
                TaskKind.EPIC,
                "Created in OpenProject",
                False,
            )
        assert (await sync.reconcile(db.sessionmaker)).tasks == 0  # idempotent

    async def test_unknown_project_is_skipped(
        self, db: Database, sync: OpenProjectSync, tracker: FakeTracker
    ) -> None:
        from app.integrations.openproject.port import WorkPackageDraft

        wp = await tracker.create_work_package(999, WorkPackageDraft("Elsewhere", "Task"))
        async with db.sessionmaker() as s:
            assert await sync.apply_remote(s, wp) == "skipped_unknown_project"
