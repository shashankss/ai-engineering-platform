"""OpenProjectClient against recorded-shape HAL+JSON responses (httpx.MockTransport)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.integrations.openproject.client import OpenProjectClient, parse_work_package
from app.integrations.openproject.port import (
    TrackerConflict,
    TrackerError,
    TrackerValidation,
    WorkPackageDraft,
    WorkPackagePatch,
)


def wp_json(wp_id: int = 7, lock: int = 3, status: str = "New", parent: int | None = None) -> dict[str, Any]:
    return {
        "_type": "WorkPackage",
        "id": wp_id,
        "lockVersion": lock,
        "subject": "Login page",
        "description": {"format": "markdown", "raw": "Body\n\naiep-ref:abc", "html": "<p>Body</p>"},
        "updatedAt": "2026-12-18T10:00:00Z",
        "_links": {
            "self": {"href": f"/api/v3/work_packages/{wp_id}", "title": "Login page"},
            "project": {"href": "/api/v3/projects/5", "title": "Demo"},
            "type": {"href": "/api/v3/types/1", "title": "Task"},
            "status": {"href": "/api/v3/statuses/1", "title": status},
            "priority": {"href": "/api/v3/priorities/8", "title": "Normal"},
            "parent": {"href": f"/api/v3/work_packages/{parent}" if parent else None, "title": None},
        },
    }


def collection(elements: list[dict[str, Any]], total: int | None = None) -> dict[str, Any]:
    return {
        "_type": "Collection",
        "total": total if total is not None else len(elements),
        "count": len(elements),
        "_embedded": {"elements": elements},
    }


STATUSES = collection(
    [{"id": 1, "name": "New"}, {"id": 7, "name": "In progress"}, {"id": 12, "name": "Closed"}]
)
PRIORITIES = collection([{"id": 7, "name": "Low"}, {"id": 8, "name": "Normal"}, {"id": 9, "name": "High"}])
TYPES = collection([{"id": 1, "name": "Task"}, {"id": 5, "name": "Epic"}, {"id": 6, "name": "User story"}])


class Recorder:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)


def client(handler: Callable[[httpx.Request], httpx.Response]) -> tuple[OpenProjectClient, Recorder]:
    rec = Recorder(handler)
    return OpenProjectClient("http://op.test", "k3y", transport=httpx.MockTransport(rec), backoff_base=0), rec


def test_parse_work_package() -> None:
    wp = parse_work_package(wp_json(parent=3))
    assert (wp.id, wp.project_id, wp.lock_version, wp.status_name, wp.type_name) == (7, 5, 3, "New", "Task")
    assert wp.parent_id == 3
    assert "aiep-ref:abc" in wp.description
    assert parse_work_package(wp_json()).parent_id is None


async def test_auth_and_find_project_404_is_none() -> None:
    c, rec = client(lambda r: httpx.Response(404, json={"message": "not found"}))
    assert await c.find_project("aiep-x") is None
    assert rec.requests[0].headers["authorization"].startswith("Basic ")  # apikey:<token>
    await c.aclose()


async def test_create_work_package_resolves_type_priority_parent() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/api/v3/projects/5/types":
            return httpx.Response(200, json=TYPES)
        if r.url.path == "/api/v3/priorities":
            return httpx.Response(200, json=PRIORITIES)
        if r.method == "POST" and r.url.path == "/api/v3/projects/5/work_packages":
            return httpx.Response(201, json=wp_json(parent=3))
        return httpx.Response(500)

    c, rec = client(handler)
    wp = await c.create_work_package(
        5, WorkPackageDraft("Login page", "User story", "d", "High", parent_id=3)
    )
    body = json.loads(rec.requests[-1].content)
    assert body["_links"]["type"]["href"] == "/api/v3/types/6"
    assert body["_links"]["priority"]["href"] == "/api/v3/priorities/9"
    assert body["_links"]["parent"]["href"] == "/api/v3/work_packages/3"
    assert body["description"] == {"format": "markdown", "raw": "d"}
    assert wp.id == 7
    # lookups are cached
    await c.create_work_package(5, WorkPackageDraft("x", "Task", priority_name="Low"))
    assert sum(r.url.path == "/api/v3/priorities" for r in rec.requests) == 1


async def test_unknown_type_falls_back_to_task() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/types"):
            return httpx.Response(200, json=TYPES)
        return httpx.Response(201, json=wp_json())

    c, rec = client(handler)
    await c.create_work_package(5, WorkPackageDraft("x", "Bug"))
    assert json.loads(rec.requests[-1].content)["_links"]["type"]["href"] == "/api/v3/types/1"


async def test_update_sends_lock_version_and_status_link() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/api/v3/statuses":
            return httpx.Response(200, json=STATUSES)
        return httpx.Response(200, json=wp_json(lock=4, status="In progress"))

    c, rec = client(handler)
    wp = await c.update_work_package(7, 3, WorkPackagePatch(status_name="in progress", clear_parent=True))
    body = json.loads(rec.requests[-1].content)
    assert rec.requests[-1].method == "PATCH"
    assert body["lockVersion"] == 3
    assert body["_links"]["status"]["href"] == "/api/v3/statuses/7"
    assert body["_links"]["parent"] == {"href": None}
    assert wp.lock_version == 4


async def test_unknown_status_name_is_validation_error() -> None:
    c, _ = client(lambda r: httpx.Response(200, json=STATUSES))
    with pytest.raises(TrackerValidation, match="no statuses named"):
        await c.update_work_package(7, 1, WorkPackagePatch(status_name="Nonexistent"))


@pytest.mark.parametrize(("code", "exc"), [(409, TrackerConflict), (422, TrackerValidation)])
async def test_error_mapping(code: int, exc: type[Exception]) -> None:
    c, _ = client(lambda r: httpx.Response(code, json={"message": "boom"}))
    with pytest.raises(exc):
        await c.get_work_package(7)


async def test_retries_503_then_succeeds() -> None:
    responses = [
        httpx.Response(503),
        httpx.Response(429, headers={"Retry-After": "0"}),
        httpx.Response(200, json=wp_json()),
    ]
    c, rec = client(lambda r: responses.pop(0))
    assert (await c.get_work_package(7)).id == 7
    assert len(rec.requests) == 3


async def test_gives_up_after_max_attempts_as_retryable() -> None:
    c, rec = client(lambda r: httpx.Response(503))
    with pytest.raises(TrackerError) as ei:
        await c.get_work_package(7)
    assert ei.value.retryable
    assert len(rec.requests) == 4


async def test_transport_errors_are_retryable() -> None:
    def boom(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    c, _ = client(boom)
    with pytest.raises(TrackerError) as ei:
        await c.get_work_package(7)
    assert ei.value.retryable


async def test_list_work_packages_includes_closed_and_paginates() -> None:
    pages = {1: collection([wp_json(1), wp_json(2)], total=3), 2: collection([wp_json(3)], total=3)}

    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=pages[int(r.url.params["offset"])])

    c, rec = client(handler)
    wps = await c.list_work_packages(5)
    assert [w.id for w in wps] == [1, 2, 3]
    filters = json.loads(rec.requests[0].url.params["filters"])
    assert {"status": {"operator": "*", "values": []}} in filters  # default filter hides closed WPs


async def test_find_by_marker_confirms_exact_marker() -> None:
    other = wp_json(9)
    other["description"]["raw"] = "no marker here"
    c, rec = client(lambda r: httpx.Response(200, json=collection([other, wp_json(7)])))
    found = await c.find_work_package_by_marker(5, "aiep-ref:abc")
    assert found is not None
    assert found.id == 7
    filters = json.loads(rec.requests[0].url.params["filters"])
    assert {"search": {"operator": "**", "values": ["aiep-ref:abc"]}} in filters


async def test_find_by_marker_falls_back_to_scan_when_search_lags() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        filters = r.url.params["filters"]
        if '"search"' in filters:
            return httpx.Response(200, json=collection([]))  # search index not ready
        return httpx.Response(200, json=collection([wp_json(7)]))

    c, rec = client(handler)
    found = await c.find_work_package_by_marker(5, "aiep-ref:abc")
    assert found is not None
    assert found.id == 7
    assert len(rec.requests) == 2


async def test_relation_payload() -> None:
    c, rec = client(lambda r: httpx.Response(201, json={"id": 44, "type": "blocks"}))
    assert await c.create_relation(1, 2, "blocks") == 44
    body = json.loads(rec.requests[0].content)
    assert rec.requests[0].url.path == "/api/v3/work_packages/1/relations"
    assert body == {"type": "blocks", "_links": {"to": {"href": "/api/v3/work_packages/2"}}}
