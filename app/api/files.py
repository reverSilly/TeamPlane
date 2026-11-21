from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.services.assistance import event
from app.utils import dumps, iso

router = APIRouter(prefix="/api")


class Audience(BaseModel):
    member_id: str
    recipients: list[str]


@router.post("/tasks/{task}/artifacts/upload")
@router.post("/tasks/{task}/upload")
def upload(task: str, request: Request, background: BackgroundTasks,
           member_id: Annotated[str, Form()], file: Annotated[UploadFile, File()],
           kind: Annotated[str, Form()] = "document", recipients: Annotated[list[str] | None, Form()] = None,
           share_sample: Annotated[bool, Form()] = False):
    raw = file.file.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("单个文件上限为 16 MiB")
    text = None
    if share_sample:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeError:
            raise ValueError("下游样例需要 UTF-8 文本，其他文件可通过作品列表定向共享")
        if "\x00" in text:
            raise ValueError("下游样例需要文本")
    ctx = request.app.state.ctx
    result = ctx.submissions.submit_artifact(
        task_id=task, member_id=member_id, filename=file.filename or "file", content=text,
        kind=kind, external_uri=None, metadata={"share_sample": share_sample, "recipients": sorted(set(recipients or []))}, raw=raw)
    artifact = result["artifact"]
    # A fresh artifact invalidates the execution projection: whatever was audited
    # describes an older version, so the node is marked stale for the next pass.
    ctx.repo.update_task(task, projection_stale=1)
    if ctx.llm.enabled:
        background.add_task(
            ctx.workflow.auditor.recompute_stale_tasks, artifact["project_id"], task
        )
    return {"artifact": artifact, "draft": result.get("draft"), "submission": result.get("submission")}


@router.get("/projects/{project}/members/{person}/files")
def files(project: str, person: str, request: Request):
    ctx = request.app.state.ctx
    ctx.copilot.memory.member(project, person)
    return ctx.repo._all("""SELECT a.id,a.filename,a.version,a.member_id,m.name AS author,
        t.title,a.metadata_json,a.created_at FROM artifacts a JOIN tasks t ON t.id=a.task_id
        JOIN members m ON m.id=a.member_id WHERE a.project_id=? AND (a.member_id=? OR EXISTS
        (SELECT 1 FROM json_each(a.metadata_json,'$.recipients') WHERE value=?))
        ORDER BY a.created_at DESC""", (project, person, person))


@router.put("/files/{file_id}/sharing")
def sharing(file_id: str, body: Audience, request: Request):
    ctx = request.app.state.ctx
    item = ctx.repo.require_artifact(file_id)
    if item["member_id"] != body.member_id:
        raise PermissionError("仅提交者可调整共享")
    for person in set(body.recipients):
        ctx.copilot.memory.member(item["project_id"], person)
    ctx.repo._write("UPDATE artifacts SET metadata_json=json_set(metadata_json,'$.recipients',json(?)) WHERE id=?",
                    (dumps(sorted(set(body.recipients) - {body.member_id})), file_id))
    return {"saved": True}


def local_file(ctx, item):
    if item["content_path"]:
        path = Path(item["content_path"]).resolve()
        if path.is_relative_to(ctx.artifacts.artifact_dir.resolve()) and path.is_file():
            return path
    return None


@router.get("/files/{file_id}/download")
def download(file_id: str, member_id: str, request: Request):
    ctx = request.app.state.ctx
    item = ctx.repo.require_artifact(file_id)
    if member_id != item["member_id"] and member_id not in item["metadata"].get("recipients", []):
        raise PermissionError("文件尚未共享给这个身份")
    path = local_file(ctx, item)
    if not path:
        raise KeyError("本机没有该文件正文")
    return FileResponse(path, media_type="application/octet-stream", filename=item["filename"])


@router.delete("/files/{file_id}")
def withdraw(file_id: str, member_id: str, request: Request):
    ctx = request.app.state.ctx
    with ctx.database.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        item = conn.execute("SELECT * FROM artifacts WHERE id=?", (file_id,)).fetchone()
        if not item:
            raise KeyError("文件已移除")
        if member_id != item["member_id"]:
            raise PermissionError("仅提交者可撤回文件")
        task = item["task_id"]
        latest = conn.execute("SELECT id FROM artifacts WHERE task_id=? ORDER BY version DESC LIMIT 1", (task,)).fetchone()
        conn.execute("INSERT INTO removed_versions VALUES (?,?)", (task, item["version"]))
        conn.execute("DELETE FROM artifacts WHERE id=?", (file_id,))
        if latest["id"] == file_id:
            conn.execute("""UPDATE tasks SET status=CASE WHEN EXISTS(SELECT 1 FROM artifacts WHERE task_id=?)
                THEN 'evidence_received' ELSE 'assigned' END, updated_at=? WHERE id=? AND status!='blocked'""",
                (task, iso(), task))
        event(conn, item["project_id"], "artifact.withdrawn", member_id,
              {"task_id": task, "filename": item["filename"], "version": item["version"]})
    path = local_file(ctx, item)
    if path:
        path.unlink(missing_ok=True)
    return {"withdrawn": True}


@router.delete("/tasks/{task}/handoffs/{file_id}/check")
def undo_check(task: str, file_id: str, member_id: str, updated_at: str, request: Request):
    ctx = request.app.state.ctx
    with ctx.database.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT project_id,owner_id FROM tasks WHERE id=?", (task,)).fetchone()
        if not row or row["owner_id"] != member_id:
            raise PermissionError("仅接收任务负责人可撤回验证")
        deleted = conn.execute("""DELETE FROM handoff_checks WHERE target_id=? AND artifact_id=?
            AND member_id=? AND updated_at=?""", (task, file_id, member_id, updated_at))
        if not deleted.rowcount:
            raise ValueError("验证记录已变化，请刷新")
        event(conn, row["project_id"], "handoff.withdrawn", member_id, {"task_id":task,"artifact_id":file_id})
    return {"withdrawn": True}


@router.get("/files/{file_id}/review")
def review_file(file_id: str, reviewer_id: str, request: Request, preview: bool = False):
    ctx = request.app.state.ctx
    item = ctx.repo.require_artifact(file_id)
    reviewer = ctx.repo.require_member(reviewer_id)
    if reviewer["project_id"] != item["project_id"] or reviewer["role"] != "leader":
        raise PermissionError("作品审读仅供本项目组长使用")
    path = local_file(ctx, item)
    if not path:
        raise KeyError("本机没有原文件，请让提交者补交")
    if preview:
        text, note = ctx.workflow.auditor._read_content(item)
        return {"text": (text or "")[:14000], "note": note or ("仅显示前 14000 字" if len(text or "") > 14000 else "")}
    return FileResponse(path, media_type="application/octet-stream", filename=item["filename"])
