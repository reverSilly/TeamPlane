from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request

from app.services.handoffs import Handoffs
from app.services import assistance, changes
from app.services.review import manual
from app.schemas import DagPreviewRequest, DagPreviewDecision, ManualAuditAction
from app.schemas import AssistanceUpdate, HandoffCheck, ArtifactSubmit, BlockerCreate, ReviewDecision

router = APIRouter(prefix="/api", tags=["tasks"])


def ctx(request: Request):
    return request.app.state.ctx


def _settle_submission(context, task_id: str, decision: str, artifact_id: str | None, note: str = ""):
    """验收通过后把作品整理进成果库；归档失败不能把验收本身也回滚。"""
    if not artifact_id:
        return None
    try:
        return context.submissions.on_review(task_id, decision, artifact_id=artifact_id, note=note)
    except Exception as exc:  # noqa: BLE001 - the human decision already stands
        task = context.repo.require_task(task_id)
        context.repo.add_event(
            project_id=task["project_id"],
            event_type="submission.promote_failed",
            actor="agent:submission",
            payload={
                "summary": "验收已通过，但 Agent 归档成果时失败：" + str(exc)[:200],
                "task_id": task_id,
                "error": str(exc)[:300],
            },
        )
        return None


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
    task_id: str, body: ArtifactSubmit, request: Request, background: BackgroundTasks
) -> dict[str, Any]:
    context = ctx(request)
    result = context.submissions.submit_artifact(
        task_id=task_id,
        member_id=body.member_id,
        filename=body.filename,
        kind=body.kind,
        content=body.content,
        external_uri=body.external_uri,
        metadata=body.metadata,
    )
    artifact = result["artifact"]
    # New version => previous audit no longer describes it.
    context.repo.update_task(task_id, projection_stale=1)
    if context.llm.enabled:
        background.add_task(
            context.workflow.auditor.recompute_stale_tasks, artifact["project_id"], task_id
        )
    return {"artifact": artifact, "draft": result.get("draft"), "submission": result.get("submission")}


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


@router.post("/tasks/{task_id}/blockers/{request_id}")
def update_blocker(task_id: str, request_id: str, body: AssistanceUpdate, request: Request):
    return assistance.update(ctx(request).repo, task_id, request_id, **body.model_dump())


@router.post("/tasks/{task_id}/accept")
def accept_task(task_id: str, request: Request) -> dict[str, Any]:
    context = ctx(request)
    result = manual(context.repo, task_id, ManualAuditAction(new_status="accepted"))
    task = result["task"]
    # 验收通过 = 作品可以离开草稿库，由 Agent 整理成成果库条目。
    _settle_submission(context, task_id, "accept", result["artifact_id"], note="组长已验收通过")
    # A human gate closes the task: Layer 2 still has to push the new snapshot down.
    context.reconciler.propagate_node_hook(task["project_id"], task_id, "组长已验收通过")
    return task


@router.post("/tasks/{task_id}/review")
def review_task(
    task_id: str, body: ReviewDecision, request: Request
) -> dict[str, Any]:
    """The gate that actually closes a task: a person reads the report and decides."""
    decision = ManualAuditAction(new_status="needs_revision" if body.decision == "revise" else "accepted",
                                 progress_summary=body.note, expected_updated_at=body.expected_updated_at,
                                 expected_artifact_id=body.expected_artifact_id)
    context = ctx(request)
    result = manual(context.repo, task_id, decision)
    settled = _settle_submission(context, task_id, body.decision, result["artifact_id"], note=body.note)
    context.reconciler.propagate_node_hook(result["task"]["project_id"], task_id, body.note)
    return {"decision": body.decision, "task": result["task"], "submission": settled}


@router.post("/tasks/{task_id}/handoffs/{artifact_id}/check")
def confirm_handoff(task_id: str, artifact_id: str, body: HandoffCheck, request: Request):
    return Handoffs(ctx(request).repo).confirm(task_id, artifact_id, **body.model_dump())


@router.post("/tasks/{task_id}/manual-audit")
def manual_audit(task_id: str, body: ManualAuditAction, request: Request):
    context = ctx(request)
    result = manual(context.repo, task_id, body)
    # 审读台也能直接把状态改成 accepted / needs_revision，归档动作必须跟上，
    # 否则从弹窗里点通过不会触发成果库，和任务卡上的「确认通过」行为不一致。
    if body.new_status == "accepted":
        _settle_submission(context, task_id, "accept", result["artifact_id"], note=body.progress_summary or "")
    elif body.new_status == "needs_revision":
        _settle_submission(context, task_id, "revise", result["artifact_id"], note=body.progress_summary or "")
    return result


@router.post("/tasks/{task_id}/audit")
def audit_task(task_id: str, request: Request):
    context = ctx(request)
    task = context.repo.require_task(task_id)
    reports = context.workflow.auditor.read_latest(task["project_id"], task_id=task_id, retry=True)
    return {"task": context.repo.require_task(task_id), "audits": reports}


@router.post("/tasks/{task_id}/dag/preview")
def preview_change(task_id: str, body: DagPreviewRequest, request: Request):
    return {"preview": changes.build(ctx(request).repo, task_id, body, ctx(request).llm)}


@router.get("/projects/{project}/dag/previews")
def list_previews(project: str, request: Request):
    repo = ctx(request).repo
    repo.require_project(project)
    return {"previews": repo._all("SELECT * FROM dag_previews WHERE project_id=? ORDER BY rowid DESC", (project,))}


@router.post("/projects/{project}/dag/previews/{preview_id}/decide")
def decide_preview(project: str, preview_id: str, body: DagPreviewDecision, request: Request):
    context = ctx(request)
    preview = changes.decide(context.repo, project, preview_id, body)
    if body.approved:
        # Layer 1 changed, so every touched node has to push a fresh snapshot down
        # into Layer 2 and let the audit agent recompute stale projections.
        affected = [preview["task_id"]]
        detail = preview.get("preview") or {}
        for node in detail.get("node_changes") or []:
            if node.get("task_id") and node["task_id"] not in affected:
                affected.append(node["task_id"])
        for task_id in affected:
            if context.repo.get_task(task_id) is None:
                continue  # a preview may have removed the node it started from
            context.reconciler.propagate_node_hook(
                project, task_id, body.note or preview.get("reason") or ""
            )
    return {"preview": preview}
