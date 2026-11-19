from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.profiles.models import ProfileIngestRequest

router = APIRouter(prefix="/api", tags=["profiles"])


def ctx(request: Request):
    return request.app.state.ctx


@router.get("/profiles/providers")
def list_profile_providers(request: Request) -> dict[str, Any]:
    return {"providers": ctx(request).profiles.providers.list_names()}


@router.get("/projects/{project_id}/profiles")
def list_project_profiles(project_id: str, request: Request) -> dict[str, Any]:
    context = ctx(request)
    context.repo.require_project(project_id)
    members = context.repo.list_members(project_id)
    return {
        "project_id": project_id,
        "profiles": context.profiles.summarize_for_compiler(project_id, members),
    }


@router.get("/projects/{project_id}/profiles/{member_id}")
def get_member_profile(project_id: str, member_id: str, request: Request) -> dict[str, Any]:
    context = ctx(request)
    context.repo.require_project(project_id)
    profile = context.profiles.get_profile(project_id, member_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="member profile not found")
    return {"profile": profile.model_dump(mode="json")}


@router.post("/projects/{project_id}/profiles/{member_id}/ingest")
def ingest_member_profile(
    project_id: str,
    member_id: str,
    body: ProfileIngestRequest,
    request: Request,
) -> dict[str, Any]:
    """Ingest member capability signals via a registered provider (manual/survey/github)."""
    context = ctx(request)
    context.repo.require_project(project_id)
    member = context.repo.require_member(member_id)
    if member["project_id"] != project_id:
        raise ValueError("member does not belong to this project")
    profile = context.profiles.ingest(
        project_id=project_id,
        member_id=member_id,
        provider_name=body.provider,
        payload=body.payload,
        display_name=body.display_name or member["name"],
    )
    context.repo.add_event(
        project_id=project_id,
        event_type="profile.updated",
        actor=f"profile:{body.provider}",
        payload={"member_id": member_id, "provider": body.provider, "skill_count": len(profile.skills)},
    )
    return {"profile": profile.model_dump(mode="json")}
