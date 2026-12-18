from __future__ import annotations

import uuid

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from app.api.deps import SessionDep, SettingsDep, ViewerDep
from app.core.errors import AppError, NotFound, Unauthorized
from app.core.throttle import LoginThrottle
from app.domain.schemas import LoginRequest, TokenResponse, UserOut
from app.integrations.oidc import OIDCClient
from app.persistence.models import User
from app.services import sso, users

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest, session: SessionDep, settings: SettingsDep, request: Request
) -> TokenResponse:
    throttle = LoginThrottle(
        request.app.state.redis,
        max_failures=settings.login_max_failures,
        window_seconds=settings.login_lockout_seconds,
    )
    ip = request.client.host if request.client else ""
    await throttle.check(body.email, ip)
    try:
        token, ttl = await users.authenticate(session, settings, body.email, body.password)
    except Unauthorized:
        await throttle.failed(body.email, ip)
        raise
    await throttle.succeeded(body.email)
    return TokenResponse(access_token=token, expires_in=ttl)


@router.get("/me", response_model=UserOut)
async def me(principal: ViewerDep, session: SessionDep) -> User:
    user = await session.get(User, uuid.UUID(principal.actor_id))
    if not user or not user.is_active:
        raise NotFound("User not found")
    return user


def _oidc(request: Request, settings: SettingsDep) -> OIDCClient:
    client: OIDCClient | None = getattr(request.app.state, "oidc", None)
    if client is None or client.issuer != settings.oidc_issuer.rstrip("/"):
        client = OIDCClient(settings.oidc_issuer)
        request.app.state.oidc = client
    return client


@router.get("/oidc/config")
async def oidc_config(settings: SettingsDep) -> dict[str, object]:
    """Public: whether the sign-in page shows the SSO button."""
    return {"enabled": settings.oidc_enabled, "provider": settings.oidc_provider_name}


@router.get("/oidc/login", include_in_schema=False)
async def oidc_login(request: Request, settings: SettingsDep) -> RedirectResponse:
    if not settings.oidc_enabled:
        raise NotFound("Single sign-on is not configured")
    url = await sso.start_login(settings, _oidc(request, settings), request.app.state.redis)
    return RedirectResponse(url, status_code=302)


@router.get("/oidc/callback", include_in_schema=False)
async def oidc_callback(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    code: str = "",
    state: str = "",
    error: str = "",
) -> RedirectResponse:
    """The provider redirects here. On success the browser lands on the UI with the platform token in the URL
    fragment (never sent to a server); on failure with a short error message."""
    from urllib.parse import quote

    base = settings.public_base_url.rstrip("/")
    if error or not code:
        return RedirectResponse(f"{base}/login#sso_error={quote(error or 'cancelled')}", status_code=302)
    try:
        token, _ = await sso.finish_login(
            session, settings, _oidc(request, settings), request.app.state.redis, code=code, state=state
        )
    except (Unauthorized, AppError) as exc:
        return RedirectResponse(
            f"{base}/login#sso_error={quote(str(exc.detail or exc)[:200])}", status_code=302
        )
    return RedirectResponse(f"{base}/login#sso_token={quote(token)}", status_code=302)
