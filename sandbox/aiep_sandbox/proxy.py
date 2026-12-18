"""Egress allow-list proxy: the only way out of the sandbox network.

Accepts HTTP `CONNECT host:port` (what pip, npm and git use through HTTPS_PROXY) for allow-listed hosts and
ports,
and refuses everything else with 403, including plain-HTTP forwarding. A host matches an entry exactly or as a
subdomain of it. Every decision is logged (host, port, allowed). TLS is not intercepted.
"""

from __future__ import annotations

import asyncio
import contextlib

import structlog

log = structlog.get_logger(__name__)
MAX_HEADER = 16 * 1024
IDLE_TIMEOUT = 300.0


def allowed(host: str, port: int, hosts: list[str], ports: set[int]) -> bool:
    host = host.strip().lower().rstrip(".")
    if port not in ports or not host:
        return False
    return any(host == h or host.endswith("." + h) for h in hosts)


def parse_connect(head: bytes) -> tuple[str, int] | None:
    """`CONNECT host:port HTTP/1.1` -> (host, port); None for anything else."""
    try:
        line = head.split(b"\r\n", 1)[0].decode("ascii")
    except UnicodeDecodeError:
        return None
    parts = line.split(" ")
    if len(parts) != 3 or parts[0] != "CONNECT" or not parts[2].startswith("HTTP/"):
        return None
    host, sep, port = parts[1].rpartition(":")
    if not sep or not port.isdigit():
        return None
    host = host.strip("[]")
    return (host, int(port)) if host else None


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await asyncio.wait_for(reader.read(65536), IDLE_TIMEOUT)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (TimeoutError, ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


class EgressProxy:
    def __init__(self, hosts: list[str], ports: set[int]) -> None:
        self.hosts = hosts
        self.ports = ports

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ConnectionError):
            writer.close()
            return
        target = parse_connect(head)
        if target is None or not allowed(*target, self.hosts, self.ports):
            log.info(
                "egress_denied",
                host=target[0] if target else None,
                port=target[1] if target else None,
                peer=str(peer[0]) if peer else None,
            )
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            with contextlib.suppress(Exception):
                await writer.drain()
            writer.close()
            return
        host, port = target
        try:
            up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(host, port), 15)
        except (OSError, TimeoutError):
            log.info("egress_upstream_failed", host=host, port=port)
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            with contextlib.suppress(Exception):
                await writer.drain()
            writer.close()
            return
        log.info("egress_allowed", host=host, port=port)
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()
        await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))

    async def serve(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self.handle, host, port, limit=MAX_HEADER)


def main() -> None:
    from aiep_sandbox.config import SandboxSettings
    from aiep_sandbox.logs import configure_logging

    s = SandboxSettings()
    configure_logging(s.log_level, [])

    async def run() -> None:
        server = await EgressProxy(s.allow_hosts(), s.allow_ports()).serve(s.host, s.proxy_port)
        log.info("egress_proxy_listening", port=s.proxy_port, hosts=len(s.allow_hosts()))
        async with server:
            await server.serve_forever()

    asyncio.run(run())


if __name__ == "__main__":
    main()
