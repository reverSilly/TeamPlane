"""公共空间接口：参考资料库 / 成果仓库 / 草稿库。

上传走 multipart，下载走 FileResponse；成员身份用 member_id 传，和既有文件接口保持一致。
"""
from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

router = APIRouter(prefix="/api")


class DeliverableDecision(BaseModel):
    member_id: str
    approved: bool = True
    note: str = ""


class SampleRequest(BaseModel):
    member_id: str


def _ctx(request: Request):
    return request.app.state.ctx


def _file(doc: dict, ctx) -> Path:
    path = Path(doc["content_path"]).resolve() if doc.get("content_path") else None
    root = (Path(ctx.settings.artifact_dir) / doc["project_id"] / "community").resolve()
    if path and path.is_file() and path.is_relative_to(root):
        return path
    raise KeyError("本机没有这个文件正文")


@router.get("/projects/{project_id}/community")
def overview(project_id: str, request: Request, member_id: str | None = None):
    return _ctx(request).community.overview(project_id, member_id)


@router.post("/projects/{project_id}/community/sample")
def seed_sample(project_id: str, body: SampleRequest, request: Request):
    """空项目一键灌一份示例内容，方便演示三个库怎么用。"""
    return {"community": _ctx(request).community.seed_sample(project_id, body.member_id)}


# --------------------------------------------------------------- 参考资料库
@router.post("/projects/{project_id}/community/docs")
def upload_doc(
    project_id: str,
    request: Request,
    member_id: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    title: Annotated[str, Form()] = "",
):
    ctx = _ctx(request)
    raw = file.file.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("单个文件上限为 16 MiB")
    doc = ctx.community.add_doc(project_id, member_id, filename=file.filename or "资料", raw=raw, title=title)
    return {"doc": doc}


@router.get("/community/docs/{doc_id}/download")
def download_doc(doc_id: str, request: Request):
    ctx = _ctx(request)
    doc = ctx.community.doc_path(doc_id)
    return FileResponse(_file(doc, ctx), media_type="application/octet-stream", filename=doc["filename"])


@router.get("/community/docs/{doc_id}/preview")
def preview_doc(doc_id: str, request: Request):
    ctx = _ctx(request)
    doc = ctx.community.doc_path(doc_id)
    text, note = ctx.community._text_of(_file(doc, ctx), doc["filename"])
    return {"text": text, "note": note}


# --------------------------------------------------------------- 成果仓库
@router.post("/projects/{project_id}/community/deliverables")
def upload_deliverable(
    project_id: str,
    request: Request,
    member_id: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    title: Annotated[str, Form()] = "",
    task_id: Annotated[str, Form()] = "",
):
    ctx = _ctx(request)
    raw = file.file.read(16 * 1024 * 1024 + 1)
    deliverable = ctx.community.submit_deliverable(
        project_id,
        member_id,
        filename=file.filename or "成果",
        raw=raw,
        title=title,
        task_id=task_id,
    )
    return {"deliverable": deliverable}


@router.post("/community/deliverables/{deliverable_id}/decide")
def decide_deliverable(deliverable_id: str, body: DeliverableDecision, request: Request):
    ctx = _ctx(request)
    return {
        "deliverable": ctx.community.decide_deliverable(
            deliverable_id, body.member_id, approved=body.approved, note=body.note
        )
    }


@router.get("/community/deliverables/{deliverable_id}/download")
def download_deliverable(deliverable_id: str, request: Request):
    ctx = _ctx(request)
    deliverable = ctx.community.deliverable_path(deliverable_id)
    return FileResponse(
        _file(deliverable, ctx), media_type="application/octet-stream", filename=deliverable["filename"]
    )


@router.get("/community/deliverables/{deliverable_id}/preview")
def preview_deliverable(deliverable_id: str, request: Request):
    ctx = _ctx(request)
    deliverable = ctx.community.deliverable_path(deliverable_id)
    text, note = ctx.community._text_of(_file(deliverable, ctx), deliverable["filename"])
    return {"text": text, "note": note}


# --------------------------------------------------------------- 草稿库
@router.get("/projects/{project_id}/community/drafts")
def list_drafts(project_id: str, request: Request):
    return {"drafts": _ctx(request).community.drafts(project_id)}


@router.post("/projects/{project_id}/community/drafts")
def upload_draft(
    project_id: str,
    request: Request,
    member_id: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    title: Annotated[str, Form()] = "",
    draft_id: Annotated[str, Form()] = "",
):
    ctx = _ctx(request)
    raw = file.file.read(16 * 1024 * 1024 + 1)
    draft = ctx.community.submit_draft(
        project_id,
        member_id,
        filename=file.filename or "草稿",
        raw=raw,
        title=title,
        draft_id=draft_id,
    )
    return {"draft": draft}


@router.get("/community/drafts/{draft_id}")
def draft_detail(draft_id: str, request: Request):
    return {"draft": _ctx(request).community.draft(draft_id)}


@router.get("/community/drafts/{draft_id}/versions/{version}/download")
def download_draft_version(draft_id: str, version: int, request: Request):
    ctx = _ctx(request)
    row = ctx.community.draft_version(draft_id, version)
    return FileResponse(_file(row, ctx), media_type="application/octet-stream", filename=row["filename"])


@router.get("/community/drafts/{draft_id}/versions/{version}/preview")
def preview_draft_version(draft_id: str, version: int, request: Request):
    ctx = _ctx(request)
    row = ctx.community.draft_version(draft_id, version)
    text, note = ctx.community._text_of(_file(row, ctx), row["filename"])
    return {"text": text, "note": note}
