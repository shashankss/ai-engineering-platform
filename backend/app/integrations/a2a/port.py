"""AgentClient port: how the orchestrator talks to agents (A2A). Workflows depend on this, never on HTTP."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from aiep_contracts.a2a import AgentCard, Task
from aiep_contracts.skills import SkillRequest


class AgentClientError(Exception):
    """Transport or protocol failure talking to an agent (not a skill failure)."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class SentMessage:
    """What we sent, for the a2a_messages audit (no bodies, just a summary)."""

    message_id: str
    summary: dict[str, object] = field(default_factory=dict)


class AgentClient(Protocol):
    async def fetch_card(self, base_url: str) -> AgentCard: ...

    async def send(
        self, agent_url: str, request: SkillRequest, *, message_id: str, instruction: str = ""
    ) -> Task:
        """`message/send` (blocking). Returns the task in a terminal state. Re-sending the same message_id
        returns the same task (agents deduplicate), so a retry after a lost response is safe."""
        ...

    async def get_task(self, agent_url: str, task_id: str) -> Task: ...

    async def aclose(self) -> None: ...
