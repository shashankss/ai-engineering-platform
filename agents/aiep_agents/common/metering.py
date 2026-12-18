"""Per-request LLM metering: records every call and enforces the orchestrator's cost limit."""

from __future__ import annotations

from decimal import Decimal

from aiep_contracts.skills import LLMUsage

from aiep_agents.common.llm.port import BudgetExceeded, ChatRequest, ChatResult, LLMError, LLMGateway, T


def to_usage(r: ChatResult, status: str = "ok") -> LLMUsage:
    return LLMUsage(
        model=r.model,
        provider=r.provider,
        generation_id=r.generation_id,
        prompt_tokens=r.prompt_tokens,
        completion_tokens=r.completion_tokens,
        cost_usd=r.cost_usd,
        latency_ms=r.latency_ms,
        status=status,
    )


class MeteredGateway:
    """Wraps a gateway for one skill request. Not shared across requests."""

    def __init__(self, inner: LLMGateway, max_cost_usd: Decimal | None = None) -> None:
        self._inner = inner
        self._limit = max_cost_usd
        self.calls: list[ChatResult] = []

    @property
    def spent(self) -> Decimal:
        return sum((c.cost_usd for c in self.calls), Decimal(0))

    def usage(self) -> list[LLMUsage]:
        return [to_usage(c) for c in self.calls]

    def _check(self) -> None:
        # The orchestrator refuses to dispatch once the budget is used up, so this only stops a skill that
        # overruns mid-way. Zero-cost (free model) calls never trip it.
        if self._limit is not None and self.spent > 0 and self.spent >= self._limit:
            raise BudgetExceeded(f"cost limit reached: spent {self.spent} of {self._limit} USD")

    async def chat(self, request: ChatRequest) -> ChatResult:
        self._check()
        try:
            result = await self._inner.chat(request)
        except LLMError as exc:
            self.calls.extend(exc.calls)
            raise
        self.calls.append(result)
        return result

    async def structured(self, request: ChatRequest, schema: type[T]) -> tuple[T, list[ChatResult]]:
        self._check()
        try:
            out, calls = await self._inner.structured(request, schema)
        except LLMError as exc:
            self.calls.extend(exc.calls)
            raise
        self.calls.extend(calls)
        return out, calls
