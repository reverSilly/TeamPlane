from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ProjectCreate(BaseModel):
    title: str
    brief: str
    course: str = ""
    deadline: datetime


class MemberCreate(BaseModel):
    name: str
    role: str = "member"
    email: str = ""
    skills: list[str] = Field(default_factory=list)
    available_hours: float = Field(default=8.0, gt=0)
    preferences: list[str] = Field(default_factory=list)
    evidence_links: list[str] = Field(default_factory=list)
    busy_windows: list[str] = Field(default_factory=list)


class ArtifactSubmit(BaseModel):
    member_id: str
    filename: str
    content: str | None = None
    external_uri: str | None = None
    kind: str = "document"
    metadata: dict[str, Any] = Field(default_factory=dict)


class BlockerCreate(BaseModel):
    member_id: str
    summary: str
    needs_help_with: str = ""


class AssignmentEdit(BaseModel):
    owner_id: str | None
    note: str = ""


class CopilotMessage(BaseModel):
    message: str
    member_id: str | None = None


class ReplanDecision(BaseModel):
    accepted: bool
    note: str = ""


class BlockedByCreate(BaseModel):
    dependency_id: str
    note: str = ""


class ReviewDecision(BaseModel):
    """A person's call on a piece of work. The checker never fills this in."""

    decision: str = "accept"  # accept | revise
    note: str = ""


class InterventionAck(BaseModel):
    member_id: str
    note: str = ""


class HandoffCheck(BaseModel):
    member_id: str
    outcome: Literal["passed", "failed"]
    note: str = Field(min_length=1, max_length=1000)
    unblock: bool = False
