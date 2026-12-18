from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from aiep_sandbox.proxy import EgressProxy, allowed, parse_connect

HOSTS = ["pypi.org", "github.com"]


@pytest.mark.parametrize(
    ("host", "port", "ok"),
    [
        ("pypi.org", 443, True),
        ("files.pypi.org", 443, True),
        ("PyPI.org.", 443, True),
        ("pypi.org", 80, False),
        ("evilpypi.org", 443, False),
        ("pypi.org.evil.com", 443, False),
        ("example.com", 443, False),
        ("", 443, False),
    ],
)
def test_allow_list(host: str, port: int, ok: bool) -> None:
    assert allowed(host, port, HOSTS, {443}) is ok


def test_parse_connect() -> None:
    assert parse_connect(b"CONNECT pypi.org:443 HTTP/1.1\r\nHost: x\r\n\r\n") == ("pypi.org", 443)
    assert parse_connect(b"CONNECT [::1]:443 HTTP/1.1\r\n\r\n") == ("::1", 443)
    assert parse_connect(b"GET http://pypi.org/ HTTP/1.1\r\n\r\n") is None
    assert parse_connect(b"CONNECT pypi.org HTTP/1.1\r\n\r\n") is None


@pytest.fixture
async def upstream() -> AsyncIterator[int]:
    async def echo(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        data = await r.read(100)
        w.write(b"echo:" + data)
        await w.drain()
        w.close()

    server = await asyncio.start_server(echo, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        yield port


async def _through_proxy(proxy_port: int, target: str) -> bytes:
    r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
    w.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    await w.drain()
    status = await r.readuntil(b"\r\n\r\n")
    if b" 200 " not in status:
        w.close()
        return status
    w.write(b"ping")
    await w.drain()
    body = await r.read(100)
    w.close()
    return body


async def test_proxy_tunnels_allowed_and_refuses_the_rest(upstream: int) -> None:
    proxy = EgressProxy(["127.0.0.1"], {upstream})
    server = await proxy.serve("127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        assert await _through_proxy(port, f"127.0.0.1:{upstream}") == b"echo:ping"
        assert b"403" in await _through_proxy(port, f"localhost:{upstream}")  # host not on the list
        assert b"403" in await _through_proxy(port, "127.0.0.1:1")  # port not on the list
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(b"GET http://127.0.0.1/ HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")  # plain HTTP forwarding
        await w.drain()
        assert b"403" in await r.read(100)
        w.close()
