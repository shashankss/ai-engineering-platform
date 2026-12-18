"""Workspace provisioning port: the MCP gateway's admin API (prepare / destroy a task workspace).

A workspace is a clone of the project repo on the task branch plus a sandbox container. Preparing is
idempotent (an existing workspace or an already-pushed branch is reused). The HTTP adapter is in `http.py`;
unit tests use tests/fakes/github.py.
"""

from __future__ import annotations

from typing import Protocol


class ToolsUnavailable(Exception):
    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class WorkspaceProvisioner(Protocol):
    async def prepare(self, key: str, repo: str, base_branch: str, branch: str) -> str:
        """Returns the HEAD sha of the prepared workspace."""
        ...

    async def destroy(self, key: str) -> None: ...

    async def aclose(self) -> None: ...
