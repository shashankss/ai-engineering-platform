"""JiraClient against recorded-shape Jira Cloud REST v3 responses (httpx.MockTransport)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.integrations.jira.client import SUBTASK_TYPE, JiraClient, adf_to_text, parse_issue, text_to_adf
from app.integrations.jira.port import (
    IssueDraft,
    IssuePatch,
    TrackerError,
    TrackerNotFound,
    TrackerValidation,
)

PROJECT = {
    "id": "10000",
    "key": "AIEP",
    "name": "AI Engineering",
    "style": "next-gen",
    "issueTypes": [
        {"id": "1", "name": "Epic", "subtask": False, "hierarchyLevel": 1},
        {"id": "2", "name": "Story", "subtask": False, "hierarchyLevel": 0},
        {"id": "3", "name": "Task", "subtask": False, "hierarchyLevel": 0},
        {"id": "4", "name": "Subtask", "subtask": True, "hierarchyLevel": -1},
    ],
}
FIELDS_WITH_PRIORITY = {"fields": [{"fieldId": "summary"}, {"fieldId": "priority"}, {"fieldId": "parent"}]}
FIELDS_NO_PRIORITY = {"fields": [{"fieldId": "summary"}, {"fieldId": "parent"}]}


def issue_json(
    issue_id: int = 10007,
    status: str = "To Do",
    parent: int | None = None,
    itype: str = "Story",
    subtask: bool = False,
    description: Any = None,
) -> dict[str, Any]:
    return {
        "id": str(issue_id),
        "key": f"AIEP-{issue_id - 10000}",
        "fields": {
            "summary": "Login page",
            "issuetype": {"id": "2", "name": itype, "subtask": subtask},
            "status": {"name": status, "statusCategory": {"key": "new"}},
            "priority": {"name": "Medium"},
            "parent": {"id": str(parent), "key": "AIEP-1"} if parent else None,
            "labels": ["aiep-demo"],
            "description": description
            if description is not None
            else text_to_adf("Body\n\n---\nRef: aiep-ref:abc"),
            "updated": "2026-12-19T10:00:00.000+0100",
        },
    }


class Recorder:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)


def client(handler: Callable[[httpx.Request], httpx.Response]) -> tuple[JiraClient, Recorder]:
    rec = Recorder(handler)
    c = JiraClient(
        "https://site.atlassian.net/",
        "bot@example.com",
        "t0ken",
        "AIEP",
        transport=httpx.MockTransport(rec),
        backoff_base=0,
    )
    return c, rec


def body(r: httpx.Request) -> dict[str, Any]:
    return dict(json.loads(r.content))


# ---------------------------------------------------------------------------- ADF / parsing


def test_adf_round_trip_keeps_marker_and_structure() -> None:
    text = "First line\nsecond line\n\nPara two\n```\ncode()\n```\n---\nRef: aiep-ref:1234"
    doc = text_to_adf(text)
    assert doc["type"] == "doc"
    assert [n["type"] for n in doc["content"]] == ["paragraph", "paragraph", "codeBlock", "paragraph"]
    assert doc["content"][0]["content"][1] == {"type": "hardBreak"}
    back = adf_to_text(doc)
    assert "aiep-ref:1234" in back
    assert "First line\nsecond line" in back
    assert "code()" in back
    assert text_to_adf("") == {"type": "doc", "version": 1, "content": []}


def test_adf_to_text_accepts_plain_strings_and_none() -> None:
    assert adf_to_text("wiki *markup*") == "wiki *markup*"
    assert adf_to_text(None) == ""


def test_parse_issue() -> None:
    i = parse_issue(issue_json(parent=10001, itype="Subtask", subtask=True))
    assert (i.id, i.key, i.type_name, i.subtask, i.parent_id) == (10007, "AIEP-7", "Subtask", True, 10001)
    assert (i.status_name, i.priority_name, i.labels) == ("To Do", "Medium", ("aiep-demo",))
    assert "aiep-ref:abc" in i.description
    assert i.updated_at == datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
    no_prio = issue_json()
    no_prio["fields"]["priority"] = None
    assert parse_issue(no_prio).priority_name == ""
    assert parse_issue(issue_json()).parent_id is None


# ------------------------------------------------------------------------------------------------- requests


async def test_basic_auth_and_check() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/rest/api/3/myself":
            return httpx.Response(200, json={"accountId": "x"})
        return httpx.Response(200, json=PROJECT)

    c, rec = client(handler)
    info = await c.check()
    assert info["project"] == "AIEP"
    assert "Subtask" in info["issue_types"]  # type: ignore[operator]
    assert rec.requests[0].headers["authorization"].startswith("Basic ")  # email:token
    await c.aclose()


def creating_handler(fields: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/rest/api/3/project/AIEP":
            return httpx.Response(200, json=PROJECT)
        if "/issue/createmeta/" in r.url.path:
            return httpx.Response(200, json=fields)
        if r.method == "POST" and r.url.path == "/rest/api/3/issue":
            return httpx.Response(201, json={"id": "10007", "key": "AIEP-7"})
        if r.method == "GET" and r.url.path == "/rest/api/3/issue/10007":
            return httpx.Response(200, json=issue_json(parent=10001))
        return httpx.Response(500)

    return handler


async def test_create_issue_payload() -> None:
    c, rec = client(creating_handler(FIELDS_WITH_PRIORITY))
    issue = await c.create_issue(
        IssueDraft("Login page", "Story", ("aiep-demo",), "d", "High", parent_id=10001)
    )
    create = next(r for r in rec.requests if r.method == "POST")
    f = body(create)["fields"]
    assert f["project"] == {"key": "AIEP"}
    assert f["issuetype"] == {"id": "2"}
    assert f["labels"] == ["aiep-demo"]
    assert f["priority"] == {"name": "High"}
    assert f["parent"] == {"id": "10001"}
    assert f["description"]["type"] == "doc"
    assert (issue.id, issue.key) == (10007, "AIEP-7")
    # metadata is cached
    await c.create_issue(IssueDraft("x", "Story", ("aiep-demo",)))
    assert sum(r.url.path == "/rest/api/3/project/AIEP" for r in rec.requests) == 1


async def test_subtask_type_unknown_type_fallback_and_priority_off_screen() -> None:
    c, rec = client(creating_handler(FIELDS_NO_PRIORITY))
    await c.create_issue(IssueDraft("s", SUBTASK_TYPE, ("aiep-demo",), priority_name="High", parent_id=10001))
    await c.create_issue(IssueDraft("b", "Bug", ("aiep-demo",)))  # no Bug type in this project
    creates = [body(r)["fields"] for r in rec.requests if r.method == "POST"]
    assert creates[0]["issuetype"] == {"id": "4"}
    assert "priority" not in creates[0]  # not on the create screen: Jira would reject the whole request
    assert creates[1]["issuetype"] == {"id": "3"}


async def test_update_issue_sends_only_given_fields() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.method == "PUT":
            return httpx.Response(204)
        return httpx.Response(200, json=issue_json())

    c, rec = client(handler)
    await c.update_issue(10007, IssuePatch(summary="New", parent_id=10002))
    put = next(r for r in rec.requests if r.method == "PUT")
    assert put.url.path == "/rest/api/3/issue/10007"
    assert body(put) == {"fields": {"summary": "New", "parent": {"id": "10002"}}}


async def test_transition_picks_first_reachable_status() -> None:
    state = {"status": "To Do"}

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/transitions") and r.method == "GET":
            return httpx.Response(
                200,
                json={
                    "transitions": [
                        {"id": "21", "name": "Start", "to": {"name": "In Progress"}},
                        {"id": "31", "name": "Finish", "to": {"name": "Done"}},
                    ]
                },
            )
        if r.url.path.endswith("/transitions") and r.method == "POST":
            state["status"] = "In Progress"
            return httpx.Response(204)
        return httpx.Response(200, json=issue_json(status=state["status"]))

    c, rec = client(handler)
    issue = await c.transition_issue(10007, ["In Review", "In Progress"])
    post = next(r for r in rec.requests if r.method == "POST")
    assert body(post) == {"transition": {"id": "21"}}
    assert issue.status_name == "In Progress"
    # already there: no transition call
    n = len(rec.requests)
    await c.transition_issue(10007, ["in progress"])
    assert all(r.method == "GET" for r in rec.requests[n:])


async def test_unreachable_status_is_validation_error() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/transitions"):
            return httpx.Response(200, json={"transitions": [{"id": "31", "to": {"name": "Done"}}]})
        return httpx.Response(200, json=issue_json())

    c, _ = client(handler)
    with pytest.raises(TrackerValidation, match="No transition"):
        await c.transition_issue(10007, ["Blocked"])


async def test_create_link_is_idempotent_and_reads_back_id() -> None:
    links: list[dict[str, Any]] = []

    def handler(r: httpx.Request) -> httpx.Response:
        if r.method == "POST" and r.url.path == "/rest/api/3/issueLink":
            links.append({"id": "900", "type": {"name": "Blocks"}, "outwardIssue": {"id": "10002"}})
            return httpx.Response(201)
        return httpx.Response(200, json={"id": "10001", "fields": {"issuelinks": links}})

    c, rec = client(handler)
    assert await c.create_link(10001, 10002) == 900
    post = next(r for r in rec.requests if r.method == "POST")
    assert body(post) == {
        "type": {"name": "Blocks"},
        "inwardIssue": {"id": "10001"},
        "outwardIssue": {"id": "10002"},
    }
    assert await c.create_link(10001, 10002) == 900
    assert sum(r.method == "POST" for r in rec.requests) == 1


async def test_list_issues_uses_label_jql_relative_time_and_token_pages() -> None:
    pages = [
        {"issues": [issue_json(10001), issue_json(10002)], "nextPageToken": "p2", "isLast": False},
        {"issues": [issue_json(10003)], "isLast": True},
    ]
    c, rec = client(lambda r: httpx.Response(200, json=pages.pop(0)))
    issues = await c.list_issues("aiep-demo", datetime.now(UTC) - timedelta(minutes=10))
    assert [i.id for i in issues] == [10001, 10002, 10003]
    first, second = body(rec.requests[0]), body(rec.requests[1])
    assert rec.requests[0].url.path == "/rest/api/3/search/jql"
    assert 'project = "AIEP" AND labels = "aiep-demo"' in first["jql"]
    assert 'updated >= "-12m"' in first["jql"]  # rounded up, plus a minute of clock-skew margin
    assert "nextPageToken" not in first
    assert second["nextPageToken"] == "p2"


async def test_find_by_marker_confirms_exact_marker() -> None:
    other = issue_json(10009, description=text_to_adf("no marker here"))
    c, _ = client(lambda r: httpx.Response(200, json={"issues": [other, issue_json(10007)], "isLast": True}))
    found = await c.find_issue_by_marker("aiep-demo", "aiep-ref:abc")
    assert found is not None
    assert found.id == 10007
    assert await c.find_issue_by_marker("aiep-demo", "aiep-ref:zzz") is None


@pytest.mark.parametrize(
    ("code", "exc", "retryable"),
    [(404, TrackerNotFound, False), (400, TrackerValidation, False), (401, TrackerError, False)],
)
async def test_error_mapping(code: int, exc: type[TrackerError], retryable: bool) -> None:
    c, _ = client(
        lambda r: httpx.Response(code, json={"errorMessages": ["boom"], "errors": {"summary": "bad"}})
    )
    with pytest.raises(exc) as ei:
        await c.get_issue(10007)
    assert "boom" in str(ei.value)
    assert ei.value.retryable is retryable


async def test_retries_503_and_429_then_succeeds() -> None:
    responses = [
        httpx.Response(503),
        httpx.Response(429, headers={"Retry-After": "0"}),
        httpx.Response(200, json=issue_json()),
    ]
    c, rec = client(lambda r: responses.pop(0))
    assert (await c.get_issue(10007)).id == 10007
    assert len(rec.requests) == 3


async def test_gives_up_after_max_attempts_as_retryable() -> None:
    c, rec = client(lambda r: httpx.Response(503))
    with pytest.raises(TrackerError) as ei:
        await c.get_issue(10007)
    assert ei.value.retryable
    assert len(rec.requests) == 4


async def test_transport_errors_are_retryable() -> None:
    def boom(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    c, _ = client(boom)
    with pytest.raises(TrackerError) as ei:
        await c.get_issue(10007)
    assert ei.value.retryable
