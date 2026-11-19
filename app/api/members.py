from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.schemas import CopilotMessage, InterventionAck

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


@router.get("/projects/{project_id}/members/{member_id}/messages")
def list_member_messages(
    project_id: str, member_id: str, request: Request, unread_only: bool = True
) -> dict[str, Any]:
    """Pull messages visible to this member (for Web UI or user-agent MCP)."""
    repo = ctx(request).repo
    member = repo.require_member(member_id)
    if member["project_id"] != project_id:
        raise HTTPException(status_code=403, detail="member does not belong to this project")
    items = repo.list_interventions(project_id, member_id=member_id)
    visible = [
        item
        for item in items
        if item.get("disclosure", {}).get("member_visible", True)
        and (not unread_only or item.get("status") != "acknowledged")
    ]
    return {"member_id": member_id, "messages": visible}


@router.post("/interventions/{intervention_id}/ack")
def acknowledge_intervention(
    intervention_id: str, body: InterventionAck, request: Request
) -> dict[str, Any]:
    repo = ctx(request).repo
    item = repo.require_intervention(intervention_id)
    if item.get("member_id") and item["member_id"] != body.member_id:
        raise HTTPException(status_code=403, detail="cannot acknowledge another member's message")
    repo._write(
        "UPDATE interventions SET status = 'acknowledged' WHERE id = ?",
        (intervention_id,),
    )
    updated = repo.require_intervention(intervention_id)
    repo.add_event(
        project_id=item["project_id"],
        event_type="intervention.acknowledged",
        actor=f"human:{body.member_id}",
        payload={"intervention_id": intervention_id, "note": body.note},
    )
    return updated
