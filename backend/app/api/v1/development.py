"""Development Workspace API (Phase 5): repository link, pull requests with CI and test runs, workspaces."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import select

from app.api.deps import MemberDep, SessionDep, SettingsDep, ViewerDep
from app.core.errors import NotFound
from app.domain.enums import TestRunSource
from app.domain.schemas import (
    DevelopmentOut,
    PullRequestOut,
    RepositoryLink,
    RepositoryOut,
    TestRunOut,
    WorkspaceOut,
)
from app.integrations.github.port import SourceControl
from app.persistence.models import GitHubRepository, Project, PullRequest, Task, TestRun, Workspace
from app.services import repositories as repo_svc
from app.services.projects import get_project

router = APIRouter(tags=["development"])


def _github(request: Request) -> SourceControl | None:
    return getattr(request.app.state, "github", None)


@router.get("/projects/{project_id}/development", response_model=DevelopmentOut)
async def development(
    project_id: uuid.UUID, _: ViewerDep, session: SessionDep, settings: SettingsDep, request: Request
) -> DevelopmentOut:
    await get_project(session, project_id)
    repo = await repo_svc.get_repository(session, project_id)
    prs: list[PullRequestOut] = []
    if repo is not None:
        rows = (
            await session.execute(
                select(PullRequest, Task.title)
                .outerjoin(Task, Task.id == PullRequest.task_id)
                .join(GitHubRepository, GitHubRepository.id == PullRequest.repository_id)
                .where(GitHubRepository.project_id == project_id)
                .order_by(PullRequest.created_at.desc())
            )
        ).all()
        runs = (
            await session.scalars(
                select(TestRun)
                .where(TestRun.pull_request_id.in_([pr.id for pr, _ in rows]))
                .order_by(TestRun.created_at)
            )
        ).all()
        for pr, title in rows:
            out = PullRequestOut.model_validate(pr)
            prs.append(
                out.model_copy(
                    update={
                        "task_title": title,
                        "test_runs": [
                            TestRunOut.model_validate(r) for r in runs if r.pull_request_id == pr.id
                        ],
                    }
                )
            )
    workspaces = (
        await session.scalars(
            select(Workspace).where(Workspace.project_id == project_id).order_by(Workspace.created_at.desc())
        )
    ).all()
    sandbox_runs = (
        await session.scalars(
            select(TestRun)
            .join(Task, Task.id == TestRun.task_id)
            .where(Task.project_id == project_id, TestRun.source == TestRunSource.SANDBOX)
            .order_by(TestRun.created_at.desc())
            .limit(50)
        )
    ).all()
    return DevelopmentOut(
        repository=RepositoryOut.model_validate(repo) if repo else None,
        github_configured=_github(request) is not None,
        tools_configured=settings.tools_enabled,
        pull_requests=prs,
        workspaces=[WorkspaceOut.model_validate(w) for w in workspaces],
        sandbox_test_runs=[TestRunOut.model_validate(r) for r in sandbox_runs],
    )


@router.get("/pull-requests", response_model=list[PullRequestOut])
async def list_pull_requests(
    _: ViewerDep, session: SessionDep, state: str | None = None, limit: int = 100
) -> list[PullRequestOut]:
    """Agent pull requests across projects (Development Workspace), newest first."""
    stmt = (
        select(PullRequest, Task.title, Project.id, Project.name)
        .outerjoin(Task, Task.id == PullRequest.task_id)
        .join(GitHubRepository, GitHubRepository.id == PullRequest.repository_id)
        .join(Project, Project.id == GitHubRepository.project_id)
        .order_by(PullRequest.created_at.desc())
        .limit(max(1, min(limit, 200)))
    )
    if state:
        stmt = stmt.where(PullRequest.state == state)
    rows = (await session.execute(stmt)).all()
    return [
        PullRequestOut.model_validate(pr).model_copy(
            update={"task_title": title, "project_id": pid, "project_name": name}
        )
        for pr, title, pid, name in rows
    ]


@router.get("/projects/{project_id}/repository", response_model=RepositoryOut)
async def get_repository(project_id: uuid.UUID, _: ViewerDep, session: SessionDep) -> RepositoryOut:
    repo = await repo_svc.get_repository(session, project_id)
    if repo is None:
        raise NotFound("No repository linked")
    return RepositoryOut.model_validate(repo)


@router.put("/projects/{project_id}/repository", response_model=RepositoryOut)
async def link_repository(
    project_id: uuid.UUID, body: RepositoryLink, who: MemberDep, session: SessionDep, request: Request
) -> RepositoryOut:
    """Link (or re-link) the project's GitHub repository; checked on GitHub with the platform's token."""
    repo = await repo_svc.link_repository(
        session, _github(request), project_id, body.full_name, who, default_branch=body.default_branch
    )
    await session.commit()
    return RepositoryOut.model_validate(repo)


@router.delete("/projects/{project_id}/repository", status_code=status.HTTP_204_NO_CONTENT)
async def unlink_repository(project_id: uuid.UUID, who: MemberDep, session: SessionDep) -> Response:
    if not await repo_svc.unlink_repository(session, project_id, who):
        raise NotFound("No repository linked")
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
