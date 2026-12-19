"""Real Jira Cloud round trip. Needs a Jira site and project (see deploy/jira/README.md).

JIRA_TEST_URL=https://<site>.atlassian.net JIRA_TEST_EMAIL=... JIRA_TEST_API_TOKEN=... \
    JIRA_TEST_PROJECT=AIEP pytest -m integration -k jira -s

Creates issues under a throw-away label and deletes them afterwards.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator

import pytest

from app.domain.enums import TaskStatus
from app.integrations.jira.client import SUBTASK_TYPE, JiraClient
from app.integrations.jira.mapping import Vocabulary
from app.integrations.jira.port import IssueDraft, IssuePatch

URL = os.environ.get("JIRA_TEST_URL")
EMAIL = os.environ.get("JIRA_TEST_EMAIL")
TOKEN = os.environ.get("JIRA_TEST_API_TOKEN")
PROJECT = os.environ.get("JIRA_TEST_PROJECT")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (URL and EMAIL and TOKEN and PROJECT),
        reason="JIRA_TEST_URL / JIRA_TEST_EMAIL / JIRA_TEST_API_TOKEN / JIRA_TEST_PROJECT not set",
    ),
]


@pytest.fixture
async def jira() -> AsyncIterator[JiraClient]:
    assert URL
    assert EMAIL
    assert TOKEN
    assert PROJECT
    c = JiraClient(URL, EMAIL, TOKEN, PROJECT)
    yield c
    await c.aclose()


async def test_hierarchy_transition_link_search_roundtrip(jira: JiraClient) -> None:
    info = await jira.check()
    print("jira project:", info)
    vocab = Vocabulary()
    label = f"aiep-it-{uuid.uuid4().hex[:8]}"
    marker = f"aiep-ref:{uuid.uuid4()}"
    created: list[int] = []
    try:
        epic = await jira.create_issue(IssueDraft("IT Epic", "Epic", (label,), f"Epic body\n\n{marker}"))
        created.append(epic.id)
        story = await jira.create_issue(
            IssueDraft("IT Story", vocab.types["story"], (label,), "Story body", "High", parent_id=epic.id)
        )
        created.append(story.id)
        sub = await jira.create_issue(
            IssueDraft("IT Sub-task", SUBTASK_TYPE, (label,), "", parent_id=story.id)
        )
        created.append(sub.id)
        other = await jira.create_issue(IssueDraft("IT Other", "Task", (label,), "", parent_id=epic.id))
        created.append(other.id)

        assert (epic.type_name, epic.parent_id) == ("Epic", None)
        assert story.parent_id == epic.id
        assert (sub.subtask, sub.parent_id) == (True, story.id)
        assert story.labels == (label,)
        print(
            "types:",
            epic.type_name,
            story.type_name,
            sub.type_name,
            other.type_name,
            "priority:",
            story.priority_name,
        )

        edited = await jira.update_issue(
            story.id, IssuePatch(summary="IT Story (edited)", priority_name="Low")
        )
        assert edited.summary == "IT Story (edited)"

        moved = await jira.transition_issue(sub.id, vocab.status_candidates(TaskStatus.IN_PROGRESS))
        assert moved.status_name.lower() == "in progress"
        done = await jira.transition_issue(sub.id, ["Done"])
        assert done.status_name.lower() == "done"

        link = await jira.create_link(other.id, story.id)  # "IT Other" blocks "IT Story"
        assert link > 0
        assert await jira.create_link(other.id, story.id) == link  # idempotent
        # Direction check, seen from the blocked issue: "is blocked by IT Other" is its inward side.
        body = await jira._request("GET", f"/rest/api/3/issue/{story.id}", params={"fields": "issuelinks"})
        inward = [
            lk
            for lk in body["fields"]["issuelinks"]
            if str((lk.get("inwardIssue") or {}).get("id")) == str(other.id)
        ]
        assert inward, f"link direction reversed: {body['fields']['issuelinks']}"

        issues = await jira.list_issues(label)
        assert {i.id for i in issues} == set(created)
        found = await jira.find_issue_by_marker(label, marker)
        assert found is not None
        assert found.id == epic.id
    finally:
        for issue_id in reversed(created):
            await jira._request("DELETE", f"/rest/api/3/issue/{issue_id}", params={"deleteSubtasks": "true"})
