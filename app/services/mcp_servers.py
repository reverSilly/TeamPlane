"""MCP client management: real connections, real tool lists.

The database has carried `mcp_servers` and `mcp_tool_cache` since v0.7 but
nothing ever connected, so the console could only show what someone typed in.
This service closes the loop:

* `probe()` opens a real session (streamable HTTP / SSE / stdio), calls
  `list_tools` and caches the result, so the panel shows the tools a server
  actually exposes;
* `call_tool()` invokes one tool with real arguments and returns the raw
  result, which is what the workbench needs to treat MCP as just another tool
  source.

Transport notes worth keeping: the async MCP client is run through
`asyncio.run` inside a *sync* function, and the API routes that call it are
declared `def` so FastAPI puts them on a worker thread. Calling this from an
async def would fail with a running-loop error.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

from app.repository import Repository
from app.utils import iso, utcnow

CONNECT_TIMEOUT = 20.0


class MCPUnavailable(RuntimeError):
    """Raised when the mcp package or a transport is missing."""


def _import_client():
    try:
        from mcp import ClientSession, StdioServerParameters  # noqa: F401
        from mcp.client.stdio import stdio_client  # noqa: F401
        from mcp.client.sse import sse_client  # noqa: F401
        from mcp.client.streamable_http import streamable_http_client  # noqa: F401
    except Exception as exc:  # pragma: no cover - dependency gate
        raise MCPUnavailable(f"未安装 mcp 客户端依赖：{exc}") from exc
    return True


def _error_text(exc: BaseException, *, fallback: str = "") -> str:
    """Turn nested ExceptionGroups into the one message a user can act on.

    asyncio/anyio wrap the real failure several levels deep, so a naive str()
    gives "unhandled errors in a TaskGroup" — useless in the settings panel.
    """
    queue: list[BaseException] = [exc]
    seen: set[int] = set()
    innermost = ""
    while queue:
        current = queue.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        children = list(getattr(current, "exceptions", []) or [])
        if children:
            queue.extend(children)
            continue
        text = str(current).strip()
        if text:
            label = current.__class__.__name__
            innermost = text if text.lower().startswith(label.lower()) else f"{label}: {text}"
        for linked in (current.__cause__, current.__context__):
            if linked is not None:
                queue.append(linked)
    return (innermost or str(exc).strip() or fallback or exc.__class__.__name__)[:400]


@contextlib.asynccontextmanager
async def _session(server: dict[str, Any]):
    """Open an MCP ClientSession for one configured server."""
    _import_client()
    from mcp import ClientSession, StdioServerParameters

    transport = (server.get("transport") or "http").lower()
    headers = server.get("headers") or {}
    if isinstance(headers, str):
        headers = json.loads(headers or "{}")
    url = server.get("url") or ""

    if transport in ("http", "streamable_http", "streamable-http"):
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        client = create_mcp_http_client(headers=headers or None, timeout=None)
        # 不同 mcp 版本这里 yield 2 个或 3 个流（第三项是 session id 回调），
        # 直接按位置取前两个，避免 "not enough values to unpack"。
        async with streamable_http_client(url, http_client=client) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
        return

    if transport == "sse":
        from mcp.client.sse import sse_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        def factory(**kwargs):
            return create_mcp_http_client(headers=headers or None, **kwargs)

        async with sse_client(url, httpx_client_factory=factory) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
        return

    if transport == "stdio":
        args = server.get("args") or []
        if isinstance(args, str):
            args = json.loads(args or "[]")
        env = server.get("env") or {}
        if isinstance(env, str):
            env = json.loads(env or "{}")
        params = StdioServerParameters(
            command=server.get("command") or "",
            args=list(args),
            env=dict(env) or None,
        )
        from mcp.client.stdio import stdio_client

        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
        return

    raise ValueError(f"不支持的传输方式：{transport}")


def _tool_row(tool: Any) -> dict[str, Any]:
    return {
        "name": getattr(tool, "name", ""),
        "description": getattr(tool, "description", "") or "",
        "input_schema": getattr(tool, "inputSchema", None) or {},
    }


def _render(result: Any) -> dict[str, Any]:
    """Flatten a CallToolResult into something a browser can show."""
    parts: list[str] = []
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if text:
            parts.append(str(text))
            continue
        parts.append(f"[{getattr(item, 'type', 'content')}]")
    return {
        "is_error": bool(getattr(result, "is_error", False)),
        "text": "\n".join(parts),
        "structured": getattr(result, "structured_content", None),
    }


class MCPService:
    """Catalogue + live connection layer for MCP servers."""

    def __init__(self, repository: Repository):
        self.repo = repository

    # ------------------------------------------------------------- catalogue
    def list(self) -> list[dict[str, Any]]:
        return [self._view(row) for row in self.repo.list_mcp_servers()]

    def get(self, server_id: str) -> dict[str, Any]:
        return self._view(self.repo.require_mcp_server(server_id))

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("MCP 服务需要一个名字")
        if self.repo.mcp_server_by_name(name) is not None:
            raise ValueError(f"MCP 名称已存在：{name}")
        transport = str(payload.get("transport") or "http")
        if transport not in ("http", "sse", "stdio"):
            raise ValueError("transport 只能是 http / sse / stdio")
        if transport == "stdio" and not payload.get("command"):
            raise ValueError("stdio 传输必须填写启动命令")
        if transport != "stdio" and not payload.get("url"):
            raise ValueError("远程传输必须填写 URL")
        row = self.repo.add_mcp_server(
            name=name,
            zone=str(payload.get("zone") or "custom"),
            transport=transport,
            url=str(payload.get("url") or ""),
            command=str(payload.get("command") or ""),
            args=[str(a) for a in (payload.get("args") or [])],
            env={str(k): str(v) for k, v in (payload.get("env") or {}).items()},
            headers={str(k): str(v) for k, v in (payload.get("headers") or {}).items()},
            tool_allowlist=[str(t) for t in (payload.get("tool_allowlist") or [])],
            enabled=bool(payload.get("enabled", True)),
            builtin=False,
        )
        return self._view(row)

    # 改了连接方式，旧工具清单就不再有意义：不清掉的话界面会拿上一次的缓存
    # 冒充「已探测 N 个」，点进工具又全部失败。
    _ENDPOINT_KEYS = ("transport", "url", "command", "args_json", "env_json", "headers_json")

    def update(self, server_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        before = self.repo.require_mcp_server(server_id)
        fields: dict[str, Any] = {}
        for key in ("name", "zone", "transport", "url", "command", "enabled"):
            if key in payload and payload[key] is not None:
                fields[key] = payload[key]
        for key in ("args", "env", "headers", "tool_allowlist"):
            if key in payload and payload[key] is not None:
                fields[key + "_json"] = payload[key]
        changed = any(
            fields.get(key) != before.get(key)
            for key in self._ENDPOINT_KEYS
            if key in fields
        )
        row = self.repo.update_mcp_server(server_id, **fields)
        if changed:
            self.repo.cache_mcp_tools(server_id, [])
        return self._view(row)

    def delete(self, server_id: str) -> None:
        row = self.repo.require_mcp_server(server_id)
        if row.get("builtin"):
            raise PermissionError("内置 MCP 服务不能删除，可以停用")
        self.repo.delete_mcp_server(server_id)

    def tools(self, server_id: str) -> list[dict[str, Any]]:
        return self.repo.list_mcp_tools(server_id)

    # ------------------------------------------------------------- live calls
    def probe(self, server_id: str) -> dict[str, Any]:
        """Connect, list tools, cache them, and record the outcome on the row."""
        row = self.repo.require_mcp_server(server_id)
        try:
            tools = asyncio.run(self._list_tools(row))
        except Exception as exc:
            message = _error_text(exc)
            self.repo.update_mcp_server(server_id, status="error", last_error=message)
            return {"ok": False, "error": message, "tools": [], "checked_at": iso(utcnow())}
        self.repo.cache_mcp_tools(server_id, tools)
        self.repo.update_mcp_server(server_id, status="ok", last_error="")
        return {
            "ok": True,
            "error": "",
            "tools": tools,
            "checked_at": iso(utcnow()),
        }

    async def _list_tools(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        async with _session(row) as session:
            result = await asyncio.wait_for(session.list_tools(), CONNECT_TIMEOUT)
            return [_tool_row(tool) for tool in result.tools]

    def call_tool(self, server_id: str, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        row = self.repo.require_mcp_server(server_id)
        allowlist = row.get("tool_allowlist") or []
        if allowlist and tool_name not in allowlist:
            raise PermissionError(f"工具 {tool_name} 不在该服务的白名单里")
        try:
            return asyncio.run(self._call(row, tool_name, arguments or {}))
        except Exception as exc:
            message = _error_text(exc)
            self.repo.update_mcp_server(server_id, status="error", last_error=message)
            raise ValueError(f"MCP 调用失败：{message}") from exc

    async def _call(self, row: dict[str, Any], tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        async with _session(row) as session:
            result = await asyncio.wait_for(
                session.call_tool(tool_name, arguments), CONNECT_TIMEOUT
            )
            return {"tool": tool_name, **_render(result)}

    # ------------------------------------------------------------- by name
    def by_name(self, name: str) -> dict[str, Any]:
        wanted = (name or "").strip()
        row = self.repo.mcp_server_by_name(wanted) if wanted else None
        if row is None:
            known = [r["name"] for r in self.repo.list_mcp_servers()]
            raise KeyError(f"没有名为 {wanted or '(空)'} 的 MCP 服务；已有：{', '.join(known) or '无'}")
        return row

    def call_by_name(self, name: str, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Agent-facing entry point: reach a server by its human name."""
        row = self.by_name(name)
        if not row.get("enabled"):
            raise PermissionError(f"MCP 服务 {row['name']} 已停用")
        return self.call_tool(row["id"], tool, arguments or {})

    # ---------------------------------------------------------------- helper
    def _view(self, row: dict[str, Any]) -> dict[str, Any]:
        tools = self.repo.list_mcp_tools(row["id"])
        return {
            "id": row["id"],
            "name": row["name"],
            "zone": row.get("zone", "custom"),
            "transport": row.get("transport", "http"),
            "url": row.get("url", ""),
            "command": row.get("command", ""),
            "args": row.get("args") or [],
            "env_keys": sorted((row.get("env") or {}).keys()),
            "header_keys": sorted((row.get("headers") or {}).keys()),
            "tool_allowlist": row.get("tool_allowlist") or [],
            "enabled": bool(row.get("enabled")),
            "status": row.get("status") or "unknown",
            "last_error": row.get("last_error") or "",
            "builtin": bool(row.get("builtin")),
            "tools": [
                {
                    "name": t["tool_name"],
                    "description": t.get("description") or "",
                    "schema": t.get("schema") or {},
                }
                for t in tools
            ],
            "tool_count": len(tools),
        }
