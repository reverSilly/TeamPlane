"""Settings-side API: plugins (delivery channels) and MCP servers.

Kept in one module because the settings panel loads them together and they
share the same shape: a catalogue plus a live "test it" button.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.agents.registry import list_agents

router = APIRouter(prefix="/api", tags=["tools"])


def ctx(request: Request):
    return request.app.state.ctx


class PluginBody(BaseModel):
    name: str = ""
    kind: str = "channel"
    label: str = ""
    description: str = ""
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)


class PluginPatch(BaseModel):
    label: str | None = None
    description: str | None = None
    enabled: bool | None = None
    config: dict[str, Any] | None = None


class MCPServerBody(BaseModel):
    name: str = ""
    zone: str = "custom"
    transport: str = "http"
    url: str = ""
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    tool_allowlist: list[str] = Field(default_factory=list)
    enabled: bool = True


class MCPServerPatch(BaseModel):
    name: str | None = None
    zone: str | None = None
    transport: str | None = None
    url: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    headers: dict[str, str] | None = None
    tool_allowlist: list[str] | None = None
    enabled: bool | None = None


class CallToolBody(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------- plugins
@router.get("/plugins")
def list_plugins(request: Request) -> dict[str, Any]:
    return {"plugins": ctx(request).plugins.list()}


@router.post("/plugins")
def create_plugin(body: PluginBody, request: Request) -> dict[str, Any]:
    return {"plugin": ctx(request).plugins.create(body.model_dump())}


@router.patch("/plugins/{plugin_id}")
def update_plugin(plugin_id: str, body: PluginPatch, request: Request) -> dict[str, Any]:
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    return {"plugin": ctx(request).plugins.update(plugin_id, fields)}


@router.delete("/plugins/{plugin_id}")
def delete_plugin(plugin_id: str, request: Request) -> dict[str, Any]:
    ctx(request).plugins.delete(plugin_id)
    return {"deleted": plugin_id}


@router.post("/plugins/{plugin_id}/test")
def test_plugin(plugin_id: str, request: Request, member_id: str | None = None) -> dict[str, Any]:
    return ctx(request).plugins.test(plugin_id, member_id=member_id)


# --------------------------------------------------------------- mcp servers
@router.get("/mcp/servers")
def list_mcp_servers(request: Request) -> dict[str, Any]:
    return {"servers": ctx(request).mcp_servers.list()}


@router.post("/mcp/servers")
def create_mcp_server(body: MCPServerBody, request: Request) -> dict[str, Any]:
    return {"server": ctx(request).mcp_servers.create(body.model_dump())}


@router.patch("/mcp/servers/{server_id}")
def update_mcp_server(server_id: str, body: MCPServerPatch, request: Request) -> dict[str, Any]:
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    return {"server": ctx(request).mcp_servers.update(server_id, fields)}


@router.delete("/mcp/servers/{server_id}")
def delete_mcp_server(server_id: str, request: Request) -> dict[str, Any]:
    ctx(request).mcp_servers.delete(server_id)
    return {"deleted": server_id}


@router.post("/mcp/servers/{server_id}/probe")
def probe_mcp_server(server_id: str, request: Request) -> dict[str, Any]:
    """Connect for real and cache the tool list (blocking; runs on a worker thread)."""
    return ctx(request).mcp_servers.probe(server_id)


@router.get("/mcp/servers/{server_id}/tools")
def list_mcp_tools(server_id: str, request: Request) -> dict[str, Any]:
    context = ctx(request)
    context.repo.require_mcp_server(server_id)
    return {"tools": context.mcp_servers.tools(server_id)}


@router.post("/mcp/servers/{server_id}/tools/{tool_name}")
def call_mcp_tool(
    server_id: str, tool_name: str, body: CallToolBody, request: Request
) -> dict[str, Any]:
    return {"result": ctx(request).mcp_servers.call_tool(server_id, tool_name, body.arguments)}


# ---------------------------------------------------------------- system info
@router.get("/runtime")
def runtime_info(request: Request) -> dict[str, Any]:
    """What the settings panel needs to explain itself honestly."""
    context = ctx(request)
    settings = context.settings
    return {
        "version": settings.version,
        "llm": {
            "enabled": bool(context.llm.enabled),
            "model": context.llm.model_name,
            "base_url": getattr(settings, "llm_base_url", "") or "",
            # 说清楚钱走谁：交大网关还是自建/官方地址。模型名 deepseek-chat 只是
            # 网关上的模型 id，不代表请求发到了 DeepSeek 官方账户。
            "gateway": "sjtu" if settings.is_sjtu_gateway else "custom",
            # 只露最后 4 位：足够让人认出「这是交大的 key 还是我自己的 key」，
            # 又不至于把密钥本身写进日志或截图。
            "key_hint": (
                f"...{(settings.llm_api_key or '')[-4:]}"
                if settings.llm_api_key
                else None
            ),
            "reasoning_model": settings.reasoning_model,
            "fallback": (
                {
                    "model": settings.llm_fallback_model,
                    "base_url": settings.llm_fallback_base_url or settings.llm_base_url,
                }
                if settings.llm_fallback_model
                else None
            ),
        },
        "paths": {
            "artifact_dir": str(settings.artifact_dir),
            "export_dir": str(settings.export_dir),
            "db_path": str(settings.db_path),
        },
        "demo": {"mode": settings.demo_mode, "seed": settings.demo_seed},
        "counts": {
            "skills": len(context.skills.list()),
            "plugins": len(context.plugins.list()),
            "mcp_servers": len(context.mcp_servers.list()),
            "agents": len(list_agents()),
        },
    }
