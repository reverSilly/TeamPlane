from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from app.schemas import CopilotMessage

router = APIRouter(prefix="/api", tags=["members"])


def ctx(request: Request):
    return request.app.state.ctx


@router.get("/projects/{project_id}/members/{member_id}/workspace")
def workspace(project_id: str, member_id: str, request: Request) -> dict[str, Any]:
    return ctx(request).dashboard.member(project_id, member_id)


@router.post("/projects/{project_id}/members/{member_id}/copilot")
def member_copilot(
    project_id: str, member_id: str, body: CopilotMessage, request: Request
) -> dict[str, Any]:
    return ctx(request).copilot.member_reply(project_id, member_id, body.message)
