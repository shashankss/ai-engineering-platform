"""LLM gateway port. Agents depend on this, never on a provider SDK."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel

Role = Literal["system", "user", "assistant", "tool"]
T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class ToolCall:
    """A function call requested by the model (OpenAI tool-call shape). `arguments` is the raw JSON text."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Message:
    role: Role
    content: str
    tool_calls: tuple[ToolCall, ...] = ()  # assistant messages that call tools
    tool_call_id: str | None = None  # tool messages: which call this answers


@dataclass(frozen=True)
class ToolSpec:
    """A tool the model may call: name, description and JSON Schema of its arguments."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ChatRequest:
    messages: list[Message]
    model: str
    fallback_models: list[str] = field(default_factory=list)
    temperature: float = 0.2
    max_tokens: int | None = None
    json_schema: dict[str, Any] | None = None  # ask for a JSON object matching this schema
    schema_name: str = "result"
    tools: tuple[ToolSpec, ...] = ()  # offer these tools; the answer may then be tool calls instead of text

    @property
    def model_chain(self) -> list[str]:
        seen: list[str] = []
        for m in [self.model, *self.fallback_models]:
            if m and m not in seen:
                seen.append(m)
        return seen


@dataclass(frozen=True)
class ChatResult:
    content: str
    model: str  # the model that actually answered (may be a fallback)
    provider: str | None
    generation_id: str | None
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal
    latency_ms: int
    attempts: int = 1
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str | None = None


class LLMError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        calls: list[ChatResult] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        # Calls that completed before the failure (e.g. the first try of a structured request), so their
        # usage is still recorded.
        self.calls: list[ChatResult] = list(calls or [])


class PaidModelRefused(LLMError):
    """A non-free model was requested while LLM_ALLOW_PAID is off."""


class BudgetExceeded(LLMError):
    """The cost limit passed by the orchestrator (what is left of the project budget) is used up."""


class OutputLimitReached(LLMError):
    """The model used its whole output budget without answering (reasoning models think first). Retrying with
    the same budget fails the same way, so this is not retried as-is; `calls` holds the call for costing."""


class StructuredOutputError(LLMError):
    """The model did not return valid JSON for the requested schema, even after a repair attempt."""


class LLMGateway(Protocol):
    async def chat(self, request: ChatRequest) -> ChatResult: ...

    async def structured(self, request: ChatRequest, schema: type[T]) -> tuple[T, list[ChatResult]]: ...
