"""Tool access for agents: a small port over the MCP gateway (official MCP SDK client, streamable HTTP).

The agent receives a `ToolAccess` (gateway URL + per-execution token) in its skill request and opens one MCP
session per skill call. Tool errors (policy denials, failures) come back as data the model can read, not as
exceptions, so the model can adapt; transport failures raise `ToolsUnavailable`.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2
from aiep_contracts.development import ToolAccess
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from aiep_agents.common.llm.port import ToolSpec


class ToolsUnavailable(Exception):
    """The MCP gateway could not be reached or the session failed (retryable)."""


@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    data: dict[str, Any]
    error: str | None = None

    def for_model(self, limit: int = 12_000) -> str:
        body = {"ok": True, **self.data} if self.ok else {"ok": False, "error": self.error}
        text = json.dumps(body, ensure_ascii=False, default=str)
        return text if len(text) <= limit else text[:limit] + '…"(truncated)"'


class ToolClient(Protocol):
    async def specs(self) -> list[ToolSpec]: ...

    async def call(self, name: str, args: dict[str, Any]) -> ToolOutcome: ...


ToolConnector = Callable[[ToolAccess], AbstractAsyncContextManager[ToolClient]]


class MCPToolClient:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def specs(self) -> list[ToolSpec]:
        tools = (await self._client.list_tools()).tools
        return [ToolSpec(t.name, t.description or "", dict(t.input_schema or {})) for t in tools]

    async def call(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        result = await self._client.call_tool(name, args)
        if result.is_error:
            text = " ".join(getattr(c, "text", "") for c in result.content).strip()
            return ToolOutcome(False, {}, text[:2000] or "tool error")
        data = dict(result.structured_content or {})
        if not data:
            text = " ".join(getattr(c, "text", "") for c in result.content)
            data = {"result": text[:20_000]}
        return ToolOutcome(True, data)


@asynccontextmanager
async def mcp_tools(access: ToolAccess, timeout: float = 900) -> AsyncIterator[ToolClient]:  # noqa: ASYNC109
    """Open an MCP session to the gateway, authenticated with the per-execution tool token."""
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {access.token}"}, timeout=timeout)
    try:
        async with http, Client(streamable_http_client(access.mcp_url, http_client=http)) as client:
            yield MCPToolClient(client)
    except (httpx2.HTTPError, OSError) as exc:
        raise ToolsUnavailable(f"MCP gateway unavailable: {type(exc).__name__}") from exc
    except BaseExceptionGroup as group:
        # The SDK runs the session in a task group, so errors raised in our block (e.g. a SkillError
        # saying a push was refused) arrive wrapped. Surface the real cause, not "ExceptionGroup".
        inner = first_leaf(group)
        if isinstance(inner, httpx2.HTTPError | OSError):
            raise ToolsUnavailable(f"MCP gateway unavailable: {type(inner).__name__}") from group
        raise inner from None


def first_leaf(exc: BaseException) -> BaseException:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc
