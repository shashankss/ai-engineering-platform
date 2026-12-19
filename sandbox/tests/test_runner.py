from __future__ import annotations

import asyncio
import json
import re
import struct
from typing import Any

import httpx
import pytest

from aiep_sandbox.app import create_app
from aiep_sandbox.config import SandboxSettings
from aiep_sandbox.docker import DockerClient, DockerError, demux, split_image_ref
from aiep_sandbox.runner import InvalidWorkspace, SandboxRunner, container_name, container_spec

TOKEN = "t" * 32


def frame(stream: int, data: bytes) -> bytes:
    return bytes([stream, 0, 0, 0]) + struct.pack(">I", len(data)) + data


class FakeEngine:
    """Enough of the Docker Engine API for the runner."""

    def __init__(self) -> None:
        self.containers: dict[str, dict[str, Any]] = {}
        self.execs: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.exit_code = 0
        self.output = frame(1, b"hello\n") + frame(2, b"warn\n")
        self.images: set[str] | None = None  # None: every image is present
        self.pull_error: str | None = None
        self.create_error: tuple[int, str] | None = None

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/v1.45")
        self.calls.append((req.method, path))
        if req.method == "POST" and path == "/images/create":
            ref = req.url.params["fromImage"] + ":" + req.url.params.get("tag", "latest")
            lines: list[dict[str, Any]] = [{"status": f"Pulling from {ref}"}, {"status": "Download complete"}]
            if self.pull_error:
                lines.append({"errorDetail": {"message": self.pull_error}, "error": self.pull_error})
            elif self.images is not None:
                self.images.add(ref)
            return httpx.Response(200, content="\r\n".join(json.dumps(x) for x in lines).encode())
        if req.method == "POST" and path == "/containers/create":
            name = req.url.params["name"]
            if self.create_error:
                return httpx.Response(self.create_error[0], json={"message": self.create_error[1]})
            image = json.loads(req.content)["Image"]
            if self.images is not None and image not in self.images:
                return httpx.Response(404, json={"message": f"No such image: {image}"})
            if name in self.containers:
                return httpx.Response(409, json={"message": "conflict"})
            self.containers[name] = {"spec": json.loads(req.content), "running": False}
            return httpx.Response(201, json={"Id": "id-" + name})
        parts = path.strip("/").split("/")
        if parts[0] == "containers" and len(parts) >= 2 and parts[1] != "json":
            name = parts[1]
            c = self.containers.get(name)
            if req.method == "GET" and parts[-1] == "json":
                if c is None:
                    return httpx.Response(404, json={"message": "no such container"})
                return httpx.Response(200, json={"State": {"Running": c["running"]}})
            if req.method == "POST" and parts[-1] == "start":
                assert c is not None
                c["running"] = True
                return httpx.Response(204)
            if req.method == "DELETE":
                return (
                    httpx.Response(204) if self.containers.pop(name, None) else httpx.Response(404, json={})
                )
            if req.method == "POST" and parts[-1] == "exec":
                eid = f"e{len(self.execs)}"
                self.execs[eid] = json.loads(req.content)
                return httpx.Response(201, json={"Id": eid})
        if path == "/containers/json":
            label = json.loads(req.url.params["filters"])["label"][0]
            return httpx.Response(
                200,
                json=[
                    {"Labels": c["spec"]["Labels"], "Created": 0}
                    for c in self.containers.values()
                    if label in c["spec"]["Labels"]
                ],
            )
        if parts[0] == "exec" and parts[-1] == "start":
            return httpx.Response(200, content=self.output)
        if parts[0] == "exec" and parts[-1] == "json":
            return httpx.Response(200, json={"ExitCode": self.exit_code})
        return httpx.Response(500, json={"message": f"unexpected {req.method} {path}"})


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
def settings() -> SandboxSettings:
    return SandboxSettings(sandbox_runner_token=TOKEN, _env_file=None)


@pytest.fixture
def runner(engine: FakeEngine, settings: SandboxSettings) -> SandboxRunner:
    return SandboxRunner(DockerClient(transport=httpx.MockTransport(engine.handler)), settings)


def test_container_spec_is_locked_down(settings: SandboxSettings) -> None:
    spec = container_spec(settings, "ws-1", now=1000)
    hc = spec["HostConfig"]
    assert spec["User"] == "10001:10001"  # non-root
    assert hc["ReadonlyRootfs"] is True
    assert hc["CapDrop"] == ["ALL"]
    assert hc["SecurityOpt"] == ["no-new-privileges:true"]
    assert hc["Privileged"] is False
    assert hc["Binds"] == []  # no host paths
    # only its own workspace: a sub-path of the shared volume, never the whole volume, never the docker socket
    assert hc["Mounts"] == [
        {
            "Type": "volume",
            "Source": "aiep_workspaces",
            "Target": "/workspace",
            "VolumeOptions": {"Subpath": "ws-1", "NoCopy": True},
        }
    ]
    assert "docker.sock" not in json.dumps(spec)
    assert hc["NetworkMode"] == "aiep_sandbox"  # internal network, egress only through the proxy
    assert "HTTPS_PROXY=http://egress-proxy:3128" in spec["Env"]
    assert hc["PidsLimit"] == 256
    assert hc["Memory"] == 1024 * 1024 * 1024
    assert hc["NanoCpus"] == 10**9
    assert spec["Labels"] == {"aiep.workspace": "ws-1", "aiep.created": "1000"}


def test_gvisor_runtime_is_optional(settings: SandboxSettings) -> None:
    assert "Runtime" not in container_spec(settings, "ws-1")["HostConfig"]
    settings.sandbox_runtime = "runsc"
    assert container_spec(settings, "ws-1")["HostConfig"]["Runtime"] == "runsc"


@pytest.mark.parametrize("bad", ["", "../x", "UPPER", "a/b", "-lead", "x" * 65, "a b"])
def test_workspace_ids_are_validated(bad: str) -> None:
    with pytest.raises(InvalidWorkspace):
        container_name(bad)


async def test_ensure_is_idempotent(runner: SandboxRunner, engine: FakeEngine) -> None:
    assert await runner.ensure("ws-1") == "aiep-ws-ws-1"
    assert await runner.ensure("ws-1") == "aiep-ws-ws-1"
    assert sum(1 for m, p in engine.calls if p == "/containers/create") == 1
    assert engine.containers["aiep-ws-ws-1"]["running"] is True


async def test_ensure_pulls_the_missing_sandbox_image_once(runner: SandboxRunner, engine: FakeEngine) -> None:
    # a fresh host: the image was never pulled; two workspaces start at the same time
    engine.images = set()
    names = await asyncio.gather(runner.ensure("ws-1"), runner.ensure("ws-2"))
    assert list(names) == ["aiep-ws-ws-1", "aiep-ws-ws-2"]
    assert engine.images == {"python:3.12-slim"}
    assert sum(1 for m, p in engine.calls if p == "/images/create") == 1
    assert all(c["running"] for c in engine.containers.values())


async def test_ensure_skips_the_pull_when_the_image_exists(runner: SandboxRunner, engine: FakeEngine) -> None:
    engine.images = {"python:3.12-slim"}
    await runner.ensure("ws-1")
    assert not any(p == "/images/create" for _, p in engine.calls)


async def test_a_failed_pull_is_reported(runner: SandboxRunner, engine: FakeEngine) -> None:
    engine.images = set()
    engine.pull_error = "toomanyrequests: rate limit"
    with pytest.raises(DockerError, match=re.escape("pull python:3.12-slim failed: toomanyrequests")):
        await runner.ensure("ws-1")
    assert engine.containers == {}


async def test_other_create_errors_do_not_trigger_a_pull(runner: SandboxRunner, engine: FakeEngine) -> None:
    engine.create_error = (404, "network aiep_sandbox not found")
    with pytest.raises(DockerError, match="network aiep_sandbox not found"):
        await runner.ensure("ws-1")
    assert not any(p == "/images/create" for _, p in engine.calls)


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("python:3.12-slim", ("python", "3.12-slim")),
        ("python", ("python", "latest")),
        ("ghcr.io/org/img:1.2", ("ghcr.io/org/img", "1.2")),
        ("registry:5000/img", ("registry:5000/img", "latest")),
        ("registry:5000/img:2", ("registry:5000/img", "2")),
        ("python@sha256:" + "a" * 64, ("python@sha256:" + "a" * 64, None)),
    ],
)
def test_split_image_ref(ref: str, expected: tuple[str, str | None]) -> None:
    assert split_image_ref(ref) == expected


async def test_run_wraps_in_timeout_and_demuxes(runner: SandboxRunner, engine: FakeEngine) -> None:
    engine.exit_code = 3
    r = await runner.run("ws-1", ["pytest", "-q"], cwd="/workspace/app", timeout=60)
    assert (r.exit_code, r.stdout, r.stderr, r.timed_out) == (3, "hello\n", "warn\n", False)
    spec = engine.execs["e0"]
    assert spec["Cmd"] == ["timeout", "-s", "KILL", "60", "pytest", "-q"]
    assert spec["WorkingDir"] == "/workspace/app"


@pytest.mark.parametrize("cwd", ["/", "/etc", "/workspace/../etc", "/workspacex"])
async def test_run_refuses_cwd_outside_workspace(runner: SandboxRunner, cwd: str) -> None:
    with pytest.raises(ValueError, match="inside /workspace"):
        await runner.run("ws-1", ["ls"], cwd=cwd)


async def test_timeout_is_capped(
    runner: SandboxRunner, engine: FakeEngine, settings: SandboxSettings
) -> None:
    await runner.run("ws-1", ["sleep", "10000"], timeout=99999)
    assert engine.execs["e0"]["Cmd"][3] == str(settings.command_timeout_max_seconds)


async def test_reap_removes_expired_only(runner: SandboxRunner, engine: FakeEngine) -> None:
    await runner.ensure("old")
    engine.containers["aiep-ws-old"]["spec"]["Labels"]["aiep.created"] = "0"
    await runner.ensure("new")
    engine.containers["aiep-ws-new"]["spec"]["Labels"]["aiep.created"] = "100000"
    assert await runner.reap(now=100000 + 60) == 1
    assert set(engine.containers) == {"aiep-ws-new"}


def test_demux_splits_streams() -> None:
    assert demux(frame(1, b"a") + frame(2, b"b") + frame(1, b"c")) == (b"ac", b"b")


async def test_output_is_truncated_to_the_tail(engine: FakeEngine, settings: SandboxSettings) -> None:
    settings.output_limit_bytes = 10
    engine.output = frame(1, b"0123456789" * 5)
    r = await SandboxRunner(DockerClient(transport=httpx.MockTransport(engine.handler)), settings).run(
        "ws-1", ["yes"]
    )
    assert r.truncated
    assert r.stdout == "0123456789"


async def test_api_requires_token_and_runs(engine: FakeEngine, settings: SandboxSettings) -> None:
    app = create_app(settings, DockerClient(transport=httpx.MockTransport(engine.handler)), reaper=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://r") as c:
        assert (await c.put("/v1/workspaces/ws-1")).status_code == 401
        assert (
            await c.put("/v1/workspaces/ws-1", headers={"Authorization": "Bearer wrong"})
        ).status_code == 401
        h = {"Authorization": f"Bearer {TOKEN}"}
        assert (await c.put("/v1/workspaces/ws-1", headers=h)).json() == {"container": "aiep-ws-ws-1"}
        r = await c.post("/v1/workspaces/ws-1/exec", headers=h, json={"argv": ["python", "-V"]})
        assert r.status_code == 200
        assert r.json()["stdout"] == "hello\n"
        bad = await c.post("/v1/workspaces/ws-1/exec", headers=h, json={"argv": ["ls"], "cwd": "/etc"})
        assert bad.status_code == 422
        assert (await c.put("/v1/workspaces/..", headers=h)).status_code in (404, 422)
        assert (await c.delete("/v1/workspaces/ws-1", headers=h)).json() == {"removed": True}
