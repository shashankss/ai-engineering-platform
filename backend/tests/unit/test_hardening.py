"""Phase 7 hardening: login throttling, security headers, secrets from files."""

from __future__ import annotations

from pathlib import Path

from httpx import AsyncClient
from pydantic import SecretStr

from app.core.config import Settings
from tests.conftest import PASSWORD


async def test_login_is_throttled_per_email(client: AsyncClient, settings: Settings) -> None:
    settings.login_max_failures = 3
    for _ in range(3):
        r = await client.post("/api/v1/auth/login", json={"email": "admin@example.com", "password": "wrong"})
        assert r.status_code == 401
    r = await client.post("/api/v1/auth/login", json={"email": "admin@example.com", "password": PASSWORD})
    assert r.status_code == 429  # blocked even with the right password, until the window passes
    assert int(r.headers["Retry-After"]) > 0
    other = await client.post(
        "/api/v1/auth/login", json={"email": "ADMIN@example.com ", "password": PASSWORD}
    )
    assert other.status_code == 429  # same account, different spelling


async def test_success_resets_the_email_counter_not_the_ip_counter(
    client: AsyncClient, settings: Settings
) -> None:
    settings.login_max_failures = 3
    bad = {"email": "admin@example.com", "password": "wrong"}
    for _ in range(2):
        await client.post("/api/v1/auth/login", json=bad)
    ok = await client.post("/api/v1/auth/login", json={"email": "admin@example.com", "password": PASSWORD})
    assert ok.status_code == 200  # the email counter is reset
    assert (await client.post("/api/v1/auth/login", json=bad)).status_code == 401
    # ...but the client IP has now failed 3 times: one address cannot spray passwords across accounts
    spray = {"email": "someone-else@example.com", "password": "wrong"}
    assert (await client.post("/api/v1/auth/login", json=spray)).status_code == 429


async def test_security_headers(
    client: AsyncClient, admin_headers: dict[str, str], settings: Settings
) -> None:
    r = await client.get("/api/v1/projects", headers=admin_headers)
    h = r.headers
    assert h["X-Frame-Options"] == "DENY"
    assert h["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert h["Cache-Control"] == "no-store"
    assert h["Referrer-Policy"] == "no-referrer"
    assert "Strict-Transport-Security" not in h
    settings.hsts_enabled = True
    r = await client.get("/api/v1/health/live")
    assert r.headers["Strict-Transport-Security"].startswith("max-age=31536000")
    docs = await client.get("/api/v1/docs")
    assert "Content-Security-Policy" not in docs.headers  # Swagger UI needs its CDN assets


def test_secrets_from_files(tmp_path: Path) -> None:
    (tmp_path / "jwt_secret").write_text("s" * 40)
    (tmp_path / "github_token").write_text("github_pat_from_file")
    s = Settings(_env_file=None, _secrets_dir=tmp_path)  # type: ignore[call-arg]
    assert s.jwt_secret.get_secret_value() == "s" * 40
    assert s.github_token.get_secret_value() == "github_pat_from_file"
    env_wins = Settings(_env_file=None, _secrets_dir=tmp_path, jwt_secret=SecretStr("x" * 40))  # type: ignore[call-arg]
    assert env_wins.jwt_secret.get_secret_value() == "x" * 40
