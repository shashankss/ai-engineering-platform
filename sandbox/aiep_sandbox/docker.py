"""Minimal async Docker Engine API client over the unix socket (only what the runner needs)."""

from __future__ import annotations

import asyncio
import json
import struct
from dataclasses import dataclass
from typing import Any

import httpx

API = "/v1.45"  # volume sub-paths need Engine API >= 1.45 (Docker 26)


class DockerError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"docker {status}: {message}")
        self.status = status


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool


def demux(raw: bytes) -> tuple[bytes, bytes]:
    """Split Docker's multiplexed attach stream (8-byte frame headers) into stdout and stderr."""
    out, err = bytearray(), bytearray()
    i = 0
    while i + 8 <= len(raw):
        stream, size = raw[i], struct.unpack(">I", raw[i + 4 : i + 8])[0]
        chunk = raw[i + 8 : i + 8 + size]
        (err if stream == 2 else out).extend(chunk)
        i += 8 + size
    return bytes(out), bytes(err)


class _Tail:
    """Keeps the last `limit` bytes of each stream while reading frames incrementally."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.buf = bytearray()
        self.out = bytearray()
        self.err = bytearray()
        self.truncated = False

    def feed(self, data: bytes) -> None:
        self.buf.extend(data)
        while len(self.buf) >= 8:
            size = struct.unpack(">I", self.buf[4:8])[0]
            if len(self.buf) < 8 + size:
                return
            target = self.err if self.buf[0] == 2 else self.out
            target.extend(self.buf[8 : 8 + size])
            del self.buf[: 8 + size]
            for t in (self.out, self.err):
                if len(t) > self.limit:
                    del t[: len(t) - self.limit]
                    self.truncated = True


def split_image_ref(ref: str) -> tuple[str, str | None]:
    """`python:3.12-slim` -> ("python", "3.12-slim"). A registry port or a digest is not taken for a tag."""
    if "@" in ref:
        return ref, None  # pinned by digest: pull exactly that
    name, sep, tag = ref.rpartition(":")
    if not sep or "/" in tag:  # no tag, or the colon belongs to a registry host:port
        return ref, "latest"
    return name, tag


def is_missing_image(exc: DockerError) -> bool:
    """Container create fails with 404 "No such image" when the image is not on the host."""
    return exc.status == 404 and "no such image" in str(exc).lower()


class DockerClient:
    def __init__(
        self, socket_path: str = "/var/run/docker.sock", transport: httpx.AsyncBaseTransport | None = None
    ):
        self._http = httpx.AsyncClient(
            transport=transport or httpx.AsyncHTTPTransport(uds=socket_path),
            base_url="http://docker" + API,
            timeout=httpx.Timeout(30.0, read=None),
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        resp = await self._http.request(method, path, **kw)
        if resp.status_code >= 400:
            try:
                message = str(resp.json().get("message", resp.text))
            except ValueError:
                message = resp.text
            raise DockerError(resp.status_code, message[:500])
        return resp

    async def inspect(self, name: str) -> dict[str, Any] | None:
        try:
            return dict((await self._call("GET", f"/containers/{name}/json")).json())
        except DockerError as exc:
            if exc.status == 404:
                return None
            raise

    async def create(self, name: str, spec: dict[str, Any]) -> str:
        resp = await self._call("POST", "/containers/create", params={"name": name}, json=spec)
        return str(resp.json()["Id"])

    async def pull(self, ref: str) -> None:
        """Pull an image. The Engine streams JSON progress lines and reports failures inside the stream
        (still HTTP 200), so the whole stream is read and checked."""
        image, tag = split_image_ref(ref)
        params = {"fromImage": image, **({"tag": tag} if tag else {})}
        async with self._http.stream("POST", "/images/create", params=params) as resp:
            if resp.status_code >= 400:
                raise DockerError(resp.status_code, (await resp.aread()).decode(errors="replace")[:500])
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("error") or event.get("errorDetail"):
                    detail = event.get("error") or (event.get("errorDetail") or {}).get("message", "")
                    raise DockerError(500, f"pull {ref} failed: {detail}"[:500])

    async def start(self, name: str) -> None:
        await self._call("POST", f"/containers/{name}/start")  # 304 (already running) is not an error

    async def remove(self, name: str) -> bool:
        try:
            await self._call("DELETE", f"/containers/{name}", params={"force": "true", "v": "false"})
        except DockerError as exc:
            if exc.status == 404:
                return False
            raise
        return True

    async def list_containers(self, label: str) -> list[dict[str, Any]]:
        resp = await self._call(
            "GET", "/containers/json", params={"all": "true", "filters": json.dumps({"label": [label]})}
        )
        return list(resp.json())

    async def exec(
        self,
        name: str,
        argv: list[str],
        *,
        cwd: str,
        env: dict[str, str] | None = None,
        user: str | None = None,
        timeout: float,
        limit: int,
    ) -> ExecResult:
        spec: dict[str, Any] = {
            "AttachStdout": True,
            "AttachStderr": True,
            "Cmd": argv,
            "WorkingDir": cwd,
            "Env": [f"{k}={v}" for k, v in (env or {}).items()],
        }
        if user:
            spec["User"] = user
        exec_id = (await self._call("POST", f"/containers/{name}/exec", json=spec)).json()["Id"]
        tail = _Tail(limit)

        async def read() -> None:
            async with self._http.stream(
                "POST", f"/exec/{exec_id}/start", json={"Detach": False, "Tty": False}
            ) as resp:
                if resp.status_code >= 400:
                    raise DockerError(resp.status_code, (await resp.aread()).decode(errors="replace")[:500])
                async for chunk in resp.aiter_bytes():
                    tail.feed(chunk)

        # The command itself is wrapped in `timeout` by the runner; this is a backstop for a stuck stream.
        await asyncio.wait_for(read(), timeout=timeout + 30)
        info = (await self._call("GET", f"/exec/{exec_id}/json")).json()
        code = info.get("ExitCode")
        return ExecResult(
            exit_code=int(code) if code is not None else -1,
            stdout=tail.out.decode(errors="replace"),
            stderr=tail.err.decode(errors="replace"),
            truncated=tail.truncated,
        )
