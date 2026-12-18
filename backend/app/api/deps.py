"""FastAPI dependencies: settings, DB session, event bus and the authenticated principal."""

from __future__ import annotations

import hmac
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import Forbidden, Unauthorized
from app.core.security import decode_access_token
from app.domain.enums import ActorType, UserRole
from app.domain.principal import Principal
from app.events.bus import EventBus
from app.persistence.db import Database

_bearer = HTTPBearer(auto_error=False)


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_db(request: Request) -> Database:
    db: Database = request.app.state.db
    return db


def get_bus(request: Request) -> EventBus:
    bus: EventBus = request.app.state.bus
    return bus


async def get_session(db: Annotated[Database, Depends(get_db)]) -> AsyncIterator[AsyncSession]:
    async with db.sessionmaker() as session:
        yield session


async def get_principal(
    settings: Annotated[Settings, Depends(get_settings_dep)],
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if creds is None or creds.scheme.lower() != "bearer":
        raise Unauthorized("Missing bearer token")
    token = creds.credentials
    # Service (agent/worker) tokens: opaque, constant-time compared. They never carry a user role.
    for known, name in settings.parsed_service_tokens().items():
        if hmac.compare_digest(known.encode(), token.encode()):
            return Principal(ActorType.AGENT, name)
    claims = decode_access_token(settings, token)
    if claims.get("typ") != "user":
        raise Unauthorized("Unsupported token type")
    try:
        role = UserRole(claims["role"])
    except (KeyError, ValueError) as exc:
        raise Unauthorized("Invalid token role") from exc
    return Principal(ActorType.USER, str(claims["sub"]), role)


def require_user(minimum: UserRole) -> Callable[..., Coroutine[Any, Any, Principal]]:
    """Require a *human user* with at least `minimum` role. Service tokens are always rejected."""

    async def _dep(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
        if not principal.is_user:
            raise Forbidden("This action requires a human user")
        if not principal.has_role(minimum):
            raise Forbidden(f"Requires role '{minimum.value}' or higher")
        return principal

    return _dep


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
PrincipalDep = Annotated[Principal, Depends(get_principal)]
ViewerDep = Annotated[Principal, Depends(require_user(UserRole.VIEWER))]
MemberDep = Annotated[Principal, Depends(require_user(UserRole.MEMBER))]
ApproverDep = Annotated[Principal, Depends(require_user(UserRole.APPROVER))]
AdminDep = Annotated[Principal, Depends(require_user(UserRole.ADMIN))]
