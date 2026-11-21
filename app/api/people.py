"""个人画像与 Agent 画像的 HTTP 入口。

路径按「项目 + 成员」组织，因为前端拿到的身份就是 member_id；服务层再把
成员名归一化成跨项目共享的 person_key，同一个人在不同项目里看到的是同一份画像。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api", tags=["people"])


def ctx(request: Request):
    return request.app.state.ctx


class PersonPatch(BaseModel):
    member_name: str | None = None
    info: dict[str, str] = Field(default_factory=dict)
    visibility: dict[str, bool] = Field(default_factory=dict)


class PersonaPatch(BaseModel):
    call_name: str | None = None
    tone: str | None = None
    principles: str | None = None


@router.get("/projects/{project_id}/members/{member_id}/person")
def get_person(project_id: str, member_id: str, request: Request) -> dict[str, Any]:
    """自己的画像（含未公开字段与公开开关）。"""
    return {"person": ctx(request).personas.ensure_member_profile(project_id, member_id)}


@router.patch("/projects/{project_id}/members/{member_id}/person")
def patch_person(
    project_id: str, member_id: str, body: PersonPatch, request: Request
) -> dict[str, Any]:
    context = ctx(request)
    key = context.personas.key_of(project_id, member_id)
    payload = {
        "member_name": body.member_name,
        "info": body.info,
        "visibility": body.visibility,
    }
    return {"person": context.personas.save(key, payload)}


@router.post("/projects/{project_id}/members/{member_id}/person/summarize")
def summarize_person(project_id: str, member_id: str, request: Request) -> dict[str, Any]:
    """让模型把画像概括成「怎么跟我配合」，存下来给 agent 用。"""
    context = ctx(request)
    key = context.personas.key_of(project_id, member_id)
    return {"person": context.personas.summarize(key)}


@router.get("/projects/{project_id}/people")
def list_public_people(project_id: str, request: Request) -> dict[str, Any]:
    """别人眼里的成员画像：只有勾了公开的字段，没勾的字段根本不返回。"""
    context = ctx(request)
    context.repo.require_project(project_id)
    people = []
    for member in context.repo.list_members(project_id):
        key = context.personas.key_of(project_id, member["id"])
        view = context.personas.public_view(key)
        # 画像行可能还没建（成员从没打开过这一页）：回落到成员表里的名字，
        # 别让同事在列表里看到一串 mbr_ 开头的 id。
        view["member_name"] = view.get("member_name") or member.get("name") or ""
        view["member_id"] = member["id"]
        view["role"] = member.get("role") or "member"
        people.append(view)
    return {"project_id": project_id, "people": people}


@router.get("/agents/personas")
def list_agent_personas(request: Request) -> dict[str, Any]:
    return {"agents": ctx(request).agent_personas.list()}


@router.patch("/agents/personas/{agent_key}")
def patch_agent_persona(agent_key: str, body: PersonaPatch, request: Request) -> dict[str, Any]:
    payload = body.model_dump(exclude_none=True)
    return {"agent": ctx(request).agent_personas.save(agent_key, payload)}
