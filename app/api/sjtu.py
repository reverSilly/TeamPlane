"""交大专区 API：一条 cookie 接上学校 MCP，再把 18 个工具讲成中文表单。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.services.sjtu_apps import SjtuApps

router = APIRouter(prefix="/api/sjtu", tags=["sjtu"])


def service(request: Request) -> SjtuApps:
    ctx = request.app.state.ctx
    return SjtuApps(ctx.repo, ctx.settings, ctx.mcp_servers)


class ConnectBody(BaseModel):
    cookie: str = ""
    command: str = ""
    url: str = ""


class CallBody(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("")
def overview(request: Request) -> dict[str, Any]:
    return service(request).overview()


@router.post("/connect")
def connect(request: Request, body: ConnectBody) -> dict[str, Any]:
    return service(request).connect(cookie=body.cookie, command=body.command, url=body.url)


@router.post("/probe")
def probe(request: Request) -> dict[str, Any]:
    return service(request).probe()


@router.post("/call")
def call(request: Request, body: CallBody) -> dict[str, Any]:
    try:
        return service(request).call(body.tool, body.arguments)
    except KeyError as exc:
        # PermissionError / ValueError already map to 403 / 400 in app.main.
        raise HTTPException(status_code=404, detail=str(exc)) from exc
