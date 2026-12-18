"""Live GitHub check (read-only): the PAT can see and push to the test repo, and CI status reads work.

Needs GITHUB_TOKEN and GITHUB_TEST_REPO (owner/name). Skipped otherwise.
"""

from __future__ import annotations

import os

import pytest

from app.integrations.github.client import GitHubClient

pytestmark = pytest.mark.integration
TOKEN = os.environ.get("GITHUB_TOKEN", "")
REPO = os.environ.get("GITHUB_TEST_REPO", "")


@pytest.mark.skipif(not TOKEN, reason="GITHUB_TOKEN not set")
@pytest.mark.skipif(not REPO, reason="GITHUB_TEST_REPO not set")
async def test_pat_reaches_the_test_repo() -> None:
    c = GitHubClient(TOKEN)
    try:
        repo = await c.get_repo(REPO)
        assert repo.full_name.lower() == REPO.lower()
        assert repo.can_push, "the token needs Contents: write on the test repo"
        import httpx

        async with httpx.AsyncClient() as h:
            head = (
                await h.get(
                    f"https://api.github.com/repos/{REPO}/commits/{repo.default_branch}",
                    headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"},
                )
            ).json()["sha"]
        ci = await c.ci_status(REPO, head)
        assert ci.status in ("pending", "success", "failure", "neutral")
    finally:
        await c.aclose()
