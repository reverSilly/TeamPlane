from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from app.schemas import (
    AssignmentEdit,
    CopilotMessage,
    MemberCreate,
    ProjectCreate,
    ReplanDecision,
)
from app.utils import iso, parse_iso

router = APIRouter(prefix="/api", tags=["projects"])


def ctx(request: Request):
    return request.app.state.ctx


@router.get("/bootstrap")
def bootstrap(request: Request) -> dict[str, Any]:
    context = ctx(request)
    projects = context.repo.list_projects()
    if not projects:
        return {"projects": [], "demo_project_id": None}
    project = projects[0]
    return {
        "projects": [
            {"id": item["id"], "title": item["title"], "status": item["status"]}
            for item in projects
        ],
        "demo_project_id": project["id"],
        "members": context.repo.list_members(project["id"]),
    }


@router.post("/projects")
def create_project(body: ProjectCreate, request: Request) -> dict[str, Any]:
    deadline = parse_iso(body.deadline)
    if not deadline:
        raise HTTPException(status_code=400, detail="invalid deadline")
    project = ctx(request).repo.create_project(
        title=body.title,
        brief=body.brief,
        course=body.course,
        deadline=iso(deadline),
    )
    ctx(request).repo.add_event(
        project_id=project["id"],
        event_type="project.created",
        actor="human:leader",
        payload={"title": project["title"]},
    )
    return project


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
    member = context.repo.add_member(project_id=project_id, **body.model_dump())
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
    return ctx(request).copilot.leader_reply(project_id, body.message)


@router.post("/replans/{proposal_id}/decision")
def decide_replan(
    proposal_id: str, body: ReplanDecision, request: Request
) -> dict[str, Any]:
    context = ctx(request)
    proposal = context.repo.require_replan(proposal_id)
    from app.agents.replanner import Replanner

    replanner = Replanner(context.repo)
    return replanner.decide(proposal["project_id"], proposal_id, body.accepted)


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
