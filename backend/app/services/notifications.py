"""Notifications (Phase 6): post important events to a Slack-compatible incoming webhook.

Reads the audit log after a cursor kept in Redis, so nothing is missed across restarts and nothing is
sent twice in normal operation (a crash between sending and saving the cursor can repeat one message). The
first run starts at the newest event rather than replaying history. Messages contain names, types and links
only.
"""

from __future__ import annotations

from typing import Any

import httpx
import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.persistence.models import AuditEvent, Project

log = structlog.get_logger(__name__)
CURSOR_KEY = "notify:cursor"
EVENTS = {
    "approval.requested",
    "approval.expired",
    "workflow.failed",
    "github.pr_merge_failed",
    "budget.exceeded",
    "project.completed",
}


def message(ev: AuditEvent, project: str, base_url: str) -> str:
    d: dict[str, Any] = ev.payload or {}
    base = base_url.rstrip("/")
    if ev.event_type == "approval.requested":
        kind = str(d.get("type", "")).replace("_", " ")
        role = d.get("required_role", "approver")
        return f"[AIEP] Approval needed ({role}): {kind} for *{project}* — {base}/approvals?id={ev.entity_id}"
    if ev.event_type == "approval.expired":
        return f"[AIEP] Approval expired: {str(d.get('type', '')).replace('_', ' ')} for *{project}*"
    if ev.event_type == "workflow.failed":
        return f"[AIEP] Workflow failed for *{project}* at {d.get('node')}: {str(d.get('error', ''))[:200]}"
    if ev.event_type == "github.pr_merge_failed":
        return f"[AIEP] Merging PR #{d.get('number')} failed for *{project}*; a person must look at it"
    if ev.event_type == "project.completed":
        return f"[AIEP] *{project}* completed ({d.get('pull_requests', 0)} pull requests)"
    return f"[AIEP] {ev.event_type} for *{project}*"


async def notify_pending(
    sessionmaker: async_sessionmaker[AsyncSession],
    redis: Any,
    url: str,
    base_url: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    limit: int = 50,
) -> int:
    if not url:
        return 0
    raw = await redis.get(CURSOR_KEY)
    async with sessionmaker() as s:
        if raw is None:  # first run: start from now, don't replay history
            newest = int(await s.scalar(select(func.max(AuditEvent.id))) or 0)
            await redis.set(CURSOR_KEY, newest)
            return 0
        cursor = int(raw)
        rows = (
            await s.execute(
                select(AuditEvent, Project.name)
                .outerjoin(Project, Project.id == AuditEvent.project_id)
                .where(AuditEvent.id > cursor, AuditEvent.event_type.in_(EVENTS))
                .order_by(AuditEvent.id)
                .limit(limit)
            )
        ).all()
        last = int(await s.scalar(select(func.max(AuditEvent.id))) or cursor)
    sent = 0
    async with httpx.AsyncClient(timeout=10, transport=transport) as http:
        for ev, project in rows:
            try:
                resp = await http.post(url, json={"text": message(ev, project or "a project", base_url)})
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning("notification_failed", event_id=ev.id, error=type(exc).__name__)
                await redis.set(CURSOR_KEY, ev.id - 1)
                return sent
            sent += 1
    # everything up to `last` has been looked at (sent, or not a notifying event)
    newest_sent = rows[-1][0].id if len(rows) == limit else last
    await redis.set(CURSOR_KEY, newest_sent)
    return sent
