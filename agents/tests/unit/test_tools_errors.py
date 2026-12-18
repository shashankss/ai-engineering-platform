"""Errors raised inside an MCP session come out as themselves, not wrapped in the SDK's ExceptionGroup."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from aiep_contracts.development import ToolAccess

from aiep_agents.common import tools
from aiep_agents.common.base import SkillError
from aiep_agents.common.tools import ToolsUnavailable, first_leaf, mcp_tools

ACCESS = ToolAccess(mcp_url="http://gw/mcp", token="t", workspace_id="ws", repo="o/r", branch="ai/x/t")


def fake_client(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def wrapping(_: Any) -> AsyncIterator[object]:
        try:
            yield object()
        except BaseException as exc:  # what an anyio task group does
            raise BaseExceptionGroup("unhandled errors in a TaskGroup", [exc]) from None

    monkeypatch.setattr(tools, "Client", wrapping)
    monkeypatch.setattr(tools, "streamable_http_client", lambda url, http_client: None)


async def test_skill_error_is_unwrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_client(monkeypatch)
    with pytest.raises(SkillError, match="Write access to repository not granted"):
        async with mcp_tools(ACCESS):
            raise SkillError(
                "ToolFailed", "push: git push failed: remote: Write access to repository not granted."
            )


async def test_transport_error_inside_group_is_tools_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_client(monkeypatch)
    with pytest.raises(ToolsUnavailable, match="ConnectError"):
        async with mcp_tools(ACCESS):
            raise httpx2.ConnectError("refused")


def test_first_leaf() -> None:
    inner = ValueError("x")
    assert first_leaf(BaseExceptionGroup("a", [BaseExceptionGroup("b", [inner])])) is inner
    assert first_leaf(inner) is inner
