"""OpenRouter adapter for the LLM gateway (OpenAI-compatible /chat/completions).

- Fallbacks use OpenRouter's native `models` list: the router tries them in order.
- Cost comes from `usage: {include: true}` (exact, in USD); free models report 0.
- Free-only guard: unless `allow_paid`, every model in the chain must be a free variant.
- Structured output: JSON is requested via `response_format` and validated locally with Pydantic.
  Free models follow schemas loosely, so one repair round trip is made before giving up.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from decimal import Decimal
from typing import Any

import httpx
import structlog
from pydantic import ValidationError

from aiep_agents.common.llm.port import (
    ChatRequest,
    ChatResult,
    LLMError,
    Message,
    OutputLimitReached,
    PaidModelRefused,
    StructuredOutputError,
    T,
    ToolCall,
)

log = structlog.get_logger(__name__)
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
FREE_ROUTER = "openrouter/free"
MAX_OUTPUT_TOKENS = 32_000  # ceiling for the retry after a truncated structured answer
_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.S)


def is_free_model(model: str) -> bool:
    return model.endswith(":free") or model == FREE_ROUTER


def _explain(status: int, message: str) -> str:
    low = message.lower()
    if status == 401:
        return "OpenRouter rejected the API key (OPENROUTER_API_KEY)"
    if status == 402:
        return "OpenRouter: insufficient credits for this model"
    if status == 404 and ("data policy" in low or "no endpoints" in low):
        return (
            "OpenRouter found no provider for these models under the account's privacy settings. "
            "Free models usually need 'Enable free endpoints that may train on inputs' at "
            "openrouter.ai/settings/privacy"
        )
    if status == 429:
        return "OpenRouter rate limit reached (free models have per-minute and per-day limits)"
    return message


class OpenRouterGateway:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://openrouter.ai/api/v1",
        allow_paid: bool = False,
        timeout: float = 120.0,
        max_attempts: int = 4,
        backoff_base: float = 1.0,
        app_title: str = "AI Engineering Platform",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise LLMError("OPENROUTER_API_KEY is not set")
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            headers={"Authorization": f"Bearer {api_key}", "X-Title": app_title},
            transport=transport,
        )
        self._allow_paid = allow_paid
        self._max_attempts = max_attempts
        self._backoff = backoff_base

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ public

    async def chat(self, request: ChatRequest) -> ChatResult:
        chain = request.model_chain
        if not chain:
            raise LLMError("no model configured")
        if not self._allow_paid:
            paid = [m for m in chain if not is_free_model(m)]
            if paid:
                raise PaidModelRefused(f"paid models refused (LLM_ALLOW_PAID=false): {', '.join(paid)}")
        payload: dict[str, Any] = {
            "model": chain[0],
            "messages": [_wire(m) for m in request.messages],
            "temperature": request.temperature,
            "usage": {"include": True},
        }
        if len(chain) > 1:
            payload["models"] = chain
        if request.max_tokens:
            payload["max_tokens"] = request.max_tokens
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in request.tools
            ]
            payload["tool_choice"] = "auto"
        if request.json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": request.schema_name, "strict": False, "schema": request.json_schema},
            }
        return await self._post(payload)

    async def structured(self, request: ChatRequest, schema: type[T]) -> tuple[T, list[ChatResult]]:
        """Return a validated `schema` instance plus every call made (for cost accounting)."""
        json_schema = schema.model_json_schema()
        instruction = Message(
            "system",
            "Respond with a single JSON object that matches this JSON Schema. No prose, no code fences.\n"
            + json.dumps(json_schema, separators=(",", ":")),
        )
        req = ChatRequest(
            messages=[*request.messages, instruction],
            model=request.model,
            fallback_models=request.fallback_models,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            json_schema=json_schema,
            schema_name=schema.__name__,
        )
        calls: list[ChatResult] = []
        try:
            result = await self.chat(req)
        except OutputLimitReached as exc:  # nothing came back: handled like a cut-off answer below
            result = exc.calls[-1]
        calls.append(result)
        try:
            return _parse(result.content, schema), calls
        except (ValueError, ValidationError) as exc:
            first_error = _brief(exc)
        truncated = result.finish_reason == "length"
        log.info(
            "structured_output_repair", schema=schema.__name__, error=first_error[:300], truncated=truncated
        )
        if truncated:
            # The answer hit the output limit (reasoning models spend part of it thinking). Feeding the cut
            # off text back would only be cut off again: ask afresh, concisely, with a bigger budget.
            messages = [
                *req.messages,
                Message(
                    "user",
                    "Your previous answer was cut off because it was too long. Reply again with the complete "
                    "JSON object, written more concisely: shorter descriptions, no repetition.",
                ),
            ]
            budget = min((req.max_tokens or 8_000) * 2, MAX_OUTPUT_TOKENS)
        else:
            messages = [
                *req.messages,
                Message("assistant", result.content[:20000]),
                Message(
                    "user",
                    f"That was not valid for the schema: {first_error}. Reply with corrected JSON only.",
                ),
            ]
            budget = req.max_tokens or 0
        repair = ChatRequest(
            messages=messages,
            model=req.model,
            fallback_models=req.fallback_models,
            temperature=0.0,
            max_tokens=budget or None,
            json_schema=json_schema,
            schema_name=req.schema_name,
        )
        try:
            result = await self.chat(repair)
        except LLMError as exc:
            exc.calls = [*calls, *exc.calls]
            raise
        calls.append(result)
        try:
            return _parse(result.content, schema), calls
        except (ValueError, ValidationError) as exc:
            raise StructuredOutputError(
                f"invalid {schema.__name__} after repair: {_brief(exc)}", calls=calls
            ) from exc

    # ------------------------------------------------------------------ HTTP core

    async def _post(self, payload: dict[str, Any]) -> ChatResult:
        started = time.monotonic()
        last: LLMError | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                resp = await self._http.post("/chat/completions", json=payload)
            except httpx.TransportError as exc:
                last = LLMError(f"OpenRouter unreachable: {type(exc).__name__}", retryable=True)
            else:
                try:
                    return self._result(resp, started, attempt)
                except LLMError as exc:
                    if not exc.retryable:
                        raise
                    last = exc
                    if attempt < self._max_attempts:
                        await self._sleep(attempt, resp.headers.get("Retry-After"))
                        continue
                    break
            if attempt < self._max_attempts:
                await self._sleep(attempt, None)
        assert last is not None
        raise last

    async def _sleep(self, attempt: int, retry_after: str | None) -> None:
        delay = self._backoff * 2 ** (attempt - 1) * (1 + random.random() * 0.25)  # noqa: S311
        if retry_after and retry_after.isdigit():
            delay = max(delay, min(float(retry_after), 60.0))
        await asyncio.sleep(delay)

    def _result(self, resp: httpx.Response, started: float, attempt: int) -> ChatResult:
        try:
            body: dict[str, Any] = resp.json()
        except (json.JSONDecodeError, ValueError):
            body = {}
        err = body.get("error") if isinstance(body, dict) else None
        if not resp.is_success or err:
            status = (
                int((err or {}).get("code") or resp.status_code)
                if isinstance(err, dict)
                else resp.status_code
            )
            if not isinstance(status, int) or status < 400:
                status = resp.status_code if resp.status_code >= 400 else 502
            message = str((err or {}).get("message") if isinstance(err, dict) else "") or resp.text[:300]
            log.warning("openrouter_error", status=status, message=message[:300], attempt=attempt)
            raise LLMError(_explain(status, message), status=status, retryable=status in RETRYABLE_STATUS)
        choices = body.get("choices") or []
        if not choices:
            raise LLMError("OpenRouter returned no choices", status=502, retryable=True)
        choice = choices[0]
        reply = choice.get("message") or {}
        content = reply.get("content") or ""
        reason = choice.get("finish_reason") or choice.get("native_finish_reason")
        calls = tuple(
            ToolCall(
                id=str(tc.get("id") or f"call_{i}"),
                name=str((tc.get("function") or {}).get("name") or ""),
                arguments=str((tc.get("function") or {}).get("arguments") or "{}"),
            )
            for i, tc in enumerate(reply.get("tool_calls") or [])
            if isinstance(tc, dict)
        )
        usage = body.get("usage") or {}
        result = ChatResult(
            content=content,
            model=str(body.get("model") or ""),
            provider=body.get("provider"),
            generation_id=body.get("id"),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            cost_usd=Decimal(str(usage.get("cost") or 0)),
            latency_ms=int((time.monotonic() - started) * 1000),
            attempts=attempt,
            tool_calls=calls,
            finish_reason=str(reason) if reason else None,
        )
        if not content.strip() and not calls:
            if reason == "length":
                raise OutputLimitReached(
                    "the model used its whole output budget without answering", status=502, calls=[result]
                )
            raise LLMError(f"empty completion (finish_reason={reason})", status=502, retryable=True)
        return result


def _wire(m: Message) -> dict[str, Any]:
    out: dict[str, Any] = {"role": m.role, "content": m.content}
    if m.tool_calls:
        out["tool_calls"] = [
            {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
            for c in m.tool_calls
        ]
    if m.tool_call_id is not None:
        out["tool_call_id"] = m.tool_call_id
    return out


def _parse(content: str, schema: type[T]) -> T:
    text = content.strip()
    m = _FENCE.match(text)
    if m:
        text = m.group(1)
    if not text.startswith("{"):  # tolerate leading prose: take the outermost object
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("no JSON object in the response")
        text = text[start : end + 1]
    return schema.model_validate_json(text)


def _brief(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(f"{'.'.join(map(str, e['loc'])) or '<root>'}: {e['msg']}" for e in exc.errors()[:8])
    return str(exc)[:300]
