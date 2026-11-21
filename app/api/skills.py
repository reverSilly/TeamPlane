from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.agents.registry import list_agents

router = APIRouter(prefix="/api", tags=["skills"])


def ctx(request: Request):
    return request.app.state.ctx


class SkillBody(BaseModel):
    name: str = ""
    description: str = ""
    kind: str = "text"
    scope: str = "global"
    project_id: str | None = None
    system_prompt: str = ""
    tools: list[str] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class SkillPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    kind: str | None = None
    system_prompt: str | None = None
    tools: list[str] | None = None
    config: dict[str, Any] | None = None
    enabled: bool | None = None


class SkillRunBody(BaseModel):
    project_id: str | None = None
    instruction: str = ""
    member_id: str | None = None
    image_paths: list[str] = Field(default_factory=list)


@router.get("/skills")
def list_skills(request: Request, project_id: str | None = None) -> dict[str, Any]:
    context = ctx(request)
    if project_id:
        context.repo.require_project(project_id)
    return {"skills": context.skills.list(project_id)}


@router.post("/skills")
def create_skill(body: SkillBody, request: Request) -> dict[str, Any]:
    context = ctx(request)
    if body.project_id:
        context.repo.require_project(body.project_id)
    skill = context.skills.create(body.model_dump())
    if skill.get("project_id"):
        context.repo.add_event(
            project_id=skill["project_id"],
            event_type="skill.created",
            actor="human:settings",
            payload={"skill": skill["name"], "kind": skill["kind"]},
        )
    return {"skill": skill}


@router.patch("/skills/{skill_id}")
def update_skill(skill_id: str, body: SkillPatch, request: Request) -> dict[str, Any]:
    context = ctx(request)
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    return {"skill": context.skills.update(skill_id, fields)}


@router.delete("/skills/{skill_id}")
def delete_skill(skill_id: str, request: Request) -> dict[str, Any]:
    context = ctx(request)
    context.skills.delete(skill_id)
    return {"deleted": skill_id}


@router.post("/skills/{name}/run")
def run_skill(name: str, body: SkillRunBody, request: Request) -> dict[str, Any]:
    """Run one skill and return the produced file plus the raw text."""
    context = ctx(request)
    if body.project_id:
        context.repo.require_project(body.project_id)
    result = context.skills.run(
        name=name,
        project_id=body.project_id,
        instruction=body.instruction,
        member_id=body.member_id,
        image_paths=list(body.image_paths),
    )
    return {"result": result}


@router.get("/skill-outputs")
def list_skill_outputs(request: Request, project_id: str | None = None, limit: int = 50) -> dict[str, Any]:
    context = ctx(request)
    rows = context.repo.list_skill_outputs(project_id, limit=limit)
    return {
        "outputs": [
            {
                **row,
                "download_url": f"/api/skill-outputs/{row['id']}/download",
                "exists": Path(row["path"]).exists(),
            }
            for row in rows
        ]
    }


@router.get("/skill-outputs/{output_id}/download")
def download_skill_output(output_id: str, request: Request) -> FileResponse:
    context = ctx(request)
    row = context.repo.require_skill_output(output_id)
    path = Path(row["path"]).resolve()
    # 路径来自数据库，仍然做一次目录约束：即使记录被写坏，也不会把任意本机文件
    # 通过下载接口送出去。
    roots = [
        Path(context.settings.export_dir).resolve(),
        Path(context.settings.artifact_dir).resolve(),
    ]
    if not any(path.is_relative_to(root) for root in roots) or not path.is_file():
        raise KeyError(f"文件已不在磁盘上：{row['filename']}")
    return FileResponse(path, media_type="application/octet-stream", filename=row["filename"])


@router.get("/agents")
def agents_catalogue() -> dict[str, Any]:
    """The agent registry as data: what each agent is allowed to do."""
    return {"agents": list_agents()}
