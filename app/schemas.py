from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ProjectCreate(BaseModel):
    title: str
    brief: str
    course: str = ""
    deadline: datetime
    # 组长是项目里第一个成员：组长对话的线程归属就是这个成员的 id，
    # 空项目没有组长时提问无处落库，看起来就像「对话被清空」。
    owner_name: str = ""


class ProjectEdit(BaseModel):
    member_id: str
    title: str = Field(min_length=1, max_length=80)
    brief: str = Field(min_length=8)
    course: str = Field(default="", max_length=80)


class LeaderChange(BaseModel):
    """把项目里的某个成员立为组长（创建者默认是组长，之后可以换人）。"""

    member_id: str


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


class AssistanceUpdate(BaseModel):
    member_id: str
    action: Literal["progress", "resolve"]
    note: str = Field(min_length=1, max_length=1000)


class BlockerCreate(BaseModel):
    member_id: str
    summary: str
    needs_help_with: str = ""


class AssignmentEdit(BaseModel):
    owner_id: str | None
    note: str = ""


class CopilotMessage(BaseModel):
    request_id: str | None = Field(default=None, min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=6000)
    member_id: str | None = None
    # Per-question overrides so the answer style is a user choice, not a
    # deployment-wide setting: show_thinking controls the reasoning pane,
    # deep switches to the reasoning model for the hard questions.
    show_thinking: bool | None = None
    deep: bool = False
    # Tools the user pinned for this one question: skills / agents / mcp /
    # plugins. Empty means "let the assistant decide".
    use: dict[str, list[str]] | None = None
    # Files the user attached to this question (chat_uploads ids). The agent
    # reads them with read_upload and can save them into the shared space.
    uploads: list[str] | None = None


class ReplanDecision(BaseModel):
    accepted: bool
    note: str = ""


class BlockedByCreate(BaseModel):
    dependency_id: str
    note: str = ""


class ReviewDecision(BaseModel):
    """A person's call on a piece of work. The checker never fills this in."""

    expected_artifact_id: str | None = None
    expected_updated_at: str | None = None
    decision: Literal["accept", "revise"] = "accept"  # accept | revise
    note: str = ""


class HandoffCheck(BaseModel):
    member_id: str
    outcome: Literal["passed", "failed"]
    note: str = Field(min_length=1, max_length=1000)
    unblock: bool = False
    request_id: str | None = None


class ShareMessage(BaseModel):
    body: str = Field(min_length=1, max_length=6000)
    audience: Literal["project", "selected"]
    recipients: list[str] = Field(default_factory=list, max_length=100)


class ManualAuditAction(BaseModel):
    reviewer_id: str | None = None
    expected_artifact_id: str | None = None
    expected_updated_at: str | None = None
    new_status: Literal["in_progress", "needs_revision", "accepted", "blocked", "evidence_received"] | None = None
    progress_summary: str = Field(default="", max_length=3000)
    notify_member_message: str = Field(default="", max_length=3000)
    report_to_leader_message: str = Field(default="", max_length=3000)


class DagPreviewRequest(BaseModel):
    action: Literal["reject", "force_approve", "update_spec"]
    reason: str = Field(min_length=1, max_length=1500)
    updated_description: str | None = Field(default=None, max_length=5000)
    updated_criteria: list[str] | None = Field(default=None, max_length=50)
    updated_dependencies: list[str] | None = Field(default=None, max_length=100)
    updated_release_policy: Literal["auto_pass", "leader_gate"] | None = None


class DagPreviewDecision(BaseModel):
    approved: bool
    note: str = Field(default="", max_length=1500)


class InterventionAck(BaseModel):
    member_id: str
    note: str = Field(default="", max_length=1000)
