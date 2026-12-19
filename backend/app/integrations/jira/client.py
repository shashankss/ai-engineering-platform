"""Jira Cloud REST API v3 adapter for the IssueTracker port.

Auth: a bot account's email + classic API token, sent as HTTP basic auth (id.atlassian.com -> Security ->
API tokens). Descriptions are Atlassian Document Format (ADF) on the wire; the platform keeps plain text.
Search uses the enhanced JQL endpoint (`/rest/api/3/search/jql`, token pagination).
Retries: 429/502/503/504 and transport errors, exponential backoff with jitter, honours Retry-After.
"""

from __future__ import annotations

import asyncio
import json
import math
import random
import re
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog

from app.integrations.jira.port import (
    IssueDraft,
    IssuePatch,
    RemoteIssue,
    TrackerError,
    TrackerNotFound,
    TrackerValidation,
)

log = structlog.get_logger(__name__)
API = "/rest/api/3"
RETRYABLE_STATUS = {429, 502, 503, 504}
PAGE_SIZE = 100
FIELDS = ["summary", "issuetype", "status", "priority", "parent", "labels", "description", "updated"]
# Draft type name meaning "the project's sub-task type" (called Subtask or Sub-task depending on the project).
SUBTASK_TYPE = "@subtask"
BLOCKS_LINK = "Blocks"


# ---------------------------------------------------------------------------------------------------- ADF


def text_to_adf(text: str) -> dict[str, Any]:
    """Plain/markdown-ish text -> ADF: blank-line separated paragraphs, single newlines as hard breaks,
    ``` fences as code blocks. Formatting is not interpreted (the text stays readable as written)."""
    content: list[dict[str, Any]] = []
    para: list[str] = []
    code: list[str] | None = None

    def flush_para() -> None:
        if not para:
            return
        nodes: list[dict[str, Any]] = []
        for i, line in enumerate(para):
            if i:
                nodes.append({"type": "hardBreak"})
            if line:
                nodes.append({"type": "text", "text": line})
        content.append({"type": "paragraph", "content": nodes})
        para.clear()

    for line in (text or "").splitlines():
        if line.strip().startswith("```"):
            if code is None:
                flush_para()
                code = []
            else:
                block: dict[str, Any] = {"type": "codeBlock"}
                if code:
                    block["content"] = [{"type": "text", "text": "\n".join(code)}]
                content.append(block)
                code = None
            continue
        if code is not None:
            code.append(line)
        elif line.strip():
            para.append(line.rstrip())
        else:
            flush_para()
    if code is not None:  # unterminated fence: keep the text
        para.extend(["```", *code])
    flush_para()
    return {"type": "doc", "version": 1, "content": content}


_BLOCKS = {"paragraph", "heading", "codeBlock", "blockquote", "listItem", "rule", "panel", "tableRow"}


def adf_to_text(node: Any) -> str:
    """ADF (or a plain string, as some webhook payloads carry) -> plain text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_to_text(n) for n in node)
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return str(node.get("text", ""))
    if kind == "hardBreak":
        return "\n"
    if kind in ("mention", "emoji"):
        return str((node.get("attrs") or {}).get("text", ""))
    if kind == "inlineCard":
        return str((node.get("attrs") or {}).get("url", ""))
    inner = adf_to_text(node.get("content") or [])
    if kind == "codeBlock":
        return f"```\n{inner}\n```\n\n"
    if kind in _BLOCKS:
        return inner.rstrip("\n") + "\n\n"
    if kind == "doc":
        return inner.strip("\n")
    return inner


# ------------------------------------------------------------------------------------------------- parsing

_TZ_RE = re.compile(r"([+-]\d{2})(\d{2})$")


def _parse_time(value: object) -> datetime:
    if not value:
        return datetime.now(UTC)
    text = _TZ_RE.sub(r"\1:\2", str(value).replace("Z", "+00:00"))
    return datetime.fromisoformat(text)


def _name(obj: object) -> str:
    return str(obj.get("name") or "") if isinstance(obj, dict) else ""


def parse_issue(body: dict[str, Any]) -> RemoteIssue:
    f = body.get("fields") or {}
    issuetype = f.get("issuetype") or {}
    parent = f.get("parent") or {}
    return RemoteIssue(
        id=int(body["id"]),
        key=str(body.get("key") or ""),
        summary=str(f.get("summary") or ""),
        type_name=_name(issuetype),
        status_name=_name(f.get("status")),
        priority_name=_name(f.get("priority")),
        parent_id=int(parent["id"]) if parent.get("id") else None,
        updated_at=_parse_time(f.get("updated")),
        labels=tuple(str(x) for x in (f.get("labels") or [])),
        description=adf_to_text(f.get("description")),
        subtask=bool(issuetype.get("subtask")),
    )


def _jql_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


# -------------------------------------------------------------------------------------------------- client


class JiraClient:
    def __init__(
        self,
        base_url: str,
        email: str,
        api_token: str,
        project_key: str,
        *,
        link_type: str = BLOCKS_LINK,
        timeout: float = 20.0,
        max_attempts: int = 4,
        transport: httpx.AsyncBaseTransport | None = None,
        backoff_base: float = 0.5,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            auth=(email, api_token),
            timeout=timeout,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            transport=transport,
        )
        self.project_key = project_key
        self.link_type = link_type
        self._max_attempts = max_attempts
        self._backoff = backoff_base
        self._types: dict[str, dict[str, Any]] | None = None  # lowercased name -> issue type
        self._type_fields: dict[str, set[str]] = {}  # issue type id -> field ids on its create screen

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ HTTP core

    async def _request(self, method: str, path: str, **kw: Any) -> Any:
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
        raise TrackerError(f"Jira unreachable: {type(last_exc).__name__}", retryable=True)

    async def _sleep(self, attempt: int, retry_after: str | None) -> None:
        delay = self._backoff * 2 ** (attempt - 1) * (1 + random.random() * 0.25)  # noqa: S311
        if retry_after and retry_after.isdigit():
            delay = max(delay, min(float(retry_after), 60.0))
        await asyncio.sleep(delay)

    @staticmethod
    def _handle(resp: httpx.Response, method: str, path: str) -> Any:
        if resp.is_success:
            return resp.json() if resp.content else {}
        try:
            err = resp.json()
            parts = [str(m) for m in err.get("errorMessages") or []]
            parts += [f"{k}: {v}" for k, v in (err.get("errors") or {}).items()]
            message = "; ".join(parts) or str(err)
        except (json.JSONDecodeError, ValueError, AttributeError):
            message = resp.text[:300]
        status = resp.status_code
        log.warning("jira_error", method=method, path=path, status=status, message=message[:300])
        if status == 404:
            raise TrackerNotFound(message, status=status)
        if status in (400, 409, 422):
            raise TrackerValidation(message, status=status)
        if status in (401, 403):
            raise TrackerError(
                f"Jira refused the credentials or permission ({status}): {message}", status=status
            )
        raise TrackerError(message, status=status, retryable=status in RETRYABLE_STATUS)

    # ------------------------------------------------------------------ project metadata

    async def _issue_types(self) -> dict[str, dict[str, Any]]:
        if self._types is None:
            body = await self._request("GET", f"{API}/project/{self.project_key}")
            self._types = {str(t["name"]).lower(): t for t in body.get("issueTypes") or []}
        return self._types

    async def _type_for(self, name: str) -> dict[str, Any]:
        types = await self._issue_types()
        if name == SUBTASK_TYPE:
            sub = next((t for t in types.values() if t.get("subtask")), None)
            if sub is None:
                raise TrackerValidation(f"Jira project {self.project_key} has no sub-task issue type")
            return sub
        if name.lower() in types and not types[name.lower()].get("subtask"):
            return types[name.lower()]
        if (
            "task" in types
        ):  # e.g. no Story/Bug type in this project: degrade to Task rather than fail the sync
            log.warning("jira_type_fallback", wanted=name, project=self.project_key)
            return types["task"]
        raise TrackerValidation(
            f"Jira project {self.project_key} has no issue type {name!r}; known: {sorted(types)}"
        )

    async def _fields_for(self, type_id: str) -> set[str]:
        if type_id not in self._type_fields:
            body = await self._request(
                "GET",
                f"{API}/issue/createmeta/{self.project_key}/issuetypes/{type_id}",
                params={"maxResults": 200},
            )
            items = body.get("fields") or body.get("results") or []
            self._type_fields[type_id] = {str(x.get("fieldId") or x.get("key")) for x in items}
        return self._type_fields[type_id]

    async def check(self) -> dict[str, object]:
        await self._request("GET", f"{API}/myself")
        body = await self._request("GET", f"{API}/project/{self.project_key}")
        self._types = {str(t["name"]).lower(): t for t in body.get("issueTypes") or []}
        return {
            "project": body.get("key"),
            "name": body.get("name"),
            "style": body.get("style"),  # classic (company-managed) or next-gen (team-managed)
            "issue_types": sorted(str(t["name"]) for t in self._types.values()),
        }

    # ------------------------------------------------------------------ issues

    async def get_issue(self, issue_id: int) -> RemoteIssue:
        body = await self._request("GET", f"{API}/issue/{issue_id}", params={"fields": ",".join(FIELDS)})
        return parse_issue(body)

    async def create_issue(self, draft: IssueDraft) -> RemoteIssue:
        itype = await self._type_for(draft.type_name)
        allowed = await self._fields_for(str(itype["id"]))
        fields: dict[str, Any] = {
            "project": {"key": self.project_key},
            "issuetype": {"id": str(itype["id"])},
            "summary": draft.summary[:255],
            "description": text_to_adf(draft.description),
            "labels": list(draft.labels),
        }
        if draft.priority_name and "priority" in allowed:
            fields["priority"] = {"name": draft.priority_name}
        if draft.parent_id is not None:
            fields["parent"] = {"id": str(draft.parent_id)}
        body = await self._request("POST", f"{API}/issue", json={"fields": fields})
        return await self.get_issue(int(body["id"]))

    async def update_issue(self, issue_id: int, patch: IssuePatch) -> RemoteIssue:
        fields: dict[str, Any] = {}
        if patch.summary is not None:
            fields["summary"] = patch.summary[:255]
        if patch.description is not None:
            fields["description"] = text_to_adf(patch.description)
        if patch.labels is not None:
            fields["labels"] = list(patch.labels)
        if patch.parent_id is not None:
            fields["parent"] = {"id": str(patch.parent_id)}
        if patch.priority_name is not None:
            current = await self.get_issue(issue_id)
            itype = (await self._issue_types()).get(current.type_name.lower())
            if itype is None or "priority" in await self._fields_for(str(itype["id"])):
                fields["priority"] = {"name": patch.priority_name}
        if fields:
            await self._request("PUT", f"{API}/issue/{issue_id}", json={"fields": fields})
        return await self.get_issue(issue_id)

    async def transition_issue(self, issue_id: int, status_names: list[str]) -> RemoteIssue:
        issue = await self.get_issue(issue_id)
        wanted = [n.lower() for n in status_names]
        if issue.status_name.lower() in wanted:
            return issue
        body = await self._request("GET", f"{API}/issue/{issue_id}/transitions")
        by_target = {_name(t.get("to")).lower(): t for t in body.get("transitions") or []}
        for name in wanted:
            if name in by_target:
                await self._request(
                    "POST",
                    f"{API}/issue/{issue_id}/transitions",
                    json={"transition": {"id": str(by_target[name]["id"])}},
                )
                return await self.get_issue(issue_id)
        raise TrackerValidation(
            f"No transition from {issue.status_name!r} to any of {status_names} for {issue.key}; "
            f"available: {sorted(_name(t.get('to')) for t in body.get('transitions') or [])}"
        )

    async def _find_link(self, blocker_id: int, blocked_id: int) -> int | None:
        body = await self._request("GET", f"{API}/issue/{blocker_id}", params={"fields": "issuelinks"})
        for link in (body.get("fields") or {}).get("issuelinks") or []:
            if _name(link.get("type")).lower() != self.link_type.lower():
                continue
            # Seen from the blocker, "blocks <issue>" is the link's outward side.
            if str((link.get("outwardIssue") or {}).get("id")) == str(blocked_id):
                return int(link["id"])
        return None

    async def create_link(self, blocker_id: int, blocked_id: int) -> int:
        existing = await self._find_link(blocker_id, blocked_id)
        if existing is not None:
            return existing
        # The inward issue is the link's source: "<inwardIssue> blocks <outwardIssue>".
        await self._request(
            "POST",
            f"{API}/issueLink",
            json={
                "type": {"name": self.link_type},
                "inwardIssue": {"id": str(blocker_id)},
                "outwardIssue": {"id": str(blocked_id)},
            },
        )
        found = await self._find_link(blocker_id, blocked_id)  # Jira answers 201 with no body
        if found is None:
            raise TrackerError(
                f"Jira link {blocker_id} -> {blocked_id} created but not found", retryable=True
            )
        return found

    async def search(self, jql: str) -> list[RemoteIssue]:
        out: list[RemoteIssue] = []
        token: str | None = None
        while True:
            payload: dict[str, Any] = {"jql": jql, "fields": FIELDS, "maxResults": PAGE_SIZE}
            if token:
                payload["nextPageToken"] = token
            body = await self._request("POST", f"{API}/search/jql", json=payload)
            out.extend(parse_issue(i) for i in body.get("issues") or [])
            token = body.get("nextPageToken")
            if body.get("isLast", True) or not token:
                return out

    def _label_jql(self, label: str) -> str:
        return f"project = {_jql_str(self.project_key)} AND labels = {_jql_str(label)}"

    async def list_issues(self, label: str, updated_since: datetime | None = None) -> list[RemoteIssue]:
        jql = self._label_jql(label)
        if updated_since is not None:
            # Relative minutes: JQL absolute dates are read in the bot user's time zone, minutes ago are not.
            since = updated_since if updated_since.tzinfo else updated_since.replace(tzinfo=UTC)
            minutes = max(1, math.ceil((datetime.now(UTC) - since).total_seconds() / 60) + 1)
            jql += f' AND updated >= "-{minutes}m"'
        return await self.search(jql + " ORDER BY id ASC")

    async def find_issue_by_marker(self, label: str, marker: str) -> RemoteIssue | None:
        # Only runs when a create may have been lost. Scanning the project's issues is affordable and exact
        # (JQL text search tokenises the marker and is fuzzy).
        for issue in await self.list_issues(label):
            if marker in issue.description:
                return issue
        return None
