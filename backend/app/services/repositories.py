"""Link a project to its GitHub repository (validated against GitHub with the platform's token)."""

from __future__ import annotations

import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, NotFound
from app.domain.enums import WorkflowStatus
from app.domain.principal import Principal
from app.events.outbox import record_event
from app.integrations.github.port import GitHubError, SourceControl
from app.persistence.models import GitHubRepository, Project, WorkflowRun

FULL_NAME = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")


async def get_repository(session: AsyncSession, project_id: uuid.UUID) -> GitHubRepository | None:
    return await session.scalar(select(GitHubRepository).where(GitHubRepository.project_id == project_id))


async def link_repository(
    session: AsyncSession,
    github: SourceControl | None,
    project_id: uuid.UUID,
    full_name: str,
    actor: Principal,
    *,
    default_branch: str | None = None,
) -> GitHubRepository:
    """Validate `owner/name` on GitHub (exists, token can push) and link it. Re-linking replaces the link.

    Wakes a workflow run that is waiting for a repository."""
    full_name = full_name.strip()
    if not FULL_NAME.match(full_name):
        raise AppError("Repository must be given as owner/name")
    if github is None:
        raise AppError("GitHub is not configured (GITHUB_TOKEN)")
    project = await session.get(Project, project_id)
    if project is None:
        raise NotFound("Project not found")
    try:
        info = await github.get_repo(full_name)
    except GitHubError as exc:
        if exc.status in (401, 403, 404):
            raise AppError(
                f"Repository {full_name} not found or the GitHub token has no access to it"
            ) from exc
        raise AppError(f"GitHub error: {exc}") from exc
    if not info.can_push:
        raise AppError(f"The GitHub token cannot push to {info.full_name} (needs Contents: write)")
    # `permissions.push` reflects the account's role; a fine-grained token can still lack repository access.
    missing = [
        p
        for p in await github.missing_permissions(info.full_name, default_branch or info.default_branch)
        if not p.startswith("checks")  # without Checks: read, CI is read from the Actions API instead
    ]
    if missing:
        raise AppError(
            f"The GitHub token is missing repository permissions on {info.full_name}: {', '.join(missing)}. "
            "Edit the fine-grained token: Contents, Pull requests: read and write; Checks, Actions: read."
        )
    repo = await get_repository(session, project_id)
    if repo is None:
        repo = GitHubRepository(project_id=project_id, github_repo_id=info.id, full_name=info.full_name)
        session.add(repo)
    repo.github_repo_id = info.id
    repo.full_name = info.full_name
    repo.default_branch = default_branch or info.default_branch
    await session.flush()
    record_event(
        session,
        event_type="github.repository_linked",
        actor=actor,
        entity_type="github_repository",
        entity_id=repo.id,
        project_id=project_id,
        data={"full_name": repo.full_name, "default_branch": repo.default_branch, "private": info.private},
    )
    await wake_runs_waiting_for_repository(session, project_id, repo.id)
    return repo


async def unlink_repository(session: AsyncSession, project_id: uuid.UUID, actor: Principal) -> bool:
    repo = await get_repository(session, project_id)
    if repo is None:
        return False
    record_event(
        session,
        event_type="github.repository_unlinked",
        actor=actor,
        entity_type="github_repository",
        entity_id=repo.id,
        project_id=project_id,
        data={"full_name": repo.full_name},
    )
    await session.delete(repo)
    return True


async def wake_runs_waiting_for_repository(
    session: AsyncSession, project_id: uuid.UUID, repo_id: uuid.UUID
) -> int:
    runs = (
        await session.scalars(
            select(WorkflowRun)
            .where(WorkflowRun.project_id == project_id, WorkflowRun.status == WorkflowStatus.INTERRUPTED)
            .with_for_update()
        )
    ).all()
    woken = 0
    for run in runs:
        if (run.pending_interrupt or {}).get("kind") == "repository":
            run.status = WorkflowStatus.QUEUED
            run.resume_payload = {"repository_id": str(repo_id)}
            woken += 1
    return woken
