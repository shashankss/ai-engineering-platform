from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select

from app.core.config import Settings
from app.domain.enums import WebhookStatus
from app.persistence.db import Database
from app.persistence.models import AuditEvent, Project, Task, WebhookEvent
from app.services.jira_sync import JiraSync
from app.services.webhooks import process_jira_webhooks, verify_signature
from tests.fakes.tracker import FakeTracker

SECRET = "jira-webhook-secret-123"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.jira_webhook_secret = SecretStr(SECRET)
    return settings


async def new_project(client: AsyncClient, h: dict[str, str]) -> str:
    r = await client.post(
        "/api/v1/projects",
        headers=h,
        json={"name": "Shop", "requirement_text": "An online shop with a cart and checkout."},
    )
    return str(r.json()["id"])


async def new_task(client: AsyncClient, h: dict[str, str], pid: str, **body: Any) -> dict[str, Any]:
    r = await client.post(f"/api/v1/projects/{pid}/tasks", headers=h, json=body)
    assert r.status_code == 201, r.text
    return dict(r.json())


class TestTasksApi:
    async def test_create_hierarchy_and_board(
        self, client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        pid = await new_project(client, admin_headers)
        epic = await new_task(client, admin_headers, pid, kind="epic", title="Checkout")
        story = await new_task(
            client, admin_headers, pid, kind="story", title="Pay by card", parent_id=epic["id"]
        )
        assert story["jira_sync_dirty"] is True
        board = (await client.get(f"/api/v1/projects/{pid}/tasks", headers=admin_headers)).json()
        assert [t["title"] for t in board["tasks"]] == ["Checkout", "Pay by card"]
        assert board["jira_browse_url"] is None  # Jira not configured

    @pytest.mark.parametrize(("kind", "parent_kind"), [("story", None), ("epic", "epic"), ("story", "story")])
    async def test_hierarchy_rules(
        self, client: AsyncClient, admin_headers: dict[str, str], kind: str, parent_kind: str | None
    ) -> None:
        pid = await new_project(client, admin_headers)
        body: dict[str, Any] = {"kind": kind, "title": "x"}
        if parent_kind:
            parent_body: dict[str, Any] = {"kind": parent_kind, "title": "p"}
            if parent_kind == "story":
                parent_body["parent_id"] = (
                    await new_task(client, admin_headers, pid, kind="epic", title="e")
                )["id"]
            body["parent_id"] = (await new_task(client, admin_headers, pid, **parent_body))["id"]
        r = await client.post(f"/api/v1/projects/{pid}/tasks", headers=admin_headers, json=body)
        assert r.status_code == 400

    async def test_patch_with_if_match(
        self, client: AsyncClient, admin_headers: dict[str, str], db: Database
    ) -> None:
        pid = await new_project(client, admin_headers)
        t = await new_task(client, admin_headers, pid, kind="task", title="Cart")
        r = await client.patch(
            f"/api/v1/tasks/{t['id']}",
            headers={**admin_headers, "If-Match": "99"},
            json={"status": "in_progress"},
        )
        assert r.status_code == 412
        r = await client.patch(
            f"/api/v1/tasks/{t['id']}",
            headers={**admin_headers, "If-Match": str(t["version"])},
            json={"status": "blocked"},
        )
        assert r.status_code == 200
        assert r.json()["status"] == "blocked"
        detail = (await client.get(f"/api/v1/projects/{pid}", headers=admin_headers)).json()
        assert detail["health"] == "red"
        assert detail["summary"]["tasks_by_status"] == {"blocked": 1}

    async def test_dependency_cycle_rejected(
        self, client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        pid = await new_project(client, admin_headers)
        a, b, c = [await new_task(client, admin_headers, pid, kind="task", title=n) for n in "abc"]
        ok = await client.post(
            f"/api/v1/tasks/{a['id']}/dependencies",
            headers=admin_headers,
            json={"depends_on_task_id": b["id"]},
        )
        assert ok.status_code == 201
        await client.post(
            f"/api/v1/tasks/{b['id']}/dependencies",
            headers=admin_headers,
            json={"depends_on_task_id": c["id"]},
        )
        cyc = await client.post(
            f"/api/v1/tasks/{c['id']}/dependencies",
            headers=admin_headers,
            json={"depends_on_task_id": a["id"]},
        )
        assert cyc.status_code == 400
        assert "cycle" in cyc.json()["detail"]
        dup = await client.post(
            f"/api/v1/tasks/{a['id']}/dependencies",
            headers=admin_headers,
            json={"depends_on_task_id": b["id"]},
        )
        assert dup.status_code == 409

    async def test_dependency_between_parent_and_child_rejected(
        self, client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        pid = await new_project(client, admin_headers)
        epic = await new_task(client, admin_headers, pid, kind="epic", title="E")
        story = await new_task(client, admin_headers, pid, kind="story", title="S", parent_id=epic["id"])
        task = await new_task(client, admin_headers, pid, kind="task", title="T", parent_id=story["id"])
        for a, b in ((epic, task), (task, epic), (story, epic)):
            r = await client.post(
                f"/api/v1/tasks/{a['id']}/dependencies",
                headers=admin_headers,
                json={"depends_on_task_id": b["id"]},
            )
            assert r.status_code == 400, (a["title"], b["title"])
            assert "parent or child" in r.json()["detail"]

    async def test_viewer_and_agent_cannot_modify(
        self,
        client: AsyncClient,
        admin_headers: dict[str, str],
        viewer_headers: dict[str, str],
        agent_headers: dict[str, str],
    ) -> None:
        pid = await new_project(client, admin_headers)
        for h in (viewer_headers, agent_headers):
            r = await client.post(
                f"/api/v1/projects/{pid}/tasks", headers=h, json={"kind": "task", "title": "x"}
            )
            assert r.status_code == 403

    async def test_sync_now_clears_errors(
        self, client: AsyncClient, admin_headers: dict[str, str], db: Database
    ) -> None:
        pid = await new_project(client, admin_headers)
        t = await new_task(client, admin_headers, pid, kind="task", title="x")
        async with db.sessionmaker() as s:
            row = await s.get(Task, __import__("uuid").UUID(t["id"]))
            assert row
            row.jira_sync_error, row.jira_sync_dirty = "boom", False
            await s.commit()
        r = await client.post(f"/api/v1/projects/{pid}/jira/sync", headers=admin_headers)
        assert r.status_code == 202
        t2 = (await client.get(f"/api/v1/tasks/{t['id']}", headers=admin_headers)).json()
        assert (t2["jira_sync_error"], t2["jira_sync_dirty"]) == (None, True)
        d = (await client.get(f"/api/v1/projects/{pid}", headers=admin_headers)).json()
        assert d["jira"]["sync_pending"] is True

    async def test_jira_links_when_configured(
        self, client: AsyncClient, admin_headers: dict[str, str], settings: Settings, db: Database
    ) -> None:
        settings.jira_url, settings.jira_email, settings.jira_project_key = (
            "https://site.atlassian.net",
            "bot@example.com",
            "AIEP",
        )
        settings.jira_api_token = SecretStr("t")
        pid = await new_project(client, admin_headers)
        async with db.sessionmaker() as s:
            p = await s.get(Project, __import__("uuid").UUID(pid))
            assert p
            p.jira_label = "aiep-shop"
            await s.commit()
        board = (await client.get(f"/api/v1/projects/{pid}/tasks", headers=admin_headers)).json()
        assert board["jira_browse_url"] == "https://site.atlassian.net/browse/"
        d = (await client.get(f"/api/v1/projects/{pid}", headers=admin_headers)).json()
        assert d["jira"]["enabled"] is True
        assert d["jira"]["url"].startswith("https://site.atlassian.net/issues/?jql=")
        assert "aiep-shop" in d["jira"]["url"]


def sign(body: bytes, secret: str = SECRET, algo: str = "sha256") -> str:
    return f"{algo}=" + hmac.new(secret.encode(), body, getattr(hashlib, algo)).hexdigest()


class TestWebhooks:
    def test_verify_signature(self) -> None:
        body = b'{"a":1}'
        assert verify_signature(SECRET, body, sign(body))
        assert verify_signature(SECRET, body, sign(body, algo="sha1"))
        assert not verify_signature(SECRET, body, sign(body, secret="other"))
        assert not verify_signature(SECRET, body, "md5=abc")
        assert not verify_signature(SECRET, body, None)
        assert not verify_signature("", body, sign(body, secret=""))

    async def test_bad_signature_401_and_audited(self, client: AsyncClient, db: Database) -> None:
        r = await client.post(
            "/api/v1/webhooks/jira", content=b"{}", headers={"X-Hub-Signature": "sha256=00"}
        )
        assert r.status_code == 401
        sha1 = await client.post(
            "/api/v1/webhooks/jira", content=b"{}", headers={"X-Hub-Signature": sign(b"{}", algo="sha1")}
        )
        assert sha1.status_code == 401  # only sha256 is accepted
        async with db.sessionmaker() as s:
            assert await s.scalar(select(AuditEvent).where(AuditEvent.event_type == "webhook.rejected"))
            assert not (await s.scalars(select(WebhookEvent))).all()

    async def test_duplicate_delivery_is_200_noop(self, client: AsyncClient) -> None:
        body = json.dumps({"webhookEvent": "jira:issue_updated", "issue": {"id": "10007"}}).encode()
        h = {"X-Hub-Signature": sign(body), "X-Atlassian-Webhook-Identifier": "d-1"}
        assert (await client.post("/api/v1/webhooks/jira", content=body, headers=h)).status_code == 202
        r = await client.post("/api/v1/webhooks/jira", content=body, headers=h)  # Jira retrying the delivery
        assert (r.status_code, r.json()["status"]) == (200, "duplicate")

    async def test_unconfigured_secret_is_503(self, client: AsyncClient, settings: Settings) -> None:
        settings.jira_webhook_secret = SecretStr("")
        r = await client.post("/api/v1/webhooks/jira", content=b"{}")
        assert r.status_code == 503

    async def test_webhook_processing_applies_status(
        self, client: AsyncClient, admin_headers: dict[str, str], db: Database
    ) -> None:
        pid = await new_project(client, admin_headers)
        t = await new_task(client, admin_headers, pid, kind="task", title="Login page")
        tracker = FakeTracker()
        issue = tracker.human_create("Login page", "Task", ("aiep-shop",))
        async with db.sessionmaker() as s:  # pretend it was already pushed as that issue
            p = await s.get(Project, __import__("uuid").UUID(pid))
            row = await s.get(Task, __import__("uuid").UUID(t["id"]))
            assert p
            assert row
            p.jira_label, row.jira_issue_id, row.jira_sync_dirty = "aiep-shop", issue.id, False
            await s.commit()
        tracker.human_edit(issue.id, status_name="In Progress")
        for delivery, event in (
            ("d-1", "jira:issue_updated"),
            ("d-1", "jira:issue_updated"),
            ("d-2", "comment_created"),
        ):
            # The payload's fields are stale on purpose: processing reads the issue as it is now.
            body = json.dumps({"webhookEvent": event, "issue": {"id": str(issue.id), "fields": {}}}).encode()
            await client.post(
                "/api/v1/webhooks/jira",
                content=body,
                headers={"X-Hub-Signature": sign(body), "X-Atlassian-Webhook-Identifier": delivery},
            )
        n = await process_jira_webhooks(db.sessionmaker, JiraSync(tracker))
        assert n == 2  # the retried delivery was deduplicated at intake
        got = (await client.get(f"/api/v1/tasks/{t['id']}", headers=admin_headers)).json()
        assert got["status"] == "in_progress"
        async with db.sessionmaker() as s:
            statuses = sorted(e.status for e in (await s.scalars(select(WebhookEvent))).all())
            assert statuses == sorted([WebhookStatus.PROCESSED, WebhookStatus.IGNORED])
        assert await process_jira_webhooks(db.sessionmaker, JiraSync(tracker)) == 0


class TestWorkerLock:
    async def test_sync_runs_are_mutually_exclusive(self) -> None:
        import fakeredis.aioredis

        from app.workers.main import exclusive

        redis = fakeredis.aioredis.FakeRedis()
        async with exclusive(redis, "jira_sync") as first:
            assert first
            async with exclusive(redis, "jira_sync") as second:
                assert not second  # an overlapping tick must skip, not run concurrently
        async with exclusive(redis, "jira_sync") as again:
            assert again  # released after the first run
            await redis.set("lock:jira_sync", "someone-else")  # ours expired; another run took it
        assert await redis.get("lock:jira_sync") == b"someone-else"  # we must not release theirs
        await redis.aclose()

    def test_jira_reconcile_is_scheduled_off_the_push_grid(self) -> None:
        """Regression (live Jira run): both jobs ran at :30 and every reconcile lost the lock to a push."""
        from app.workers import main

        assert main.JIRA_RECONCILE_SECOND not in main.JIRA_PUSH_SECONDS

    async def test_jira_reconcile_waits_for_a_running_push(self) -> None:
        import asyncio

        import fakeredis.aioredis

        from app.services.jira_sync import SyncReport
        from app.workers import main

        class Sync:
            calls = 0

            async def reconcile(self, _sm: object) -> SyncReport:
                Sync.calls += 1
                return SyncReport(projects=1)

        redis = fakeredis.aioredis.FakeRedis()
        await redis.set("lock:jira_sync", "push-in-progress")

        async def push_finishes() -> None:
            await asyncio.sleep(1.5)
            await redis.delete("lock:jira_sync")

        releaser = asyncio.create_task(push_finishes())
        ctx = {"jira_sync": Sync(), "redis": redis, "db": type("Db", (), {"sessionmaker": None})()}
        result = await main.jira_reconcile_job(ctx)
        await releaser
        assert result == {"projects": 1, "tasks": 0, "failures": []}
        assert Sync.calls == 1
