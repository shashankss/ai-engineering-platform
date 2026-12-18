"""Agent registry: Agent Cards discovered from AGENT_REGISTRY_URLS, stored in `agent_definitions`.

The orchestrator picks an agent by skill. Agents are never called by name from workflow code, so new agents
(QA, Security, ...) only need a card with new skills.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import AppError
from app.domain.enums import AgentRole
from app.integrations.a2a.port import AgentClient, AgentClientError
from app.persistence.base import utcnow
from app.persistence.models import AgentDefinition

log = structlog.get_logger(__name__)


class NoAgentForSkill(AppError):
    status, title = 503, "No Agent Available"


@dataclass(frozen=True)
class RegistryResult:
    discovered: list[str]
    failed: dict[str, str]


def infer_role(name: str) -> AgentRole | None:
    """Agents are named `<role>-agent` (e.g. supervisor-agent). Unknown roles are not registered."""
    head = name.lower().split("-")[0]
    try:
        return AgentRole(head)
    except ValueError:
        return None


async def refresh_registry(
    sessionmaker: async_sessionmaker[AsyncSession],
    client: AgentClient,
    base_urls: list[str],
    default_models: dict[AgentRole, str] | None = None,
) -> RegistryResult:
    discovered: list[str] = []
    failed: dict[str, str] = {}
    for base in base_urls:
        try:
            card = await client.fetch_card(base)
        except AgentClientError as exc:
            failed[base] = str(exc)
            continue
        role = infer_role(card.name)
        if role is None:
            failed[base] = f"agent name {card.name!r} does not start with a known role"
            continue
        payload = card.wire()
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        async with sessionmaker() as session, session.begin():
            row = await session.scalar(select(AgentDefinition).where(AgentDefinition.name == card.name))
            if row is None:
                row = AgentDefinition(name=card.name, role=role, card_url=base.rstrip("/"))
                session.add(row)
            row.card_url = base.rstrip("/")
            row.card = payload
            row.card_sha256 = digest
            row.role = role
            row.last_seen_at = utcnow()
            if default_models and role in default_models:
                row.default_model = default_models[role]
        discovered.append(card.name)
    if failed:
        log.warning("agent_registry_partial", failed=list(failed))
    return RegistryResult(discovered, failed)


def card_skills(agent: AgentDefinition) -> list[str]:
    return [str(s.get("id")) for s in (agent.card or {}).get("skills", []) if isinstance(s, dict)]


def a2a_endpoint(agent: AgentDefinition) -> str:
    url = (agent.card or {}).get("url")
    return str(url) if url else agent.card_url.rstrip("/") + "/a2a"


async def resolve_agent(session: AsyncSession, skill: str) -> AgentDefinition:
    rows = (
        await session.scalars(
            select(AgentDefinition)
            .where(AgentDefinition.enabled.is_(True))
            .order_by(AgentDefinition.last_seen_at.desc())
        )
    ).all()
    for agent in rows:
        if skill in card_skills(agent):
            return agent
    raise NoAgentForSkill(f"no enabled agent offers skill {skill!r} (check AGENT_REGISTRY_URLS)")
