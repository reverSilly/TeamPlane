"""文件转发接口：上传即转发、从三库/技能产物转发、收件箱与下载。"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

router = APIRouter(prefix="/api")


class TransferFromUpload(BaseModel):
    member_id: str
    upload_id: str
    recipients: list[str] | str = ""
    note: str = ""


class TransferFromCommunity(BaseModel):
    member_id: str
    kind: str
    item_id: str
    recipients: list[str] | str = ""
    version: int = 0
    note: str = ""


class TransferFromSkillOutput(BaseModel):
    member_id: str
    output_id: str
    recipients: list[str] | str = ""
    note: str = ""


def _ctx(request: Request):
    return request.app.state.ctx


@router.get("/projects/{project_id}/transfers")
def transfers(
    project_id: str, request: Request, member_id: str, box: str = "inbox", limit: int = 50
):
    rows = _ctx(request).transfers.list(project_id, member_id, box=box, limit=limit)
    return {"transfers": rows}


@router.post("/projects/{project_id}/transfers")
async def transfer_upload(
    project_id: str,
    request: Request,
    member_id: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    recipients: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
):
    raw = await file.read()
    rows = _ctx(request).transfers.create(
        project_id, member_id, recipients,
        filename=file.filename or "文件", raw=raw, note=note, source="upload",
    )
    return {"transfers": rows}


@router.post("/projects/{project_id}/transfers/from-upload")
def transfer_from_upload(project_id: str, body: TransferFromUpload, request: Request):
    rows = _ctx(request).transfers.from_upload(
        project_id, body.member_id, body.upload_id, body.recipients, note=body.note
    )
    return {"transfers": rows}


@router.post("/projects/{project_id}/transfers/from-community")
def transfer_from_community(project_id: str, body: TransferFromCommunity, request: Request):
    rows = _ctx(request).transfers.from_community(
        project_id, body.member_id, body.kind, body.item_id, body.recipients,
        version=body.version, note=body.note,
    )
    return {"transfers": rows}


@router.post("/projects/{project_id}/transfers/from-skill-output")
def transfer_from_skill_output(project_id: str, body: TransferFromSkillOutput, request: Request):
    rows = _ctx(request).transfers.from_skill_output(
        project_id, body.member_id, body.output_id, body.recipients, note=body.note
    )
    return {"transfers": rows}


@router.get("/transfers/{transfer_id}/download")
def transfer_download(transfer_id: str, request: Request, member_id: str):
    path, filename = _ctx(request).transfers.path(transfer_id, member_id)
    return FileResponse(path, filename=filename)