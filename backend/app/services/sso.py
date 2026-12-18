"""Single sign-on (Phase 7): OpenID Connect login for people. Local accounts keep working.

start_login  -> state, nonce and PKCE verifier kept in Redis for 10 minutes (single use), redirect URL
finish_login -> verify state, exchange the code, verify the ID token, find or create the user, issue the
                platform's own access token

Users are matched by OIDC subject (issuer + sub). A local account with the same *verified* email is linked on
first SSO login. New users are created with the role mapped from the configured claim (e.g. groups), or the
default role (viewer). Roles are re-applied from the claim on every login, so the identity provider stays the
source of truth; a person with no mapped group keeps the default role.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, Unauthorized
from app.core.security import create_access_token
from app.domain.enums import ActorType, UserRole
from app.domain.principal import Principal
from app.events.outbox import record_event
from app.integrations.oidc import OIDCClient, OIDCError
from app.persistence.models import User

STATE_TTL = 600
STATE_KEY = "sso:state:{}"


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


async def start_login(settings: Settings, oidc: OIDCClient, redis: Any) -> str:
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    await redis.set(STATE_KEY.format(state), json.dumps({"nonce": nonce, "verifier": verifier}), ex=STATE_TTL)
    endpoint = (await oidc.metadata())["authorization_endpoint"]
    query = {
        "response_type": "code",
        "client_id": settings.oidc_client_id,
        "redirect_uri": settings.oidc_redirect,
        "scope": settings.oidc_scopes,
        "state": state,
        "nonce": nonce,
        "code_challenge": _challenge(verifier),
        "code_challenge_method": "S256",
    }
    return f"{endpoint}?{urlencode(query)}"


def role_from_claims(settings: Settings, claims: dict[str, Any]) -> UserRole:
    raw = claims.get(settings.oidc_role_claim) if settings.oidc_role_claim else None
    values = raw if isinstance(raw, list) else [raw] if isinstance(raw, str) else []
    best = UserRole(settings.oidc_default_role)
    for v in values:
        mapped = settings.oidc_role_map.get(str(v))
        if mapped and UserRole(mapped).rank > best.rank:
            best = UserRole(mapped)
    return best


async def finish_login(
    session: AsyncSession, settings: Settings, oidc: OIDCClient, redis: Any, *, code: str, state: str
) -> tuple[str, int]:
    raw = await redis.getdel(STATE_KEY.format(state)) if state else None
    if raw is None:
        raise AppError("This sign-in link has expired or was already used; start again")
    saved = json.loads(raw)
    try:
        tokens = await oidc.exchange(
            code,
            redirect_uri=settings.oidc_redirect,
            client_id=settings.oidc_client_id,
            client_secret=settings.oidc_client_secret.get_secret_value(),
            verifier=saved["verifier"],
        )
        claims = await oidc.verify(tokens["id_token"], audience=settings.oidc_client_id, nonce=saved["nonce"])
    except OIDCError as exc:
        raise Unauthorized(f"Single sign-on failed: {exc}") from exc
    email = str(claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") is False:
        raise Unauthorized("Single sign-on failed: the identity provider did not supply a verified email")
    subject = f"{claims['iss']}|{claims['sub']}"
    role = role_from_claims(settings, claims)
    user = await session.scalar(select(User).where(User.oidc_subject == subject))
    created = False
    if user is None:
        user = await session.scalar(select(User).where(func.lower(User.email) == email))
        if user is not None and user.oidc_subject and user.oidc_subject != subject:
            raise Unauthorized("Single sign-on failed: this email is linked to another identity")
        if user is None:
            if not settings.oidc_auto_provision:
                raise Unauthorized(
                    "Single sign-on failed: no account for this email (ask an admin to invite you)"
                )
            user = User(
                email=email,
                display_name=str(claims.get("name") or email.split("@")[0])[:200],
                role=role,
                is_active=True,  # column defaults only apply at flush; the check below runs before it
            )
            session.add(user)
            created = True
        user.oidc_subject = subject
    if not user.is_active:
        raise Unauthorized("This account is disabled")
    if settings.oidc_role_claim and user.role != role:
        user.role = role
    await session.flush()
    actor = Principal(ActorType.USER, str(user.id), user.role)
    if created:
        record_event(
            session,
            event_type="user.created",
            actor=actor,
            entity_type="user",
            entity_id=user.id,
            data={"via": "sso", "role": user.role.value},
        )
    record_event(
        session,
        event_type="user.login_succeeded",
        actor=actor,
        entity_type="user",
        entity_id=user.id,
        data={"method": "sso"},
    )
    await session.commit()
    return create_access_token(settings, subject=str(user.id), role=user.role.value)
