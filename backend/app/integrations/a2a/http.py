"""A2A JSON-RPC client over HTTP (v0.3 subset: card discovery, blocking message/send, tasks/get).

Async delegation (non-blocking send + push notifications + reconciler) replaces blocking sends in Phase 4.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
import structlog
from aiep_contracts.a2a import (
    CARD_PATH,
    AgentCard,
    DataPart,
    JSONRPCResponse,
    Message,
    MessageSendConfiguration,
    MessageSendParams,
    PushNotificationConfig,
    Task,
    TextPart,
)
from aiep_contracts.skills import SKILL_REQUEST_KEY, SkillRequest
from pydantic import ValidationError

from app.integrations.a2a.port import AgentClientError

log = structlog.get_logger(__name__)


def build_message(request: SkillRequest, message_id: str, instruction: str = "") -> Message:
    parts: list[Any] = []
    if instruction:
        parts.append(TextPart(text=instruction))
    parts.append(DataPart(data={SKILL_REQUEST_KEY: request.model_dump(mode="json")}))
    return Message(
        message_id=message_id,
        role="user",
        parts=parts,
        context_id=str(request.project_id),
        metadata={"skill": request.skill},
    )


class A2AHttpClient:
    def __init__(
        self,
        token: str,
        *,
        timeout: float = 900.0,
        max_attempts: int = 3,
        backoff: float = 1.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0),
            headers={"Authorization": f"Bearer {token}"} if token else {},
            transport=transport,
        )
        self._attempts = max_attempts
        self._backoff = backoff

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch_card(self, base_url: str) -> AgentCard:
        try:
            resp = await self._http.get(base_url.rstrip("/") + CARD_PATH, timeout=10.0)
            resp.raise_for_status()
            return AgentCard.model_validate(resp.json())
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            raise AgentClientError(f"agent card at {base_url} unavailable: {type(exc).__name__}") from exc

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
        params = MessageSendParams(
            message=build_message(request, message_id, instruction),
            configuration=MessageSendConfiguration(
                blocking=blocking, accepted_output_modes=["application/json"], push_notification_config=push
            ),
        )
        result = await self._call(agent_url, "message/send", params.wire())
        return self._task(result)

    async def get_task(self, agent_url: str, task_id: str) -> Task:
        return self._task(await self._call(agent_url, "tasks/get", {"id": task_id}))

    @staticmethod
    def _task(result: Any) -> Task:
        try:
            return Task.model_validate(result)
        except ValidationError as exc:
            raise AgentClientError(
                "agent returned something that is not an A2A Task", retryable=False
            ) from exc

    async def _call(self, url: str, method: str, params: dict[str, Any]) -> Any:
        body = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method, "params": params}
        last: AgentClientError | None = None
        for attempt in range(1, self._attempts + 1):
            try:
                resp = await self._http.post(url, json=body)
            except httpx.TransportError as exc:
                # Same messageId on retry: the agent returns the existing task instead of re-running it.
                last = AgentClientError(f"agent unreachable ({type(exc).__name__})")
            else:
                if resp.status_code in (401, 403):
                    raise AgentClientError(
                        "agent rejected our credentials (AGENT_A2A_TOKEN)", retryable=False
                    )
                if resp.status_code >= 500 or resp.status_code == 429:
                    last = AgentClientError(f"agent returned HTTP {resp.status_code}")
                elif not resp.is_success:
                    raise AgentClientError(f"agent returned HTTP {resp.status_code}", retryable=False)
                else:
                    try:
                        rpc = JSONRPCResponse.model_validate(resp.json())
                    except (ValidationError, ValueError) as exc:
                        raise AgentClientError("invalid JSON-RPC response", retryable=False) from exc
                    if rpc.error is not None:
                        raise AgentClientError(
                            f"{method} failed: {rpc.error.message} ({rpc.error.code})", retryable=False
                        )
                    return rpc.result
            log.warning("a2a_retry", method=method, attempt=attempt, error=str(last))
            if attempt < self._attempts:
                await asyncio.sleep(self._backoff * 2 ** (attempt - 1))
        assert last is not None
        raise last
