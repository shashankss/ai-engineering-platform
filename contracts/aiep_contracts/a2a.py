"""The subset of the A2A protocol (v0.3, JSON-RPC 2.0 binding) that the platform uses.

Field names follow the spec (camelCase on the wire). Python code uses snake_case attributes; always dump with
`by_alias=True` (see `wire()`).

Implemented: Agent Card discovery, `message/send` (blocking and non-blocking, with an optional push
notification config), `tasks/get`, `tasks/cancel`. Streaming (`message/stream`) is not used yet.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

PROTOCOL_VERSION = "0.3.0"
CARD_PATH = "/.well-known/agent-card.json"
NOTIFICATION_TOKEN_HEADER = "X-A2A-Notification-Token"  # noqa: S105 (header name)


class _Wire(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")

    def wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


# --------------------------------------------------------------------------- agent card


class AgentSkill(_Wire):
    id: str
    name: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    examples: list[str] | None = None
    input_modes: list[str] | None = None
    output_modes: list[str] | None = None


class AgentCapabilities(_Wire):
    streaming: bool = False
    push_notifications: bool = False
    state_transition_history: bool = False


class AgentProvider(_Wire):
    organization: str
    url: str


class AgentCard(_Wire):
    name: str
    description: str
    url: str
    version: str
    protocol_version: str = PROTOCOL_VERSION
    preferred_transport: str = "JSONRPC"
    provider: AgentProvider | None = None
    capabilities: AgentCapabilities = Field(default_factory=AgentCapabilities)
    default_input_modes: list[str] = Field(default_factory=lambda: ["application/json", "text/plain"])
    default_output_modes: list[str] = Field(default_factory=lambda: ["application/json"])
    skills: list[AgentSkill] = Field(default_factory=list)
    security_schemes: dict[str, Any] | None = None
    security: list[dict[str, list[str]]] | None = None

    def skill_ids(self) -> list[str]:
        return [s.id for s in self.skills]


# --------------------------------------------------------------------------- messages, tasks, artifacts


class TextPart(_Wire):
    kind: Literal["text"] = "text"
    text: str
    metadata: dict[str, Any] | None = None


class DataPart(_Wire):
    kind: Literal["data"] = "data"
    data: dict[str, Any]
    metadata: dict[str, Any] | None = None


class FileWithUri(_Wire):
    uri: str
    mime_type: str | None = None
    name: str | None = None


class FilePart(_Wire):
    kind: Literal["file"] = "file"
    file: FileWithUri
    metadata: dict[str, Any] | None = None


Part = Annotated[TextPart | DataPart | FilePart, Field(discriminator="kind")]


class Message(_Wire):
    kind: Literal["message"] = "message"
    message_id: str
    role: Literal["user", "agent"]
    parts: list[Part]
    context_id: str | None = None
    task_id: str | None = None
    metadata: dict[str, Any] | None = None

    def data(self) -> dict[str, Any] | None:
        """The first DataPart's payload, if any."""
        for p in self.parts:
            if isinstance(p, DataPart):
                return p.data
        return None

    def text(self) -> str:
        return "\n".join(p.text for p in self.parts if isinstance(p, TextPart))


class TaskState(StrEnum):
    SUBMITTED = "submitted"
    WORKING = "working"
    INPUT_REQUIRED = "input-required"
    COMPLETED = "completed"
    CANCELED = "canceled"
    FAILED = "failed"
    REJECTED = "rejected"
    AUTH_REQUIRED = "auth-required"
    UNKNOWN = "unknown"

    @property
    def terminal(self) -> bool:
        return self in (TaskState.COMPLETED, TaskState.CANCELED, TaskState.FAILED, TaskState.REJECTED)


def _now() -> str:
    return datetime.now(UTC).isoformat()


class TaskStatus(_Wire):
    state: TaskState
    message: Message | None = None
    timestamp: str = Field(default_factory=_now)


class Artifact(_Wire):
    artifact_id: str
    name: str | None = None
    description: str | None = None
    parts: list[Part]
    metadata: dict[str, Any] | None = None

    def data(self) -> dict[str, Any] | None:
        for p in self.parts:
            if isinstance(p, DataPart):
                return p.data
        return None


class Task(_Wire):
    kind: Literal["task"] = "task"
    id: str
    context_id: str
    status: TaskStatus
    artifacts: list[Artifact] | None = None
    history: list[Message] | None = None
    metadata: dict[str, Any] | None = None


# --------------------------------------------------------------------------- JSON-RPC


class PushNotificationConfig(_Wire):
    """Where the agent POSTs the Task when it reaches a terminal state. The agent sends `token` back in the
    `X-A2A-Notification-Token` header so the receiver can authenticate the callback."""

    url: str
    id: str | None = None
    token: str | None = None


class MessageSendConfiguration(_Wire):
    blocking: bool | None = None
    accepted_output_modes: list[str] | None = None
    history_length: int | None = None
    push_notification_config: PushNotificationConfig | None = None


class MessageSendParams(_Wire):
    message: Message
    configuration: MessageSendConfiguration | None = None
    metadata: dict[str, Any] | None = None


class TaskIdParams(_Wire):
    id: str
    metadata: dict[str, Any] | None = None


class TaskQueryParams(TaskIdParams):
    history_length: int | None = None


class JSONRPCRequest(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: str | int | None = None
    method: str
    params: dict[str, Any] | None = None


class JSONRPCError(BaseModel):
    code: int
    message: str
    data: Any | None = None


class JSONRPCResponse(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: str | int | None = None
    result: Any | None = None
    error: JSONRPCError | None = None


# Standard JSON-RPC and A2A-specific error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
TASK_NOT_FOUND = -32001
TASK_NOT_CANCELABLE = -32002
UNSUPPORTED_OPERATION = -32004
