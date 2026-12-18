"""User accounts and authentication."""

from __future__ import annotations

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import Unauthorized
from app.core.security import create_access_token, hash_password, verify_password
from app.domain.enums import ActorType, UserRole
from app.domain.principal import SYSTEM, Principal
from app.events.outbox import record_event
from app.persistence.models import User

log = structlog.get_logger(__name__)

# Computed once so failed logins for unknown emails cost the same as for known ones (no user enumeration).
_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


async def authenticate(
    session: AsyncSession, settings: Settings, email: str, password: str
) -> tuple[str, int]:
    user = await session.scalar(select(User).where(func.lower(User.email) == email.lower()))
    ok = verify_password(password, user.password_hash if user and user.password_hash else _DUMMY_HASH)
    if not user or not user.is_active or not ok:
        record_event(
            session,
            event_type="user.login_failed",
            actor=Principal(ActorType.USER, "anonymous"),
            entity_type="user",
            entity_id=user.id if user else None,
            data={},
        )
        await session.commit()
        raise Unauthorized("Invalid email or password")
    record_event(
        session,
        event_type="user.login_succeeded",
        actor=Principal(ActorType.USER, str(user.id), user.role),
        entity_type="user",
        entity_id=user.id,
    )
    await session.commit()
    return create_access_token(settings, subject=str(user.id), role=user.role.value)


async def ensure_bootstrap_admin(session: AsyncSession, settings: Settings) -> None:
    """Create the first admin from env if no users exist. Idempotent."""
    if not settings.bootstrap_admin_email or not settings.bootstrap_admin_password:
        return
    if await session.scalar(select(func.count()).select_from(User)):
        return
    user = User(
        email=settings.bootstrap_admin_email.lower(),
        display_name="Administrator",
        role=UserRole.ADMIN,
        password_hash=hash_password(settings.bootstrap_admin_password.get_secret_value()),
    )
    session.add(user)
    await session.flush()
    record_event(
        session,
        event_type="user.created",
        actor=SYSTEM,
        entity_type="user",
        entity_id=user.id,
        data={"role": UserRole.ADMIN.value, "bootstrap": True},
    )
    await session.commit()
    log.info("bootstrap_admin_created", user_id=str(user.id))
