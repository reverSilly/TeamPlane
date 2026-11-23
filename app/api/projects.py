from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from app.schemas import (
    AssignmentEdit,
    CopilotMessage,
    LeaderChange,
    MemberCreate,
    ProjectCreate,
    ProjectEdit,
    ReplanDecision,
)
from app.services.leadership import transfer_leader
from app.utils import iso, parse_iso

router = APIRouter(prefix="/api", tags=["projects"])


def ctx(request: Request):
    return request.app.state.ctx


def _default_project(repo, projects: list[dict[str, Any]]) -> dict[str, Any]:
    """Pick the project a bare visit should land on.

    "Newest first" used to decide this, so an empty draft (or a project created
    a minute ago) hijacked the landing page and the workspace looked empty: no
    members, no chat history. A project somebody actually set up is the honest
    default; the newest one is only the tie-breaker.
    """
    best, best_score = projects[0], -1
    for item in projects:
        score = len(repo.list_members(item["id"]))
        if score > best_score:
            best, best_score = item, score
    return best


@router.get("/bootstrap")
def bootstrap(request: Request, project_id: str | None = None) -> dict[str, Any]:
    """Everything the shell needs on first paint: the project list, the active
    project, and that project's members. `project_id` lets the left rail switch
    projects without reloading unrelated state."""
    context = ctx(request)
    projects = context.repo.list_projects()
    if not projects:
        return {"projects": [], "project_id": None, "demo_project_id": None, "members": []}
    project = None
    if project_id:
        project = next((item for item in projects if item["id"] == project_id), None)
    project = project or _default_project(context.repo, projects)
    return {
        "projects": [
            {"id": item["id"], "title": item["title"], "status": item["status"]}
            for item in projects
        ],
        "project_id": project["id"],
        "demo_project_id": project["id"],
        "members": context.repo.list_members(project["id"]),
    }


@router.post("/projects")
def create_project(body: ProjectCreate, request: Request) -> dict[str, Any]:
    deadline = parse_iso(body.deadline)
    if not deadline:
        raise HTTPException(status_code=400, detail="invalid deadline")
    repo = ctx(request).repo
    project = repo.create_project(
        title=body.title,
        brief=body.brief,
        course=body.course,
        deadline=iso(deadline),
    )
    repo.add_event(
        project_id=project["id"],
        event_type="project.created",
        actor="human:leader",
        payload={"title": project["title"]},
    )
    # 新项目必须自带组长身份。组长对话的 owner 就是 leader 成员 id，缺了它
    # currentSpeaker() 为空，提问一次都存不下来——用户看到的就是「对话被清空」。
    leader_name = (body.owner_name or "").strip() or "组长"
    leader = repo.add_member(
        project_id=project["id"], name=leader_name, role="leader", available_hours=6.0
    )
    repo.add_event(
        project_id=project["id"],
        event_type="member.joined",
        actor="human:leader",
        payload={"member_id": leader["id"], "name": leader["name"], "role": "leader"},
    )
    return {**project, "leader": leader}


@router.patch("/projects/{project_id}")
def edit_project(project_id: str, body: ProjectEdit, request: Request) -> dict[str, Any]:
    repo = ctx(request).repo
    member = repo.require_member(body.member_id)
    if member["project_id"] != project_id or member["role"] != "leader":
        raise PermissionError("请使用本项目的组长身份编辑")
    title, brief, course = body.title.strip(), body.brief.strip(), body.course.strip()
    if not title or len(brief) < 8:
        raise ValueError("请填写项目名称和至少八个字的项目说明")
    with repo.database.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        before = conn.execute("SELECT title FROM projects WHERE id=?", (project_id,)).fetchone()
        conn.execute("""UPDATE plan_proposals SET title=?, updated_at=?
                        WHERE project_id=? AND status='draft' AND title=?""",
                     (f"{title} · 计划草案", iso(), project_id, f"{before['title']} · 计划草案"))
        conn.execute("""UPDATE projects SET title=?, brief=?, course=?, updated_at=?,
            manifest_json=CASE WHEN json_valid(manifest_json) AND json_type(manifest_json)='object'
            THEN json_set(manifest_json,'$.title',?,'$.course',?) ELSE manifest_json END WHERE id=?""",
            (title, brief, course, iso(), title, course, project_id))
    return repo.require_project(project_id)


@router.post("/projects/{project_id}/leader")
def change_leader(project_id: str, body: LeaderChange, request: Request) -> dict[str, Any]:
    """创建者默认是组长，之后可以在这里换人（旧组长降为成员）。"""
    repo = ctx(request).repo
    try:
        members = transfer_leader(repo, project_id, body.member_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    leader = next((m for m in members if m["role"] == "leader"), None)
    return {"project_id": project_id, "leader": leader, "members": members}


@router.get("/projects")
def list_projects(request: Request) -> list[dict[str, Any]]:
    return ctx(request).repo.list_projects()


@router.get("/projects/{project_id}")
def get_project(project_id: str, request: Request) -> dict[str, Any]:
    return ctx(request).repo.require_project(project_id)


@router.post("/projects/{project_id}/compile")
def compile_manifest(project_id: str, request: Request) -> dict[str, Any]:
    context = ctx(request)
    tasks = context.repo.list_tasks(project_id)
    for task in tasks:
        if context.repo.latest_artifact(task["id"]):
            raise HTTPException(
                status_code=409,
                detail="cannot recompile after artifacts were submitted",
            )
    manifest = context.compiler.compile(project_id)
    return {
        "manifest": manifest.model_dump(mode="json"),
        "tasks": context.repo.list_tasks(project_id),
    }


@router.post("/projects/{project_id}/approve-manifest")
def approve_manifest(project_id: str, request: Request) -> dict[str, Any]:
    manifest = ctx(request).compiler.approve(project_id)
    return {"manifest": manifest.model_dump(mode="json")}


@router.get("/projects/{project_id}/members")
def list_members(project_id: str, request: Request) -> list[dict[str, Any]]:
    return ctx(request).repo.list_members(project_id)


@router.post("/projects/{project_id}/members")
def add_member(project_id: str, body: MemberCreate, request: Request) -> dict[str, Any]:
    context = ctx(request)
    context.repo.require_project(project_id)
    name = body.name.strip()
    if not name:
        raise ValueError("请填写组员姓名")
    member = context.repo.add_member(project_id=project_id, **{**body.model_dump(), "name": name})
    context.repo.add_event(
        project_id=project_id,
        event_type="member.joined",
        actor="human:leader",
        payload={"member_id": member["id"], "name": member["name"]},
    )
    return member


@router.post("/projects/{project_id}/assign")
def propose_assignment(project_id: str, request: Request) -> dict[str, Any]:
    proposals = ctx(request).planner.propose(project_id)
    return {"assignments": proposals}


@router.patch("/projects/{project_id}/assignments/{task_id}")
def edit_assignment(
    project_id: str, task_id: str, body: AssignmentEdit, request: Request
) -> dict[str, Any]:
    context = ctx(request)
    project = context.repo.require_project(project_id)
    if project.get("assignment_approved_at"):
        raise HTTPException(status_code=409, detail="assignment already approved")
    task = context.repo.require_task(task_id)
    if task["project_id"] != project_id:
        raise HTTPException(status_code=404, detail="task not in project")
    if body.owner_id:
        member = context.repo.require_member(body.owner_id)
        if member["project_id"] != project_id:
            raise HTTPException(status_code=400, detail="member not in project")
    task = context.repo.update_task(task_id, proposed_owner_id=body.owner_id)
    context.repo.add_event(
        project_id=project_id,
        event_type="assignment.edited",
        actor="human:leader",
        payload={"task_id": task_id, "owner_id": body.owner_id, "note": body.note},
    )
    return task


@router.post("/projects/{project_id}/approve-assignments")
def approve_assignments(project_id: str, request: Request) -> dict[str, Any]:
    return {"assignments": ctx(request).planner.approve(project_id)}


@router.post("/projects/{project_id}/agent/run")
def run_agent(project_id: str, request: Request) -> dict[str, Any]:
    context = ctx(request)
    state = context.workflow.run(project_id)
    return {
        "run": {
            "audits": len(state.get("audits", [])),
            "risks": len(state.get("risks", [])),
            "interventions": len(state.get("interventions", [])),
            "replans": len(state.get("replans", [])),
            "errors": state.get("errors", []),
        },
        "dashboard": context.dashboard.leader(project_id),
    }


@router.get("/projects/{project_id}/dashboard")
def dashboard(project_id: str, request: Request) -> dict[str, Any]:
    return ctx(request).dashboard.leader(project_id)


@router.get("/projects/{project_id}/events")
def events(project_id: str, request: Request, limit: int = 50) -> list[dict[str, Any]]:
    return ctx(request).repo.list_events(project_id, limit=min(limit, 200))


@router.get("/projects/{project_id}/risks")
def risks(project_id: str, request: Request, status: str | None = "open") -> list[dict[str, Any]]:
    return ctx(request).repo.list_risks(project_id, status=status)


@router.post("/projects/{project_id}/copilot/leader")
def leader_copilot(
    project_id: str, body: CopilotMessage, request: Request
) -> dict[str, Any]:
    return ctx(request).copilot.leader_reply(
        project_id, body.message, body.request_id, use=body.use, uploads=body.uploads
    )


@router.post("/replans/{proposal_id}/decision")
def decide_replan(
    proposal_id: str, body: ReplanDecision, request: Request
) -> dict[str, Any]:
    context = ctx(request)
    proposal = context.repo.require_replan(proposal_id)
    return context.replanner.decide(proposal["project_id"], proposal_id, body.accepted)


@router.get("/projects/{project_id}/delivery.zip")
def delivery(project_id: str, request: Request) -> Response:
    payload, filename = ctx(request).delivery.build(project_id)
    disposition = (
        'attachment; filename="teamplane_delivery.zip"; '
        f"filename*=UTF-8''{quote(filename)}"
    )
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": disposition},
    )
