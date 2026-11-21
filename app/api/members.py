from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from pydantic import BaseModel, Field
from app.services.team_chat import TeamChat
from app.schemas import InterventionAck, CopilotMessage, ShareMessage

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
    return ctx(request).copilot.member_reply(
        project_id, member_id, body.message, body.request_id, use=body.use, uploads=body.uploads
    )


@router.get("/projects/{project_id}/members/{member_id}/conversation")
def conversation(project_id: str, member_id: str, request: Request):
    memory = ctx(request).copilot.memory
    return {"turns": memory.history(project_id, member_id),
            "notes": memory.visible(project_id, member_id),
            "memory": memory.info(project_id, member_id)}


@router.post("/projects/{project_id}/members/{member_id}/conversation/{turn_id}/share")
def share_message(project_id: str, member_id: str, turn_id: str, body: ShareMessage, request: Request):
    ctx(request).copilot.memory.share(project_id, member_id, turn_id, body.body, body.audience, body.recipients)
    return {"shared": True}


@router.post("/projects/{project_id}/members/{member_id}/conversation/{turn_id}/summary")
def draft_summary(project_id: str, member_id: str, turn_id: str, request: Request):
    service = ctx(request).copilot
    message = service.memory.own_turn(project_id, member_id, turn_id)
    draft = service.llm.text(system="只概括这条成员消息中与协作有关的内容。保留条件和不确定性。输出一段供作者编辑的短文。",
                             user=message) if service.llm.enabled else None
    return {"body": (draft or message)[:6000], "generated": bool(draft)}


class TeamMessage(BaseModel):
    recipient: str | None = None
    body: str = Field(min_length=1, max_length=3000)


@router.get("/projects/{project_id}/members/{member_id}/messages")
def messages(project_id: str, member_id: str, request: Request, unread_only: bool = False):
    repo = ctx(request).repo
    rows = TeamChat(repo).conversation(project_id, member_id)
    try:
        files = ctx(request).transfers.files_for_messages(
            project_id, member_id, [row.get("id") for row in rows if row.get("id")]
        )
    except Exception:  # noqa: BLE001 - 附件只是消息的补充信息，不该拖垮会话
        files = {}
    for row in rows:
        row["files"] = [
            dict(item, download_url="/api/transfers/" + str(item.get("id")) + "/download?member_id=" + str(member_id))
            for item in files.get(row.get("id"), [])
        ]
    notices = [n for n in repo.list_interventions(project_id, member_id=member_id)
               if n["audience"] == "member" and n["disclosure"].get("member_visible", True)]
    notices += repo._all("SELECT * FROM review_notices WHERE project_id=? AND member_id=? ORDER BY rowid",
                         (project_id, member_id))
    if unread_only:
        notices = [n for n in notices if n["status"] == "delivered"]
    return {"messages": rows, "notices": notices}


@router.post("/projects/{project_id}/members/{member_id}/messages")
def send_message(project_id: str, member_id: str, body: TeamMessage, request: Request):
    TeamChat(ctx(request).repo).send(project_id, member_id, body.recipient, body.body)
    return {"sent": True}


@router.post("/interventions/{notice_id}/ack")
def acknowledge(notice_id: str, body: InterventionAck, request: Request):
    repo = ctx(request).repo
    with repo.database.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for table in ("review_notices", "interventions"):
            item = conn.execute(f"SELECT * FROM {table} WHERE id=?", (notice_id,)).fetchone()
            if item is None:
                continue
            if item["member_id"] != body.member_id or (table == "interventions" and item["audience"] != "member"):
                raise PermissionError("只能确认本人收到的提醒")
            conn.execute(f"UPDATE {table} SET status='acknowledged' WHERE id=?", (notice_id,))
            return {"id": notice_id, "status": "acknowledged"}
        raise KeyError("找不到这条提醒")
