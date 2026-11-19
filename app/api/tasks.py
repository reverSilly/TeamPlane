from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from app.schemas import ArtifactSubmit, BlockerCreate, HandoffCheck, ReviewDecision
from app.services.handoffs import Handoffs

router = APIRouter(prefix="/api", tags=["tasks"])


def ctx(request: Request):
    return request.app.state.ctx


@router.get("/tasks/{task_id}")
def get_task(task_id: str, request: Request) -> dict[str, Any]:
    context = ctx(request)
    task = context.repo.require_task(task_id)
    return {
        "task": task,
        "latest_artifact": context.repo.latest_artifact(task_id),
        "latest_evidence": context.repo.latest_evidence(task_id),
        "artifacts": context.repo.list_artifacts(task_id),
    }


@router.get("/tasks/{task_id}/context")
def task_context(task_id: str, request: Request) -> dict[str, Any]:
    return ctx(request).artifacts.task_context(task_id)


@router.post("/tasks/{task_id}/artifacts")
def submit_artifact(
    task_id: str, body: ArtifactSubmit, request: Request
) -> dict[str, Any]:
    context = ctx(request)
    artifact = context.artifacts.submit(
        task_id=task_id,
        member_id=body.member_id,
        filename=body.filename,
        kind=body.kind,
        content=body.content,
        external_uri=body.external_uri,
        metadata=body.metadata,
    )
    return {"artifact": artifact}


@router.post("/tasks/{task_id}/blockers")
def report_blocker(
    task_id: str, body: BlockerCreate, request: Request
) -> dict[str, Any]:
    event = ctx(request).artifacts.request_assistance(
        task_id=task_id,
        member_id=body.member_id,
        summary=body.summary,
        needs_help_with=body.needs_help_with,
    )
    return {"event": event, "status": "blocked"}


@router.post("/tasks/{task_id}/accept")
def accept_task(task_id: str, request: Request) -> dict[str, Any]:
    return ctx(request).artifacts.accept(task_id=task_id)


@router.post("/tasks/{task_id}/review")
def review_task(
    task_id: str, body: ReviewDecision, request: Request
) -> dict[str, Any]:
    """The gate that actually closes a task: a person reads the report and decides."""
    context = ctx(request)
    if body.decision == "revise":
        task = context.artifacts.request_revision(task_id=task_id, note=body.note)
    else:
        task = context.artifacts.accept(task_id=task_id, note=body.note)
    return {"decision": body.decision, "task": task}


@router.post("/tasks/{task_id}/handoffs/{artifact_id}/check")
def confirm_handoff(task_id: str, artifact_id: str, body: HandoffCheck, request: Request):
    return Handoffs(ctx(request).repo).confirm(task_id, artifact_id, **body.model_dump())
