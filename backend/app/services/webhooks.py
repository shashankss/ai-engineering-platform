"""Inbound webhooks: verify -> persist (deduplicated) -> acknowledge. Processing happens in the worker."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.enums import ActorType, CIStatus, PullRequestState, WebhookSource, WebhookStatus
from app.domain.principal import Principal
from app.events.outbox import record_event
from app.integrations.github.port import CIResult, SourceControl, summarize
from app.integrations.openproject.client import parse_work_package
from app.persistence.models import GitHubRepository, PullRequest, WebhookEvent
from app.services import development as dev_svc
from app.services.openproject_sync import OPENPROJECT_ACTOR, OpenProjectSync

log = structlog.get_logger(__name__)
MAX_ATTEMPTS = 5
_ALGOS = {"sha1": hashlib.sha1, "sha256": hashlib.sha256}


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """OpenProject signs with `X-OP-Signature: sha1=<hex hmac>` (sha256 also accepted). Constant-time."""
    if not secret or not header or "=" not in header:
        return False
    algo, _, given = header.partition("=")
    digest = _ALGOS.get(algo.strip().lower())
    if digest is None:
        return False
    expected = hmac.new(secret.encode(), body, digest).hexdigest()
    return hmac.compare_digest(expected, given.strip().lower())


async def store_openproject_webhook(
    session: AsyncSession, body: bytes, valid: bool
) -> tuple[WebhookEvent | None, bool]:
    """Returns (event, duplicate). Invalid signatures are audited but their payload is not stored."""
    delivery_id = hashlib.sha256(body).hexdigest()  # OpenProject sends no delivery id; the body hash dedupes
    if not valid:
        record_event(
            session,
            event_type="webhook.rejected",
            actor=OPENPROJECT_ACTOR,
            entity_type="webhook",
            entity_id=None,
            data={"source": "openproject", "reason": "bad_signature", "delivery_id": delivery_id},
        )
        await session.commit()
        return None, False
    try:
        payload: dict[str, Any] = json.loads(body)
    except json.JSONDecodeError:
        payload = {"_unparseable": True}
    action = str(payload.get("action", "unknown"))[:120]
    ev = WebhookEvent(
        source=WebhookSource.OPENPROJECT,
        delivery_id=delivery_id,
        event_type=action,
        signature_valid=True,
        payload=payload,
        status=WebhookStatus.RECEIVED,
    )
    session.add(ev)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        return None, True
    record_event(
        session,
        event_type="webhook.received",
        actor=OPENPROJECT_ACTOR,
        entity_type="webhook",
        entity_id=ev.id,
        data={"source": "openproject", "action": action},
    )
    await session.commit()
    return ev, False


async def process_openproject_webhooks(
    sessionmaker: async_sessionmaker[AsyncSession], sync: OpenProjectSync, limit: int = 100
) -> int:
    """Apply received OpenProject webhooks. Idempotent: re-applying a state is a no-op."""
    async with sessionmaker() as s:
        ids = list(
            (
                await s.scalars(
                    select(WebhookEvent.id)
                    .where(
                        WebhookEvent.source == WebhookSource.OPENPROJECT,
                        WebhookEvent.status.in_((WebhookStatus.RECEIVED, WebhookStatus.FAILED)),
                        WebhookEvent.attempts < MAX_ATTEMPTS,
                    )
                    .order_by(WebhookEvent.received_at)
                    .limit(limit)
                )
            ).all()
        )
    done = 0
    for wid in ids:
        async with sessionmaker() as s:
            ev = await s.get(WebhookEvent, wid)
            if ev is None:
                continue
            ev.attempts += 1
            try:
                result = await _apply(s, sync, ev)
                ev.status = WebhookStatus.IGNORED if result.startswith("ignored") else WebhookStatus.PROCESSED
                ev.processed_at = datetime.now(UTC)
                record_event(
                    s,
                    event_type="webhook.processed",
                    actor=OPENPROJECT_ACTOR,
                    entity_type="webhook",
                    entity_id=ev.id,
                    data={"result": result},
                )
                await s.commit()
                done += 1
            except Exception as exc:
                await s.rollback()
                log.warning("webhook_processing_failed", webhook_id=str(wid), error=type(exc).__name__)
                async with sessionmaker() as s2:
                    failed = await s2.get(WebhookEvent, wid)
                    if failed is not None:
                        failed.attempts += 1
                        failed.status = WebhookStatus.FAILED
                        await s2.commit()
    return done


async def _apply(s: AsyncSession, sync: OpenProjectSync, ev: WebhookEvent) -> str:
    payload = ev.payload or {}
    if not ev.event_type.startswith("work_package:"):
        return f"ignored:{ev.event_type}"
    wp_body = payload.get("work_package")
    if not isinstance(wp_body, dict):
        return "ignored:no_work_package"
    return await sync.apply_remote(s, parse_work_package(wp_body))


# --------------------------------------------------------------------------- GitHub (Phase 5)

GITHUB_ACTOR = Principal(ActorType.WEBHOOK, "github")
GITHUB_EVENTS = {"ping", "pull_request", "check_suite", "check_run", "workflow_run", "status", "push"}


async def store_github_webhook(
    session: AsyncSession, body: bytes, valid: bool, delivery_id: str | None, event: str | None
) -> tuple[WebhookEvent | None, bool]:
    """Returns (event, duplicate). Deduplicated by X-GitHub-Delivery; invalid signatures are audited only."""
    delivery = (delivery_id or "").strip()[:200] or hashlib.sha256(body).hexdigest()
    kind = (event or "unknown").strip()[:60]
    if not valid:
        record_event(
            session,
            event_type="webhook.rejected",
            actor=GITHUB_ACTOR,
            entity_type="webhook",
            entity_id=None,
            data={"source": "github", "reason": "bad_signature", "delivery_id": delivery, "event": kind},
        )
        await session.commit()
        return None, False
    try:
        payload: dict[str, Any] = json.loads(body)
    except json.JSONDecodeError:
        payload = {"_unparseable": True}
    action = payload.get("action")
    ev = WebhookEvent(
        source=WebhookSource.GITHUB,
        delivery_id=delivery,
        event_type=f"{kind}:{action}"[:120] if action else kind,
        signature_valid=True,
        payload=payload,
        status=WebhookStatus.RECEIVED,
    )
    session.add(ev)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        return None, True
    record_event(
        session,
        event_type="webhook.received",
        actor=GITHUB_ACTOR,
        entity_type="webhook",
        entity_id=ev.id,
        data={"source": "github", "event": ev.event_type},
    )
    await session.commit()
    return ev, False


async def process_github_webhooks(
    sessionmaker: async_sessionmaker[AsyncSession], github: SourceControl | None, limit: int = 100
) -> int:
    """Apply received GitHub webhooks. Idempotent: CI is applied once per PR head SHA."""
    async with sessionmaker() as s:
        ids = list(
            (
                await s.scalars(
                    select(WebhookEvent.id)
                    .where(
                        WebhookEvent.source == WebhookSource.GITHUB,
                        WebhookEvent.status.in_((WebhookStatus.RECEIVED, WebhookStatus.FAILED)),
                        WebhookEvent.attempts < MAX_ATTEMPTS,
                    )
                    .order_by(WebhookEvent.received_at)
                    .limit(limit)
                )
            ).all()
        )
    done = 0
    for wid in ids:
        async with sessionmaker() as s:
            ev = await s.get(WebhookEvent, wid)
            if ev is None:
                continue
            ev.attempts += 1
            try:
                result = await _apply_github(s, github, ev)
                ev.status = WebhookStatus.IGNORED if result.startswith("ignored") else WebhookStatus.PROCESSED
                ev.processed_at = datetime.now(UTC)
                record_event(
                    s,
                    event_type="webhook.processed",
                    actor=GITHUB_ACTOR,
                    entity_type="webhook",
                    entity_id=ev.id,
                    project_id=ev.project_id,
                    data={"result": result},
                )
                await s.commit()
                done += 1
            except Exception as exc:
                await s.rollback()
                log.warning("github_webhook_failed", webhook_id=str(wid), error=type(exc).__name__)
                async with sessionmaker() as s2:
                    failed = await s2.get(WebhookEvent, wid)
                    if failed is not None:
                        failed.attempts += 1
                        failed.status = WebhookStatus.FAILED
                        await s2.commit()
    return done


def _sha_of(kind: str, p: dict[str, Any]) -> str | None:
    if kind == "check_suite":
        return (p.get("check_suite") or {}).get("head_sha")
    if kind == "check_run":
        return (p.get("check_run") or {}).get("head_sha")
    if kind == "workflow_run":
        return (p.get("workflow_run") or {}).get("head_sha")
    if kind == "status":
        return p.get("sha")
    return None


async def _apply_github(s: AsyncSession, github: SourceControl | None, ev: WebhookEvent) -> str:
    p = ev.payload or {}
    kind = ev.event_type.split(":", 1)[0]
    repo_name = str((p.get("repository") or {}).get("full_name") or "")
    if kind not in GITHUB_EVENTS or kind in ("ping", "push") or not repo_name:
        return f"ignored:{ev.event_type}"
    repos = {
        r.id: r
        for r in (
            await s.scalars(select(GitHubRepository).where(GitHubRepository.full_name == repo_name))
        ).all()
    }
    if not repos:
        return "ignored:untracked_repository"
    if kind == "pull_request":
        return await _apply_pull_request(s, ev, repos, p)
    sha = _sha_of(kind, p)
    if not sha:
        return "ignored:no_sha"
    prs = (
        await s.scalars(
            select(PullRequest)
            .where(
                PullRequest.repository_id.in_(list(repos)),
                PullRequest.head_sha == sha,
                PullRequest.state == PullRequestState.OPEN,
            )
            .with_for_update()
        )
    ).all()
    if not prs:
        return "ignored:no_tracked_pr"
    ev.project_id = repos[prs[0].repository_id].project_id
    if github is not None:
        ci = await github.ci_status(repo_name, sha)  # authoritative: every check and status for the commit
    else:
        ci = _ci_from_payload(kind, p)
    finished = [
        pr.number for pr in prs if await dev_svc.apply_ci(s, pr, ci, sha=sha, source=f"webhook:{kind}")
    ]
    return f"ci:{ci.status}:{finished}"


def _ci_from_payload(kind: str, p: dict[str, Any]) -> CIResult:
    obj = p.get(kind) or {}
    if kind == "status":
        state = str(p.get("state") or "pending")
        return summarize([], [{"context": p.get("context"), "state": state}])
    return summarize(
        [{"name": obj.get("name") or kind, "status": obj.get("status"), "conclusion": obj.get("conclusion")}],
        [],
    )


async def _apply_pull_request(
    s: AsyncSession, ev: WebhookEvent, repos: dict[Any, GitHubRepository], p: dict[str, Any]
) -> str:
    pr_obj = p.get("pull_request") or {}
    number = pr_obj.get("number")
    row = await s.scalar(
        select(PullRequest)
        .where(PullRequest.repository_id.in_(list(repos)), PullRequest.number == number)
        .with_for_update()
    )
    if row is None:
        return "ignored:untracked_pr"
    repo = repos[row.repository_id]
    ev.project_id = repo.project_id
    action = str(p.get("action") or "")
    head = str((pr_obj.get("head") or {}).get("sha") or row.head_sha)
    if action == "closed":
        merged = bool(pr_obj.get("merged"))
        new = PullRequestState.MERGED if merged else PullRequestState.CLOSED
        if row.state != new:
            row.state = new
            record_event(
                s,
                event_type="github.pr_merged" if merged else "github.pr_updated",
                actor=GITHUB_ACTOR,
                entity_type="pull_request",
                entity_id=row.id,
                project_id=repo.project_id,
                data={"number": row.number, "state": new.value},
            )
        return f"pr:{new.value}"
    if action in ("synchronize", "reopened", "edited", "opened") and head != row.head_sha:
        row.head_sha = head
        row.ci_status = CIStatus.PENDING
        row.state = PullRequestState.OPEN
        record_event(
            s,
            event_type="github.pr_updated",
            actor=GITHUB_ACTOR,
            entity_type="pull_request",
            entity_id=row.id,
            project_id=repo.project_id,
            data={"number": row.number, "head_sha": head},
        )
        return "pr:new_head"
    return f"ignored:pull_request:{action}"
