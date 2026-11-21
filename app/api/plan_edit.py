"""HTTP surface for manual plan edits (add / adjust / drop one task)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.services.plan_editor import PlanEditor

router = APIRouter(prefix="/api", tags=["plan"])


def ctx(request: Request):
    return request.app.state.ctx


class TaskCreateBody(BaseModel):
    member_id: str
    title: str
    description: str = ""
    due_at: str | None = None
    estimated_hours: float | None = None
    owner_id: str | None = None
    acceptance_checks: list[str] | str | None = None
    depends_on: list[str] | str | None = None
    manifest_key: str | None = None


class TaskPatchBody(BaseModel):
    member_id: str
    title: str | None = None
    description: str | None = None
    due_at: str | None = None
    estimated_hours: float | None = None
    owner_id: str | None = None
    acceptance_checks: list[str] | str | None = None
    depends_on: list[str] | str | None = None


@router.post("/projects/{project_id}/tasks")
def add_task(project_id: str, body: TaskCreateBody, request: Request) -> dict[str, Any]:
    editor = PlanEditor(ctx(request).repo)
    task = editor.add(project_id, body.member_id, body.model_dump())
    return {"task": task}


@router.patch("/tasks/{task_id}/plan")
def patch_task(task_id: str, body: TaskPatchBody, request: Request) -> dict[str, Any]:
    editor = PlanEditor(ctx(request).repo)
    payload = body.model_dump(exclude={"member_id"}, exclude_unset=True)
    if "owner_id" in payload and not payload["owner_id"]:
        payload["owner_id"] = None
    task = editor.update(task_id, body.member_id, payload)
    return {"task": task}


@router.delete("/tasks/{task_id}/plan")
def drop_task(task_id: str, member_id: str, request: Request) -> dict[str, Any]:
    editor = PlanEditor(ctx(request).repo)
    return editor.drop(task_id, member_id)
