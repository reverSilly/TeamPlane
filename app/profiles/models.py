from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ProfileSource(StrEnum):
    MANUAL = "manual"
    SURVEY = "survey"
    GITHUB = "github"
    INFERRED = "inferred"


class SkillEvidence(BaseModel):
    skill: str
    level: str = "familiar"  # beginner | familiar | proficient | expert
    evidence: str = ""
    source: ProfileSource = ProfileSource.MANUAL


class MemberProfile(BaseModel):
    """Stand-alone structured capability profile for a project member."""

    member_id: str
    project_id: str
    display_name: str = ""
    bio: str = ""
    skills: list[SkillEvidence] = Field(default_factory=list)
    preferred_roles: list[str] = Field(default_factory=list)
    available_hours_per_week: float = 8.0
    constraints: list[str] = Field(default_factory=list)
    external_links: dict[str, str] = Field(default_factory=dict)
    source_snapshots: list[dict[str, Any]] = Field(default_factory=list)
    updated_at: str = ""


class ProfileIngestRequest(BaseModel):
    provider: str = "manual"  # manual | survey | github | custom registered name
    display_name: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
