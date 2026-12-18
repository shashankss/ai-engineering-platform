"""AgentClient port: how the orchestrator talks to agents (A2A). Workflows depend on this, never on HTTP."""

from __future__ import annotations

from typing import Protocol

from aiep_contracts.a2a import AgentCard, PushNotificationConfig, Task
from aiep_contracts.skills import SkillRequest


class AgentClientError(Exception):
    """Transport or protocol failure talking to an agent (not a skill failure)."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class AgentClient(Protocol):
    async def fetch_card(self, base_url: str) -> AgentCard: ...

    async def send(
        self,
        agent_url: str,
        request: SkillRequest,
        *,
        message_id: str,
        instruction: str = "",
        blocking: bool = True,
        push: PushNotificationConfig | None = None,
    ) -> Task:
        """`message/send`. Blocking returns the task in a terminal state; non-blocking returns it submitted or
        working, and the agent POSTs the terminal task to `push.url`. Re-sending the same message_id returns
        the same task (agents deduplicate), so a retry after a lost response is safe."""
        ...

    async def get_task(self, agent_url: str, task_id: str) -> Task: ...

    async def aclose(self) -> None: ...
