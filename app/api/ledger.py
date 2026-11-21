"""项目流水接口：收支记录 + 发票凭证。

金额在接口层可以用两种写法：`amount`（元，字符串或数字，如 "128.50"）或
`amount_cents`（分，整数）。前者给界面用，后者给脚本与测试用。
"""
from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

router = APIRouter(prefix="/api")


class LedgerEntryPatch(BaseModel):
    member_id: str
    kind: str | None = None
    category: str | None = None
    title: str | None = None
    amount: str | None = None
    amount_cents: int | None = None
    occurred_on: str | None = None
    owner_id: str | None = None
    note: str | None = None


def _ctx(request: Request):
    return request.app.state.ctx


@router.get("/projects/{project_id}/ledger")
def ledger_overview(project_id: str, request: Request, member_id: str | None = None):
    return _ctx(request).ledger.overview(project_id, member_id)


@router.post("/projects/{project_id}/ledger/import/preview")
async def ledger_import_preview(
    project_id: str,
    request: Request,
    member_id: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
):
    """把一份流水文件读成候选条目，只预览、不入账。"""
    ctx = _ctx(request)
    raw = await file.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("单个文件上限为 16 MiB")
    filename = file.filename or "流水.csv"
    row = ctx.uploads.save(project_id, member_id, filename=filename, raw=raw)
    doc = ctx.uploads.read(
        row["id"], project_id=project_id, owner_id=member_id, limit=12000
    )
    rows, note = ctx.ledger.parse_import(filename, doc.get("text") or "", project_id=project_id)
    return {
        "filename": filename,
        "upload_id": row["id"],
        "rows": rows,
        "note": note,
        "extract_note": doc.get("note") or "",
    }


@router.post("/projects/{project_id}/ledger")
def ledger_add(project_id: str, body: LedgerEntryPatch, request: Request):
    payload = body.model_dump(exclude_none=True)
    member_id = payload.pop("member_id")
    return {"entry": _ctx(request).ledger.add(project_id, member_id, payload)}


@router.patch("/ledger/{entry_id}")
def ledger_update(entry_id: str, body: LedgerEntryPatch, request: Request):
    payload = body.model_dump(exclude_none=True)
    member_id = payload.pop("member_id")
    return {"entry": _ctx(request).ledger.update(entry_id, member_id, payload)}


@router.delete("/ledger/{entry_id}")
def ledger_delete(entry_id: str, request: Request, member_id: str):
    _ctx(request).ledger.delete(entry_id, member_id)
    return {"deleted": entry_id}


@router.post("/ledger/{entry_id}/receipts")
async def ledger_upload_receipt(
    entry_id: str,
    request: Request,
    member_id: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
):
    raw = await file.read()
    receipt = _ctx(request).ledger.attach_receipt(
        entry_id, member_id, file.filename or "票据", raw
    )
    return {"receipt": receipt}


@router.get("/ledger/receipts/{receipt_id}/download")
def ledger_receipt_download(receipt_id: str, request: Request, inline: bool = False):
    path, filename = _ctx(request).ledger.receipt_path(receipt_id)
    return FileResponse(
        path,
        filename=None if inline else filename,
        headers={"Content-Disposition": f'inline; filename="{filename}"'} if inline else None,
    )


@router.delete("/ledger/receipts/{receipt_id}")
def ledger_receipt_delete(receipt_id: str, request: Request, member_id: str):
    _ctx(request).ledger.delete_receipt(receipt_id, member_id)
    return {"deleted": receipt_id}
