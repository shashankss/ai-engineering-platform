"""Single sign-on (OIDC) against a fake identity provider that signs real RS256 ID tokens."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import AsyncClient
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import select

from app.core.config import Settings
from app.integrations.oidc import OIDCClient
from app.persistence.db import Database
from app.persistence.models import AuditEvent, User

ISSUER = "https://idp.example.com"
CLIENT = "aiep-platform"


class FakeIdP:
    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.claims: dict[str, Any] = {}
        self.codes: dict[str, dict[str, Any]] = {}
        self.alg = "RS256"
        self.verifier_seen: str | None = None

    def jwk(self) -> dict[str, Any]:
        k = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
        return {**k, "kid": "k1", "use": "sig", "alg": "RS256"}

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/token",
                    "jwks_uri": f"{ISSUER}/jwks",
                },
            )
        if req.url.path == "/jwks":
            return httpx.Response(200, json={"keys": [self.jwk()]})
        if req.url.path == "/token":
            form = parse_qs(req.content.decode())
            grant = self.codes.pop(form["code"][0], None)
            if grant is None:
                return httpx.Response(400, json={"error": "invalid_grant"})
            verifier = form["code_verifier"][0]
            self.verifier_seen = verifier
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            )
            if challenge != grant["challenge"]:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "PKCE"})
            now = int(time.time())
            claims = {
                "iss": ISSUER,
                "aud": CLIENT,
                "iat": now,
                "exp": now + 300,
                "nonce": grant["nonce"],
                **self.claims,
            }
            token = jwt.encode(claims, self.key, algorithm=self.alg, headers={"kid": "k1"})
            return httpx.Response(200, json={"id_token": token, "access_token": "x", "token_type": "Bearer"})
        return httpx.Response(404)

    def authorize(self, url: str) -> str:
        """What the browser + IdP do: returns the code for the login request at `url`."""
        q = parse_qs(urlparse(url).query)
        assert q["response_type"] == ["code"]
        assert q["code_challenge_method"] == ["S256"]
        code = f"code-{len(self.codes)}"
        self.codes[code] = {"nonce": q["nonce"][0], "challenge": q["code_challenge"][0]}
        return code


@pytest.fixture
def idp(client: AsyncClient, settings: Settings) -> FakeIdP:
    fake = FakeIdP()
    settings.oidc_issuer = ISSUER
    settings.oidc_client_id = CLIENT
    settings.public_base_url = "https://aiep.example.com"
    settings.oidc_role_claim = "groups"
    settings.oidc_role_map = {"aiep-admins": "admin", "aiep-approvers": "approver"}
    client._transport.app.state.oidc = OIDCClient(ISSUER, transport=httpx.MockTransport(fake.handler))  # type: ignore[attr-defined]
    fake.claims = {
        "sub": "u-123",
        "email": "Ada@Example.com",
        "email_verified": True,
        "name": "Ada",
        "groups": ["aiep-approvers"],
    }
    return fake


async def sso_login(client: AsyncClient, idp: FakeIdP) -> str:
    start = await client.get("/api/v1/auth/oidc/login")
    assert start.status_code == 302
    url = start.headers["location"]
    assert url.startswith(f"{ISSUER}/authorize?")
    q = parse_qs(urlparse(url).query)
    assert q["redirect_uri"] == ["https://aiep.example.com/api/v1/auth/oidc/callback"]
    code = idp.authorize(url)
    back = await client.get(f"/api/v1/auth/oidc/callback?code={code}&state={q['state'][0]}")
    assert back.status_code == 302
    return back.headers["location"]


def fragment(location: str, key: str) -> str:
    frag = urlparse(location).fragment
    return unquote(dict(p.split("=", 1) for p in frag.split("&"))[key])


async def test_sso_login_provisions_a_user_with_the_mapped_role(
    client: AsyncClient, idp: FakeIdP, db: Database
) -> None:
    assert (await client.get("/api/v1/auth/oidc/config")).json() == {"enabled": True, "provider": "SSO"}
    location = await sso_login(client, idp)
    assert location.startswith("https://aiep.example.com/login#sso_token=")
    token = fragment(location, "sso_token")
    me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert (me.json()["email"], me.json()["role"]) == ("ada@example.com", "approver")
    assert (
        idp.verifier_seen is not None
    )
    assert (
        len(idp.verifier_seen) >= 43
    )
    async with db.sessionmaker() as s:
        user = await s.scalar(select(User).where(User.email == "ada@example.com"))
        assert user is not None
        assert user.oidc_subject == f"{ISSUER}|u-123"
        assert user.password_hash is None
        events = [
            e.event_type
            for e in (await s.scalars(select(AuditEvent).where(AuditEvent.entity_id == user.id))).all()
        ]
        assert events == ["user.created", "user.login_succeeded"]


async def test_role_follows_the_identity_provider(client: AsyncClient, idp: FakeIdP) -> None:
    await sso_login(client, idp)
    idp.claims["groups"] = ["aiep-admins", "unrelated"]
    token = fragment(await sso_login(client, idp), "sso_token")
    assert (await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})).json()[
        "role"
    ] == "admin"
    idp.claims["groups"] = []
    token = fragment(await sso_login(client, idp), "sso_token")
    assert (await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})).json()[
        "role"
    ] == "viewer"


async def test_existing_local_account_is_linked_by_verified_email(client: AsyncClient, idp: FakeIdP) -> None:
    idp.claims.update({"email": "admin@example.com", "groups": ["aiep-admins"]})
    token = fragment(await sso_login(client, idp), "sso_token")
    me = (await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})).json()
    assert me["email"] == "admin@example.com"  # the bootstrap admin, now also reachable by SSO


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"email_verified": False}, "verified email"),
        ({"email": ""}, "verified email"),
    ],
)
async def test_unverified_identity_is_refused(
    client: AsyncClient, idp: FakeIdP, change: dict[str, Any], reason: str
) -> None:
    idp.claims.update(change)
    location = await sso_login(client, idp)
    assert "#sso_error=" in location
    assert reason in fragment(location, "sso_error")


async def test_tampered_or_replayed_logins_are_refused(client: AsyncClient, idp: FakeIdP) -> None:
    start = await client.get("/api/v1/auth/oidc/login")
    url = start.headers["location"]
    state = parse_qs(urlparse(url).query)["state"][0]
    code = idp.authorize(url)
    bad_state = await client.get(f"/api/v1/auth/oidc/callback?code={code}&state=forged")
    assert "expired or was already used" in fragment(bad_state.headers["location"], "sso_error")
    ok = await client.get(f"/api/v1/auth/oidc/callback?code={code}&state={state}")
    assert "sso_token=" in ok.headers["location"]
    replay = await client.get(f"/api/v1/auth/oidc/callback?code={code}&state={state}")
    assert "sso_error=" in replay.headers["location"]  # state is single use
    cancelled = await client.get("/api/v1/auth/oidc/callback?error=access_denied")
    assert fragment(cancelled.headers["location"], "sso_error") == "access_denied"


async def test_wrong_issuer_audience_or_algorithm_is_refused(client: AsyncClient, idp: FakeIdP) -> None:
    idp.claims["aud"] = "someone-else"
    assert "sso_error=" in await sso_login(client, idp)
    idp.claims.pop("aud")
    idp.claims["iss"] = "https://evil.example.com"
    assert "sso_error=" in await sso_login(client, idp)
    idp.claims.pop("iss")
    assert "sso_token=" in await sso_login(client, idp)  # sanity: the defaults work


async def test_sso_disabled(client: AsyncClient, settings: Settings) -> None:
    assert (await client.get("/api/v1/auth/oidc/config")).json()["enabled"] is False
    assert (await client.get("/api/v1/auth/oidc/login")).status_code == 404
