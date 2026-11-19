from __future__ import annotations

from datetime import datetime
from typing import Any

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
    """Direct leader call on a task."""

    decision: str = "accept"  # accept | revise
    note: str = ""


class DagPreviewRequest(BaseModel):
    """Request to preview Layer 1 Spec DAG change (reject, force_approve, update_spec)."""

    action: str  # reject | force_approve | update_spec
    reason: str = ""
    updated_description: str | None = None
    updated_criteria: list[str] | None = None
    updated_dependencies: list[str] | None = None
    updated_release_policy: str | None = None  # auto_pass | leader_gate


class DagPreviewDecision(BaseModel):
    approved: bool
    note: str = ""


class ManualAuditAction(BaseModel):
    """Equal-capability actions for human reviewer in Manual Audit UI."""

    reviewer_id: str | None = None
    new_status: str | None = None  # in_progress | needs_revision | accepted | blocked
    progress_summary: str = ""
    notify_member_message: str = ""
    report_to_leader_message: str = ""


class InterventionAck(BaseModel):
    member_id: str
    note: str = ""
