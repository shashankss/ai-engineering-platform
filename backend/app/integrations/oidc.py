"""OpenID Connect client (Phase 7 SSO): discovery, JWKS, code exchange with PKCE, ID-token verification.

Works with any standard provider (Keycloak, Microsoft Entra ID, Google, Okta, Auth0). Only the authorization
code flow with PKCE is supported; ID tokens must be signed with an asymmetric key (RS*/ES*/PS*), never "none"
or HMAC.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
import jwt
from jwt import PyJWK

ALLOWED_ALGS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"]


class OIDCError(Exception):
    pass


class OIDCClient:
    def __init__(
        self, issuer: str, *, transport: httpx.AsyncBaseTransport | None = None, cache_seconds: int = 3600
    ):
        self.issuer = issuer.rstrip("/")
        self._http = httpx.AsyncClient(timeout=15, transport=transport)
        self._cache_seconds = cache_seconds
        self._meta: tuple[float, dict[str, Any]] | None = None
        self._jwks: tuple[float, dict[str, Any]] | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def metadata(self) -> dict[str, Any]:
        if self._meta and time.monotonic() - self._meta[0] < self._cache_seconds:
            return self._meta[1]
        try:
            resp = await self._http.get(f"{self.issuer}/.well-known/openid-configuration")
            resp.raise_for_status()
            meta = dict(resp.json())
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCError(f"identity provider discovery failed: {type(exc).__name__}") from exc
        if meta.get("issuer", "").rstrip("/") != self.issuer:
            raise OIDCError("discovery document is for a different issuer")
        self._meta = (time.monotonic(), meta)
        return meta

    async def _keys(self, refresh: bool = False) -> dict[str, Any]:
        if not refresh and self._jwks and time.monotonic() - self._jwks[0] < self._cache_seconds:
            return self._jwks[1]
        uri = (await self.metadata())["jwks_uri"]
        try:
            resp = await self._http.get(uri)
            resp.raise_for_status()
            jwks = dict(resp.json())
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCError(f"fetching the provider's signing keys failed: {type(exc).__name__}") from exc
        self._jwks = (time.monotonic(), jwks)
        return jwks

    async def exchange(
        self, code: str, *, redirect_uri: str, client_id: str, client_secret: str, verifier: str
    ) -> dict[str, Any]:
        token_endpoint = (await self.metadata())["token_endpoint"]
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": verifier,
        }
        try:
            if client_secret:
                resp = await self._http.post(token_endpoint, data=data, auth=(client_id, client_secret))
            else:  # public client: PKCE only
                resp = await self._http.post(token_endpoint, data=data)
        except httpx.HTTPError as exc:
            raise OIDCError(f"token request failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise OIDCError(f"the identity provider refused the code ({resp.status_code})")
        body = dict(resp.json())
        if "id_token" not in body:
            raise OIDCError("no ID token in the token response")
        return body

    async def verify(self, id_token: str, *, audience: str, nonce: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise OIDCError("malformed ID token") from exc
        alg, kid = header.get("alg"), header.get("kid")
        if alg not in ALLOWED_ALGS:
            raise OIDCError(f"ID token algorithm {alg!r} is not allowed")
        key = None
        for refresh in (False, True):  # the provider may have rotated keys since we cached them
            keys = list((await self._keys(refresh)).get("keys", []))
            match = [k for k in keys if k.get("kid") == kid] if kid else (keys if len(keys) == 1 else [])
            if match:
                key = PyJWK(match[0], algorithm=alg)
                break
        if key is None:
            raise OIDCError("ID token signed with an unknown key")
        try:
            claims = jwt.decode(
                id_token,
                key=key,
                algorithms=[alg],
                audience=audience,
                issuer=(await self.metadata())["issuer"],
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
                leeway=60,
            )
        except jwt.PyJWTError as exc:
            raise OIDCError(f"ID token rejected: {type(exc).__name__}") from exc
        if claims.get("nonce") != nonce:
            raise OIDCError("ID token nonce does not match this login")
        return dict(claims)
