"""OpenProject API v3 (HAL+JSON) adapter for the ProjectTracker port.

Auth: API key of a dedicated bot user, sent as HTTP basic auth `apikey:<token>`.
Retries: 429/502/503/504 and transport errors, exponential backoff with jitter, honours Retry-After.
"""

from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime
from typing import Any

import httpx
import structlog

from app.integrations.openproject.port import (
    RemoteProject,
    RemoteWorkPackage,
    TrackerConflict,
    TrackerError,
    TrackerNotFound,
    TrackerValidation,
    WorkPackageDraft,
    WorkPackagePatch,
)

log = structlog.get_logger(__name__)
API = "/api/v3"
RETRYABLE_STATUS = {429, 502, 503, 504}
PAGE_SIZE = 200


def _id_from_href(href: str | None) -> int | None:
    if not href:
        return None
    tail = href.rstrip("/").rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else None


def parse_work_package(body: dict[str, Any]) -> RemoteWorkPackage:
    links = body.get("_links", {})

    def title(name: str) -> str:
        return str((links.get(name) or {}).get("title") or "")

    desc = body.get("description") or {}
    return RemoteWorkPackage(
        id=int(body["id"]),
        project_id=_id_from_href((links.get("project") or {}).get("href")) or 0,
        lock_version=int(body.get("lockVersion", 0)),
        subject=str(body.get("subject", "")),
        type_name=title("type"),
        status_name=title("status"),
        priority_name=title("priority"),
        parent_id=_id_from_href((links.get("parent") or {}).get("href")),
        updated_at=datetime.fromisoformat(str(body["updatedAt"]).replace("Z", "+00:00")),
        description=str(desc.get("raw") or "") if isinstance(desc, dict) else "",
    )


class OpenProjectClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 20.0,
        max_attempts: int = 4,
        transport: httpx.AsyncBaseTransport | None = None,
        backoff_base: float = 0.5,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            auth=("apikey", api_key),
            timeout=timeout,
            headers={"Accept": "application/hal+json", "Content-Type": "application/json"},
            transport=transport,
        )
        self._max_attempts = max_attempts
        self._backoff = backoff_base
        self._lookup: dict[str, dict[str, int]] = {}  # kind -> lowercased name -> id
        self._project_types: dict[int, dict[str, int]] = {}

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ HTTP core

    async def _request(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                resp = await self._http.request(method, path, **kw)
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt == self._max_attempts:
                    break
                await self._sleep(attempt, None)
                continue
            if resp.status_code in RETRYABLE_STATUS and attempt < self._max_attempts:
                await self._sleep(attempt, resp.headers.get("Retry-After"))
                continue
            return self._handle(resp, method, path)
        raise TrackerError(f"OpenProject unreachable: {type(last_exc).__name__}", retryable=True)

    async def _sleep(self, attempt: int, retry_after: str | None) -> None:
        delay = self._backoff * 2 ** (attempt - 1) * (1 + random.random() * 0.25)  # noqa: S311
        if retry_after and retry_after.isdigit():
            delay = max(delay, min(float(retry_after), 60.0))
        await asyncio.sleep(delay)

    @staticmethod
    def _handle(resp: httpx.Response, method: str, path: str) -> dict[str, Any]:
        if resp.is_success:
            return resp.json() if resp.content else {}
        try:
            err = resp.json()
            message = str(err.get("message") or err)
        except (json.JSONDecodeError, ValueError):
            message = resp.text[:300]
        status = resp.status_code
        log.warning("openproject_error", method=method, path=path, status=status, message=message[:300])
        if status == 404:
            raise TrackerNotFound(message, status=status)
        if status == 409:
            raise TrackerConflict(message, status=status)
        if status in (400, 422):
            raise TrackerValidation(message, status=status)
        raise TrackerError(message, status=status, retryable=status in RETRYABLE_STATUS)

    # ------------------------------------------------------------------ lookups

    async def _ids(self, kind: str, path: str) -> dict[str, int]:
        if kind not in self._lookup:
            body = await self._request("GET", path, params={"pageSize": PAGE_SIZE})
            self._lookup[kind] = {
                str(e["name"]).lower(): int(e["id"]) for e in body.get("_embedded", {}).get("elements", [])
            }
        return self._lookup[kind]

    async def _id_for(self, kind: str, path: str, name: str) -> int:
        ids = await self._ids(kind, path)
        if name.lower() not in ids:
            raise TrackerValidation(f"OpenProject has no {kind} named {name!r}; known: {sorted(ids)}")
        return ids[name.lower()]

    async def _type_id(self, project_id: int, name: str) -> int:
        if project_id not in self._project_types:
            body = await self._request("GET", f"{API}/projects/{project_id}/types")
            self._project_types[project_id] = {
                str(e["name"]).lower(): int(e["id"]) for e in body.get("_embedded", {}).get("elements", [])
            }
        types = self._project_types[project_id]
        if name.lower() in types:
            return types[name.lower()]
        if "task" in types:  # type not enabled in this project: degrade to Task rather than fail the sync
            log.warning("openproject_type_fallback", wanted=name, project_id=project_id)
            return types["task"]
        raise TrackerValidation(f"Type {name!r} not enabled in OpenProject project {project_id}")

    # ------------------------------------------------------------------ projects

    async def find_project(self, identifier: str) -> RemoteProject | None:
        try:
            body = await self._request("GET", f"{API}/projects/{identifier}")
        except TrackerNotFound:
            return None
        return RemoteProject(id=int(body["id"]), identifier=str(body["identifier"]), name=str(body["name"]))

    async def create_project(self, *, identifier: str, name: str, description: str) -> RemoteProject:
        body = await self._request(
            "POST",
            f"{API}/projects",
            json={"name": name, "identifier": identifier, "description": {"raw": description}},
        )
        return RemoteProject(id=int(body["id"]), identifier=str(body["identifier"]), name=str(body["name"]))

    # ------------------------------------------------------------------ work packages

    def _filters(self, *items: dict[str, Any]) -> str:
        return json.dumps(list(items))

    async def find_work_package_by_marker(self, project_id: int, marker: str) -> RemoteWorkPackage | None:
        filters = self._filters(
            {"status": {"operator": "*", "values": []}},
            {"search": {"operator": "**", "values": [marker]}},
        )
        body = await self._request(
            "GET", f"{API}/projects/{project_id}/work_packages", params={"filters": filters, "pageSize": 10}
        )
        for el in body.get("_embedded", {}).get("elements", []):
            wp = parse_work_package(el)
            if marker in wp.description:  # full-text search is fuzzy; confirm exact marker
                return wp
        # Search can lag (e.g. right after an OpenProject restart). This path only runs when a create may have
        # been lost, so a full scan of the project is affordable and removes the duplicate risk.
        for wp in await self.list_work_packages(project_id):
            if marker in wp.description:
                return wp
        return None

    async def create_work_package(self, project_id: int, draft: WorkPackageDraft) -> RemoteWorkPackage:
        links: dict[str, Any] = {
            "type": {"href": f"{API}/types/{await self._type_id(project_id, draft.type_name)}"},
        }
        if draft.priority_name:
            pid = await self._id_for("priorities", f"{API}/priorities", draft.priority_name)
            links["priority"] = {"href": f"{API}/priorities/{pid}"}
        if draft.parent_id:
            links["parent"] = {"href": f"{API}/work_packages/{draft.parent_id}"}
        body = await self._request(
            "POST",
            f"{API}/projects/{project_id}/work_packages",
            json={
                "subject": draft.subject,
                "description": {"format": "markdown", "raw": draft.description},
                "_links": links,
            },
        )
        return parse_work_package(body)

    async def get_work_package(self, wp_id: int) -> RemoteWorkPackage:
        return parse_work_package(await self._request("GET", f"{API}/work_packages/{wp_id}"))

    async def update_work_package(
        self, wp_id: int, lock_version: int, patch: WorkPackagePatch
    ) -> RemoteWorkPackage:
        payload: dict[str, Any] = {"lockVersion": lock_version, **patch.extra}
        links: dict[str, Any] = {}
        if patch.subject is not None:
            payload["subject"] = patch.subject
        if patch.description is not None:
            payload["description"] = {"format": "markdown", "raw": patch.description}
        if patch.status_name is not None:
            sid = await self._id_for("statuses", f"{API}/statuses", patch.status_name)
            links["status"] = {"href": f"{API}/statuses/{sid}"}
        if patch.priority_name is not None:
            pid = await self._id_for("priorities", f"{API}/priorities", patch.priority_name)
            links["priority"] = {"href": f"{API}/priorities/{pid}"}
        if patch.clear_parent:
            links["parent"] = {"href": None}
        elif patch.parent_id is not None:
            links["parent"] = {"href": f"{API}/work_packages/{patch.parent_id}"}
        if links:
            payload["_links"] = links
        return parse_work_package(await self._request("PATCH", f"{API}/work_packages/{wp_id}", json=payload))

    async def create_relation(self, from_id: int, to_id: int, relation_type: str) -> int:
        body = await self._request(
            "POST",
            f"{API}/work_packages/{from_id}/relations",
            json={"type": relation_type, "_links": {"to": {"href": f"{API}/work_packages/{to_id}"}}},
        )
        return int(body["id"])

    async def list_work_packages(
        self, project_id: int, updated_since: datetime | None = None
    ) -> list[RemoteWorkPackage]:
        filters: list[dict[str, Any]] = [{"status": {"operator": "*", "values": []}}]
        if updated_since:
            filters.append({"updatedAt": {"operator": "<>d", "values": [updated_since.isoformat(), ""]}})
        out: list[RemoteWorkPackage] = []
        offset = 1
        while True:
            body = await self._request(
                "GET",
                f"{API}/projects/{project_id}/work_packages",
                params={
                    "filters": json.dumps(filters),
                    "pageSize": PAGE_SIZE,
                    "offset": offset,
                    "sortBy": json.dumps([["id", "asc"]]),
                },
            )
            elements = body.get("_embedded", {}).get("elements", [])
            out.extend(parse_work_package(e) for e in elements)
            if len(out) >= int(body.get("total", 0)) or not elements:
                return out
            offset += 1
