from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class CompilerSourceDoc(BaseModel):
    """A source document ingested into a compiler draft session."""

    id: str
    filename: str
    channel: str = "upload"  # upload | canvas | lms | paste
    rel_path: str
    char_count: int = 0
    extract_note: str = ""
    uploaded_at: str = ""


class SpecPatchOperation(BaseModel):
    """Structured partial DAG edit operation produced by Compiler or leader."""

    op: Literal["update_task", "reassign_task", "add_task", "remove_task"]
    task_key: str
    title: str | None = None
    description: str | None = None
    owner_id: str | None = None
    depends_on: list[str] | None = None
    acceptance_checks: list[str] | None = None
    release_policy: str | None = None  # auto_pass | leader_gate
    estimated_hours: float | None = None
    reason: str = ""


class CompilerDraftTurn(BaseModel):
    turn: int
    instruction: str
    summary: str
    applied_ops: list[SpecPatchOperation] = Field(default_factory=list)
    created_at: str = ""


class CompilerDraftSession(BaseModel):
    """Isolated multi-turn compiler session; never mutates Core Event Sourcing until committed."""

    id: str
    project_id: str
    mode: Literal["initial", "partial_edit"] = "partial_edit"
    source_docs: list[CompilerSourceDoc] = Field(default_factory=list)
    turns: list[CompilerDraftTurn] = Field(default_factory=list)
    candidate_manifest: dict[str, Any] | None = None
    owner_overrides: dict[str, str] = Field(default_factory=dict)  # manifest_key -> member_id
    pending_ops: list[SpecPatchOperation] = Field(default_factory=list)
    status: Literal["drafting", "committed", "discarded"] = "drafting"
    created_at: str = ""
    updated_at: str = ""


class CompilerSessionCreate(BaseModel):
    mode: Literal["initial", "partial_edit"] = "partial_edit"


class CompilerIterateRequest(BaseModel):
    instruction: str = ""
    patch_operations: list[SpecPatchOperation] = Field(default_factory=list)


class CompilerCommitRequest(BaseModel):
    reason: str = ""
