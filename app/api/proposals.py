"""计划草稿的读写与发布（审批闸门）。

所有上任务板的改动都从这里走：agent 只写草稿，人按「发布」才真正改库。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.services.proposals import PlanLocked

router = APIRouter(prefix="/api", tags=["plan"])


def ctx(request: Request):
    return request.app.state.ctx


class PlanTaskInput(BaseModel):
    key: str = ""
    title: str = ""
    description: str = ""
    estimated_hours: float | None = None
    due_at: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    acceptance_checks: list[str] = Field(default_factory=list)
    required_skills: list[str] = Field(default_factory=list)
    owner_id: str | None = None


class PlanDraftCreate(BaseModel):
    title: str = ""
    summary: str = ""
    tasks: list[PlanTaskInput] = Field(default_factory=list)


class PlanImport(BaseModel):
    text: str = ""


class PlanAnalyze(BaseModel):
    instruction: str = ""


class PlanPatch(BaseModel):
    title: str | None = None
    summary: str | None = None
    tasks: list[PlanTaskInput] | None = None


def _dump(tasks: list[PlanTaskInput]) -> list[dict[str, Any]]:
    return [task.model_dump() for task in tasks]


@router.get("/projects/{project_id}/proposals")
def list_proposals(project_id: str, request: Request, status: str | None = None) -> list[dict[str, Any]]:
    return ctx(request).proposals.list(project_id, status=status)


@router.post("/projects/{project_id}/proposals")
def create_proposal(project_id: str, body: PlanDraftCreate, request: Request) -> dict[str, Any]:
    service = ctx(request).proposals
    try:
        return service.create(
            project_id,
            _dump(body.tasks),
            title=body.title,
            summary=body.summary,
            source="agent",
            author="agent:plan-assistant",
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/projects/{project_id}/plan/analyze")
def analyze_plan(project_id: str, body: PlanAnalyze, request: Request) -> dict[str, Any]:
    """让分析师读项目说明，产出待发布的计划草稿（不直接改任务板）。"""
    service = ctx(request).proposals
    try:
        return service.analyze(project_id, instruction=body.instruction)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/projects/{project_id}/plan/import")
def import_plan(project_id: str, body: PlanImport, request: Request) -> dict[str, Any]:
    service = ctx(request).proposals
    try:
        return service.import_text(project_id, body.text)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/proposals/{proposal_id}")
def patch_proposal(proposal_id: str, body: PlanPatch, request: Request) -> dict[str, Any]:
    service = ctx(request).proposals
    try:
        fields: dict[str, Any] = {}
        if body.title is not None:
            fields["title"] = body.title
        if body.summary is not None:
            fields["summary"] = body.summary
        if body.tasks is not None:
            fields["tasks"] = _dump(body.tasks)
        return service.update(proposal_id, **fields)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/proposals/{proposal_id}/publish")
def publish_proposal(proposal_id: str, request: Request) -> dict[str, Any]:
    service = ctx(request).proposals
    try:
        return service.publish(proposal_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PlanLocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/proposals/{proposal_id}/cancel")
def cancel_proposal(proposal_id: str, request: Request) -> dict[str, Any]:
    service = ctx(request).proposals
    try:
        return {"proposal": service.cancel(proposal_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
