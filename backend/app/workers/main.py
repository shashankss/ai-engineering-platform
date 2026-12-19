"""arq worker: background jobs run here, never in API request handlers."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import AsyncExitStack
from typing import Any

from arq import cron
from arq.connections import RedisSettings
from redis.asyncio import Redis

from app.core.config import Settings, get_settings
from app.core.locks import exclusive, is_locked
from app.core.logging import configure_logging, get_logger
from app.core.tracing import configure_tracing, span
from app.domain.enums import AgentRole
from app.events.bus import RedisStreamBus
from app.events.outbox import relay_outbox
from app.integrations.a2a.http import A2AHttpClient
from app.integrations.github.client import GitHubClient
from app.integrations.github.port import SourceControl
from app.integrations.jira.client import JiraClient
from app.integrations.jira.mapping import Vocabulary
from app.integrations.storage.local import LocalArtifactStore
from app.integrations.tools.http import GatewayWorkspaces
from app.integrations.tools.port import WorkspaceProvisioner
from app.persistence.db import Database
from app.services import approvals as approval_svc
from app.services import delegation
from app.services import development as dev_svc
from app.services import workflows as wf_svc
from app.services.agents import refresh_registry
from app.services.jira_sync import JiraSync
from app.services.notifications import notify_pending
from app.services.webhooks import process_github_webhooks, process_jira_webhooks
from app.workflows.checkpoint import open_checkpointer
from app.workflows.lifecycle import WorkflowDeps
from app.workflows.runner import WorkflowRunner, lock_name

log = get_logger(__name__)


def build_jira_sync(settings: Settings) -> JiraSync | None:
    if not settings.jira_enabled:
        return None
    client = JiraClient(
        settings.jira_url,
        settings.jira_email,
        settings.jira_api_token.get_secret_value(),
        settings.jira_project_key,
        link_type=settings.jira_link_type,
    )
    vocab = Vocabulary.from_overrides(
        settings.jira_status_map, settings.jira_type_map, settings.jira_priority_map
    )
    return JiraSync(client, vocab)


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.secret_values())
    configure_tracing("aiep-worker", settings.otel_exporter_otlp_endpoint)
    ctx["db"] = Database(settings.database_url)
    ctx["redis_events"] = Redis.from_url(settings.redis_url)
    ctx["bus"] = RedisStreamBus(ctx["redis_events"], settings.events_stream, settings.events_stream_maxlen)
    ctx["jira_sync"] = build_jira_sync(settings)
    ctx["settings"] = settings
    ctx["agents"] = A2AHttpClient(
        settings.agent_a2a_token.get_secret_value(), timeout=settings.agent_call_timeout_seconds
    )
    github: SourceControl | None = (
        GitHubClient(settings.github_token.get_secret_value(), settings.github_api_url)
        if settings.github_enabled
        else None
    )
    workspaces: WorkspaceProvisioner | None = (
        GatewayWorkspaces(settings.mcp_admin_url, settings.mcp_admin_token.get_secret_value())
        if settings.tools_enabled
        else None
    )
    ctx["github"], ctx["workspaces"] = github, workspaces
    stack = AsyncExitStack()
    ctx["exit_stack"] = stack
    checkpointer = await stack.enter_async_context(open_checkpointer(settings.database_url))
    deps = WorkflowDeps(
        sessionmaker=ctx["db"].sessionmaker,
        agents=ctx["agents"],
        store=LocalArtifactStore(settings.artifacts_dir),
        settings=settings,
        redis=ctx["redis_events"],
        github=github,
        workspaces=workspaces,
    )
    ctx["workflows"] = WorkflowRunner(deps, checkpointer, ctx["redis_events"])
    log.info(
        "worker_started",
        jira_sync=ctx["jira_sync"] is not None,
        agent_registry=len(settings.agent_registry),
        github=github is not None,
        tools=workspaces is not None,
        checkpointer=type(checkpointer).__name__,
    )


async def shutdown(ctx: dict[str, Any]) -> None:
    if ctx.get("op_sync"):
        await ctx["op_sync"].tracker.aclose()
    if ctx.get("exit_stack"):
        await ctx["exit_stack"].aclose()
    if ctx.get("agents"):
        await ctx["agents"].aclose()
    for key in ("github", "workspaces"):
        if ctx.get(key) is not None:
            await ctx[key].aclose()
    await ctx["redis_events"].aclose()
    await ctx["db"].dispose()


async def relay_outbox_job(ctx: dict[str, Any]) -> int:
    total = 0
    while (n := await relay_outbox(ctx["db"].sessionmaker, ctx["bus"])) > 0:
        total += n
    return total


async def jira_push_job(ctx: dict[str, Any]) -> dict[str, Any] | None:
    sync: JiraSync | None = ctx.get("jira_sync")
    if sync is None:
        return None
    async with exclusive(ctx["redis"], "jira_sync") as acquired:
        if not acquired:
            return {"skipped": "another sync run in progress"}
        r = await sync.push_all(ctx["db"].sessionmaker)
    if r.projects or r.tasks or r.relations or r.failures:
        log.info(
            "jira_push",
            projects=r.projects,
            tasks=r.tasks,
            relations=r.relations,
            failures=len(r.failures),
        )
    return {"projects": r.projects, "tasks": r.tasks, "relations": r.relations, "failures": r.failures[:20]}


async def jira_webhooks_job(ctx: dict[str, Any]) -> int | None:
    sync: JiraSync | None = ctx.get("jira_sync")
    if sync is None:
        return None
    return await process_jira_webhooks(ctx["db"].sessionmaker, sync)


RECONCILE_LOCK_TRIES = 20
JIRA_PUSH_SECONDS = set(range(0, 60, 5))
JIRA_RECONCILE_SECOND = 32  # off the push grid


async def jira_reconcile_job(ctx: dict[str, Any]) -> dict[str, Any] | None:
    sync: JiraSync | None = ctx.get("jira_sync")
    if sync is None:
        return None
    # The push job takes the same lock every 5 s; wait for it rather than skip, or a busy push loop could
    # starve the reconcile (it did: both were scheduled at second 30, so every reconcile was skipped).
    for _ in range(RECONCILE_LOCK_TRIES):
        async with exclusive(ctx["redis"], "jira_sync") as acquired:
            if acquired:
                r = await sync.reconcile(ctx["db"].sessionmaker)
                break
        await asyncio.sleep(1)
    else:
        return {"skipped": "another sync run in progress"}
    if r.tasks or r.failures:
        log.info("jira_reconcile", projects=r.projects, tasks=r.tasks, failures=len(r.failures))
    return {"projects": r.projects, "tasks": r.tasks, "failures": r.failures[:20]}


async def agent_registry_job(ctx: dict[str, Any]) -> dict[str, Any]:
    settings: Settings = ctx["settings"]
    r = await refresh_registry(
        ctx["db"].sessionmaker,
        ctx["agents"],
        settings.agent_registry,
        {AgentRole.SUPERVISOR: settings.supervisor_model, AgentRole.ENGINEERING: settings.engineering_model},
    )
    log.info("agent_registry_refreshed", discovered=r.discovered, failed=len(r.failed))
    return {"discovered": r.discovered, "failed": r.failed}


async def workflow_dispatch_job(ctx: dict[str, Any]) -> int:
    """Claim queued runs (new, resumed by a decision, or retried) and run each as its own job."""
    async with ctx["db"].sessionmaker() as session, session.begin():
        claimed = await wf_svc.claim_queued(session)
    for run_id in claimed:
        await ctx["redis"].enqueue_job("run_workflow_job", str(run_id))
    return len(claimed)


async def run_workflow_job(ctx: dict[str, Any], run_id: str) -> str:
    runner: WorkflowRunner = ctx["workflows"]
    with span("workflow.run", run_id=run_id) as s:
        result = await runner.run(uuid.UUID(run_id))
        s.set_attribute("result", result)
        return result


async def a2a_reconcile_job(ctx: dict[str, Any]) -> dict[str, int]:
    """Poll tasks/get for delegations whose push notification never arrived."""
    settings: Settings = ctx["settings"]
    counts = await delegation.reconcile(
        ctx["db"].sessionmaker, ctx["agents"], settings.a2a_reconcile_after_seconds
    )
    if counts["completed"] or counts["lost"]:
        log.info("a2a_reconciled", **counts)
    return counts


async def agent_slots_job(ctx: dict[str, Any]) -> int:
    """Safety net for the per-agent queue: wake runs waiting for an agent that has free slots."""
    settings: Settings = ctx["settings"]
    return await delegation.wake_all_free(ctx["db"].sessionmaker, settings.agent_max_inflight)


async def workflow_recover_job(ctx: dict[str, Any]) -> int:
    """A run left `running` with no live lock (worker crashed, or the job was lost) is re-queued; it resumes
    from its last checkpoint."""
    settings: Settings = ctx["settings"]
    requeued = 0
    async with ctx["db"].sessionmaker() as session, session.begin():
        for run_id in await wf_svc.stale_running(session, settings.workflow_stale_after_seconds):
            if not await is_locked(ctx["redis_events"], lock_name(run_id)) and await wf_svc.requeue(
                session, run_id
            ):
                requeued += 1
        orphans = await wf_svc.wake_orphaned(session)
    if requeued:
        log.warning("workflow_runs_requeued", count=requeued)
    if orphans:
        log.warning("workflow_missed_wakeups_repaired", count=len(orphans))
    return requeued + len(orphans)


async def github_webhooks_job(ctx: dict[str, Any]) -> int:
    """Apply received GitHub webhooks (PR state, CI results)."""
    with span("github.webhooks"):
        return await process_github_webhooks(ctx["db"].sessionmaker, ctx.get("github"))


async def ci_poll_job(ctx: dict[str, Any]) -> dict[str, int] | None:
    """Poll GitHub for CI results of open PRs (missed webhooks, or GitHub cannot reach this platform)."""
    github: SourceControl | None = ctx.get("github")
    if github is None:
        return None
    settings: Settings = ctx["settings"]
    counts = await dev_svc.poll_ci(
        ctx["db"].sessionmaker,
        github,
        min_interval_seconds=settings.ci_poll_seconds,
        timeout_minutes=settings.ci_timeout_minutes,
    )
    if counts["completed"] or counts["timed_out"] or counts["errors"]:
        log.info("ci_polled", **counts)
    return counts


async def approval_expiry_job(ctx: dict[str, Any]) -> int:
    """Expire pending approvals past their due time; the waiting runs resume with decision "expired"."""
    async with ctx["db"].sessionmaker() as session, session.begin():
        expired = await approval_svc.expire_due(session)
    if expired:
        log.info("approvals_expired", count=len(expired))
    return len(expired)


async def notify_job(ctx: dict[str, Any]) -> int:
    settings: Settings = ctx["settings"]
    return await notify_pending(
        ctx["db"].sessionmaker, ctx["redis_events"], settings.notify_webhook_url, settings.public_base_url
    )


EVERY_SECOND = set(range(60))


class WorkerSettings:
    functions = [
        relay_outbox_job,
        jira_push_job,
        jira_webhooks_job,
        jira_reconcile_job,
        agent_registry_job,
        workflow_dispatch_job,
        run_workflow_job,
        workflow_recover_job,
        a2a_reconcile_job,
        github_webhooks_job,
        ci_poll_job,
        approval_expiry_job,
        notify_job,
        agent_slots_job,
    ]
    cron_jobs = [
        # Relay is idempotent and uses SKIP LOCKED; every second keeps SSE latency low.
        cron(relay_outbox_job, second=EVERY_SECOND, unique=True, run_at_startup=True),
        cron(jira_push_job, second=JIRA_PUSH_SECONDS, unique=True),
        cron(jira_webhooks_job, second=set(range(0, 60, 2)), unique=True),
        # Every minute: Jira Cloud cannot reach a local machine, so without a public webhook URL the
        # reconcile is how changes made in Jira arrive.
        cron(
            jira_reconcile_job,
            second={JIRA_RECONCILE_SECOND},
            unique=True,
            run_at_startup=True,
        ),
        cron(agent_registry_job, minute=set(range(0, 60, 5)), second={10}, unique=True, run_at_startup=True),
        cron(workflow_dispatch_job, second=set(range(0, 60, 2)), unique=True),
        cron(workflow_recover_job, second={45}, unique=True),
        cron(a2a_reconcile_job, second={15, 45}, unique=True),
        cron(github_webhooks_job, second=set(range(1, 60, 2)), unique=True),
        cron(ci_poll_job, second=set(range(5, 60, 10)), unique=True),
        cron(approval_expiry_job, second={20}, unique=True),
        cron(notify_job, second=set(range(3, 60, 10)), unique=True),
        cron(agent_slots_job, second=set(range(7, 60, 15)), unique=True),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 20
    # Workflow runs wait on LLM-backed agent calls (free models can take minutes per call).
    job_timeout = 3600
