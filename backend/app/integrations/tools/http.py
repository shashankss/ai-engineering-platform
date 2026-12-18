"""HTTP adapter for the MCP gateway's workspace admin API (internal tools network, admin bearer token)."""

from __future__ import annotations

import httpx

from app.integrations.tools.port import ToolsUnavailable


class GatewayWorkspaces:
    def __init__(self, base_url: str, admin_token: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {admin_token}"},
            timeout=httpx.Timeout(30.0, read=600.0),  # a first clone can take a while
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def prepare(self, key: str, repo: str, base_branch: str, branch: str) -> str:
        try:
            resp = await self._http.post(
                "/admin/workspaces",
                json={"workspace_id": key, "repo": repo, "base_branch": base_branch, "branch": branch},
            )
        except httpx.TransportError as exc:
            raise ToolsUnavailable(f"MCP gateway unreachable: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            detail = _detail(resp)
            # 422: invalid request (permanent); 401: misconfigured token; 5xx/502: clone/sandbox trouble
            raise ToolsUnavailable(
                f"workspace prepare failed ({resp.status_code}): {detail}", retryable=resp.status_code >= 500
            )
        return str(resp.json()["head_sha"])

    async def destroy(self, key: str) -> None:
        try:
            resp = await self._http.delete(f"/admin/workspaces/{key}")
        except httpx.TransportError as exc:
            raise ToolsUnavailable(f"MCP gateway unreachable: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise ToolsUnavailable(f"workspace destroy failed ({resp.status_code}): {_detail(resp)}")


def _detail(resp: httpx.Response) -> str:
    try:
        return str(resp.json().get("detail", ""))[:500]
    except ValueError:
        return resp.text[:300]
