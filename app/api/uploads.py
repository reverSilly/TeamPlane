"""HTTP surface for files the user drops into the chat composer."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse

router = APIRouter(prefix="/api")


def _ctx(request: Request):
    return request.app.state.ctx


def _visible(ctx, upload: dict[str, Any], member_id: str) -> dict[str, Any]:
    member = ctx.repo.require_member(member_id)
    if member["project_id"] != upload["project_id"]:
        raise PermissionError("这份附件不属于当前项目")
    if upload["owner_id"] != member_id and member.get("role") != "leader":
        raise PermissionError("附件只对上传者和组长可见")
    return member


@router.post("/projects/{project_id}/copilot/uploads")
def upload_chat_file(
    project_id: str,
    request: Request,
    member_id: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
):
    raw = file.file.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("单个文件上限为 16 MiB")
    ctx = _ctx(request)
    item = ctx.uploads.save(project_id, member_id, filename=file.filename or "附件", raw=raw)
    return {"upload": item}


@router.get("/uploads/{upload_id}")
def upload_meta(upload_id: str, member_id: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    item = ctx.uploads.require(upload_id)
    _visible(ctx, item, member_id)
    return {"upload": item}


@router.get("/uploads/{upload_id}/download")
def download_upload(upload_id: str, member_id: str, request: Request):
    ctx = _ctx(request)
    item = ctx.uploads.require(upload_id)
    _visible(ctx, item, member_id)
    path = ctx.uploads.path(item)
    return FileResponse(path, media_type="application/octet-stream", filename=item["filename"])


@router.delete("/uploads/{upload_id}")
def delete_upload(upload_id: str, member_id: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    item = ctx.uploads.require(upload_id)
    _visible(ctx, item, member_id)
    if item["owner_id"] != member_id:
        raise PermissionError("只有上传者可以移除附件")
    path = ctx.uploads.path(item)
    ctx.repo._write("DELETE FROM chat_uploads WHERE id=?", (upload_id,))
    path.unlink(missing_ok=True)
    return {"deleted": upload_id}