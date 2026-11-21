from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Form, Request, UploadFile

from app.compiler.models import (
    CompilerCommitRequest,
    CompilerIterateRequest,
    CompilerSessionCreate,
)

router = APIRouter(prefix="/api", tags=["compiler"])


def ctx(request: Request):
    return request.app.state.ctx


@router.get("/projects/{project_id}/compiler/sessions")
def list_compiler_sessions(project_id: str, request: Request) -> dict[str, Any]:
    context = ctx(request)
    context.repo.require_project(project_id)
    sessions = context.compiler_module.list_sessions(project_id)
    return {"sessions": [s.model_dump(mode="json") for s in sessions]}


@router.post("/projects/{project_id}/compiler/sessions")
def create_compiler_session(
    project_id: str, body: CompilerSessionCreate, request: Request
) -> dict[str, Any]:
    context = ctx(request)
    project = context.repo.require_project(project_id)
    session = context.compiler_module.create_session(
        project_id=project_id,
        mode=body.mode,
        base_manifest=project.get("manifest"),
    )
    return {"session": session.model_dump(mode="json")}


@router.get("/projects/{project_id}/compiler/sessions/{session_id}")
def get_compiler_session(
    project_id: str, session_id: str, request: Request
) -> dict[str, Any]:
    context = ctx(request)
    context.repo.require_project(project_id)
    session = context.compiler_module.get_session(project_id, session_id)
    return {"session": session.model_dump(mode="json")}


@router.post("/projects/{project_id}/compiler/sessions/{session_id}/sources")
async def upload_compiler_source(
    project_id: str,
    session_id: str,
    request: Request,
    channel: str = Form("upload"),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """Attach any project document (syllabus, rubric, LMS export, etc.) to a draft session."""
    context = ctx(request)
    context.repo.require_project(project_id)
    raw = await file.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("单个文件上限为 16 MiB")
    doc = context.compiler_module.add_source_file(
        project_id=project_id,
        session_id=session_id,
        filename=file.filename or "source.bin",
        channel=channel,
        raw_bytes=raw,
    )
    return {"source": doc.model_dump(mode="json")}


@router.get("/projects/{project_id}/compiler/sessions/{session_id}/sources/{doc_id}")
def inspect_compiler_source(
    project_id: str,
    session_id: str,
    doc_id: str,
    request: Request,
    offset: int = 0,
    limit: int = 6000,
) -> dict[str, Any]:
    context = ctx(request)
    context.repo.require_project(project_id)
    return context.compiler_module.inspect_source_doc(
        project_id, session_id, doc_id, offset=offset, limit=limit
    )


@router.post("/projects/{project_id}/compiler/sessions/{session_id}/iterate")
def iterate_compiler_session(
    project_id: str,
    session_id: str,
    body: CompilerIterateRequest,
    request: Request,
) -> dict[str, Any]:
    """Multi-turn leader feedback or partial structural edits (never mutates Core DAG)."""
    context = ctx(request)
    project = context.repo.require_project(project_id)
    members = context.repo.list_members(project_id)
    session = context.compiler_module.iterate_draft(
        project_id=project_id,
        session_id=session_id,
        instruction=body.instruction,
        patch_operations=body.patch_operations,
        members=members,
        project_meta={
            "id": project["id"],
            "title": project["title"],
            "course": project.get("course", ""),
            "deadline": project["deadline"],
        },
    )
    return {"session": session.model_dump(mode="json")}


@router.post("/projects/{project_id}/compiler/sessions/{session_id}/commit")
def commit_compiler_session(
    project_id: str,
    session_id: str,
    body: CompilerCommitRequest,
    request: Request,
) -> dict[str, Any]:
    """Commit a validated compiler draft into Core's Layer 1 approval gate (`dag_previews`)."""
    context = ctx(request)
    context.repo.require_project(project_id)
    tasks = context.repo.list_tasks(project_id)
    base_seq = context.repo.latest_event_seq(project_id)
    primary_task_id, preview_payload = context.compiler_module.build_preview_payload(
        project_id=project_id,
        session_id=session_id,
        current_tasks=tasks,
        base_seq=base_seq,
        reason=body.reason,
    )
    preview = context.repo.add_dag_preview(
        project_id=project_id,
        task_id=primary_task_id,
        action="compiler_patch",
        reason=body.reason or "Project Compiler 局部 DAG 结构改动",
        preview=preview_payload,
    )
    return {"preview": preview}
