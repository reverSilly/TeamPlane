from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from app.schemas import (
    ArtifactSubmit,
    BlockerCreate,
    DagPreviewDecision,
    DagPreviewRequest,
    ManualAuditAction,
    ReviewDecision,
)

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
    context = ctx(request)
    payload = context.artifacts.task_context(task_id)
    task = context.repo.require_task(task_id)
    payload["upstream_context"] = task.get("upstream_context") or []
    payload["release_policy"] = task.get("release_policy", "auto_pass")
    payload["projection_stale"] = bool(task.get("projection_stale"))
    payload["projected_seq"] = task.get("projected_seq", 0)
    return payload


@router.post("/tasks/{task_id}/artifacts")
def submit_artifact(
    task_id: str,
    body: ArtifactSubmit,
    background_tasks: BackgroundTasks,
    request: Request,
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
    context.repo.update_task(task_id, projection_stale=1)
    if context.llm.enabled:
        background_tasks.add_task(
            context.evidence.recompute_stale_tasks, artifact["project_id"]
        )
    return {"artifact": artifact}


@router.post("/tasks/{task_id}/artifacts/upload")
async def upload_artifact(
    task_id: str,
    background_tasks: BackgroundTasks,
    request: Request,
    member_id: str = Form(...),
    kind: str = Form("document"),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """Accept any file type (binary or text) via multipart upload without size caps."""
    raw = await file.read()
    context = ctx(request)
    artifact = context.artifacts.submit(
        task_id=task_id,
        member_id=member_id,
        filename=file.filename or "upload.bin",
        kind=kind,
        raw_bytes=raw,
    )
    context.repo.update_task(task_id, projection_stale=1)
    if context.llm.enabled:
        background_tasks.add_task(
            context.evidence.recompute_stale_tasks, artifact["project_id"]
        )
    return {"artifact": artifact}


@router.get("/artifacts/{artifact_id}/download")
def download_artifact(artifact_id: str, request: Request) -> FileResponse:
    """Full-team artifact download (append-only, no per-member ACLs, path-safe)."""
    context = ctx(request)
    item = context.repo.require_artifact(artifact_id)
    content_path = item.get("content_path")
    if not content_path:
        raise HTTPException(status_code=404, detail="artifact has no local file")
    path = Path(content_path).resolve()
    base_dir = context.artifacts.artifact_dir.resolve()
    if not path.is_relative_to(base_dir) or not path.is_file():
        raise HTTPException(status_code=404, detail="artifact file not found")
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=item["filename"],
    )


@router.get("/projects/{project_id}/copilot/history")
def copilot_history(
    project_id: str, request: Request, member_id: str | None = None
) -> dict[str, Any]:
    """Return append-only multi-turn Copilot conversation history."""
    scope = member_id or "leader"
    turns = ctx(request).copilot.history(project_id, scope=scope)
    return {"project_id": project_id, "scope": scope, "turns": turns}


@router.post("/tasks/{task_id}/audit")
def audit_task(task_id: str, request: Request) -> dict[str, Any]:
    """Run the tool-using Audit Agent on stale/latest artifacts."""
    context = ctx(request)
    task = context.repo.require_task(task_id)
    records = context.evidence.read_latest(task["project_id"])
    return {"task": context.repo.require_task(task_id), "audits": records}


@router.post("/tasks/{task_id}/manual-audit")
def manual_audit_task(
    task_id: str, body: ManualAuditAction, request: Request
) -> dict[str, Any]:
    """Equal-capability human fallback actions from the Manual Audit Web UI."""
    context = ctx(request)
    task = context.repo.require_task(task_id)
    return context.evidence.apply_manual_audit(
        project_id=task["project_id"],
        task_id=task_id,
        action=body,
    )


@router.post("/tasks/{task_id}/dag/preview")
def preview_dag_change(
    task_id: str, body: DagPreviewRequest, request: Request
) -> dict[str, Any]:
    """Preview Layer 1 Spec DAG changes (reject, force_approve, update_spec) before applying."""
    context = ctx(request)
    task = context.repo.require_task(task_id)
    preview = context.reconciler.preview_spec_change(
        project_id=task["project_id"],
        task_id=task_id,
        req=body,
    )
    return {"preview": preview}


@router.get("/projects/{project_id}/dag/previews")
def list_dag_previews(project_id: str, request: Request) -> dict[str, Any]:
    return {"previews": ctx(request).repo.list_dag_previews(project_id)}


@router.post("/projects/{project_id}/dag/previews/{preview_id}/decide")
def decide_dag_preview(
    project_id: str,
    preview_id: str,
    body: DagPreviewDecision,
    background_tasks: BackgroundTasks,
    request: Request,
) -> dict[str, Any]:
    """Apply or discard a pending Layer 1 DAG change preview."""
    context = ctx(request)
    preview = context.reconciler.apply_dag_preview(
        project_id=project_id,
        preview_id=preview_id,
        approved=body.approved,
        note=body.note,
    )
    if body.approved and context.llm.enabled:
        background_tasks.add_task(context.evidence.recompute_stale_tasks, project_id)
    return {"preview": preview}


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
    context = ctx(request)
    task = context.artifacts.accept(task_id=task_id)
    context.reconciler.propagate_node_hook(task["project_id"], task_id, "组长已验收通过")
    return task


@router.post("/tasks/{task_id}/review")
def review_task(
    task_id: str, body: ReviewDecision, request: Request
) -> dict[str, Any]:
    """Direct leader review call, also propagating Layer 2 downstream hook."""
    context = ctx(request)
    if body.decision == "revise":
        task = context.artifacts.request_revision(task_id=task_id, note=body.note)
    else:
        task = context.artifacts.accept(task_id=task_id, note=body.note)
    context.reconciler.propagate_node_hook(task["project_id"], task_id, body.note)
    return {"decision": body.decision, "task": task}
