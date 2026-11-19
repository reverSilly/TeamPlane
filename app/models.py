from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


class ProjectStatus(StrEnum):
    DRAFT = "draft"
    MANIFEST_READY = "manifest_ready"
    ACTIVE = "active"
    AT_RISK = "at_risk"
    DELIVERING = "delivering"
    COMPLETE = "complete"


class TaskStatus(StrEnum):
    PROPOSED = "proposed"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    EVIDENCE_RECEIVED = "evidence_received"
    NEEDS_REVISION = "needs_revision"
    ACCEPTED = "accepted"
    BLOCKED = "blocked"


class ReleasePolicy(StrEnum):
    """Whether the audit agent can pass this task automatically or must wait for leader sign-off."""

    AUTO_PASS = "auto_pass"
    LEADER_GATE = "leader_gate"


class EvidenceState(StrEnum):
    """Runtime execution state of an artifact audit on Layer 2."""

    MISSING = "missing"
    RECEIVED = "received"
    REVIEWED = "reviewed"
    MANUAL_REVIEW_REQUIRED = "manual_review_required"
    ACCEPTED = "accepted"
    REVISE_REQUESTED = "revise_requested"
    BLOCKED = "blocked"


class RiskLevel(StrEnum):
    INFO = "info"
    WATCH = "watch"
    HIGH = "high"
    CRITICAL = "critical"


class RiskStatus(StrEnum):
    OPEN = "open"
    MITIGATED = "mitigated"
    RESOLVED = "resolved"
    DEFERRED = "deferred"


class InterventionStatus(StrEnum):
    DELIVERED = "delivered"
    ACKNOWLEDGED = "acknowledged"
    ESCALATED = "escalated"
    CLOSED = "closed"


class ReplanStatus(StrEnum):
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class CriterionReview(BaseModel):
    """One acceptance criterion read against the artifact, grounded in a quote."""

    criterion: str
    quote: str = ""
    comment: str = ""


class Requirement(BaseModel):
    id: str
    title: str
    source_ref: str = ""
    weight: float = 1.0
    must_pass: bool = True


class ContractSpec(BaseModel):
    id: str
    name: str
    description: str = ""
    producer_task: str
    consumer_tasks: list[str] = Field(default_factory=list)
    format: str = "json"
    required_fields: list[str] = Field(default_factory=list)


class ManifestDeliverable(BaseModel):
    id: str
    title: str
    artifact_kind: str = "document"
    required: bool = True


class ManifestTask(BaseModel):
    id: str
    title: str
    description: str
    depends_on: list[str] = Field(default_factory=list)
    required_skills: list[str] = Field(default_factory=list)
    estimated_hours: float = 4.0
    due_at: datetime | None = None
    evidence_due_at: datetime | None = None
    deliverables: list[ManifestDeliverable] = Field(default_factory=list)
    acceptance_checks: list[str] = Field(default_factory=list)
    output_contract_id: str | None = None
    release_policy: ReleasePolicy = ReleasePolicy.AUTO_PASS

    @field_validator("estimated_hours")
    @classmethod
    def positive_hours(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("estimated_hours must be positive")
        return value


class CommunicationPolicy(BaseModel):
    private_first: bool = True
    no_public_ranking: bool = True
    member_can_see_shared_summary: bool = True
    leader_escalation_requires_dependency_impact: bool = True


class ProjectManifest(BaseModel):
    schema_version: str = "0.2"
    title: str
    course: str = ""
    summary: str = ""
    deadline: datetime
    requirements: list[Requirement] = Field(default_factory=list)
    contracts: list[ContractSpec] = Field(default_factory=list)
    tasks: list[ManifestTask] = Field(min_length=1)
    deliverables: list[ManifestDeliverable] = Field(default_factory=list)
    communication: CommunicationPolicy = Field(default_factory=CommunicationPolicy)

    @model_validator(mode="after")
    def validate_graph(self) -> "ProjectManifest":
        ids = [task.id for task in self.tasks]
        if len(ids) != len(set(ids)):
            raise ValueError("task ids must be unique")
        known = set(ids)
        for task in self.tasks:
            unknown = set(task.depends_on) - known
            if unknown:
                raise ValueError(f"task {task.id} depends on unknown tasks: {sorted(unknown)}")
        if _has_cycle({task.id: task.depends_on for task in self.tasks}):
            raise ValueError("task dependency graph must be acyclic")
        contract_ids = {contract.id for contract in self.contracts}
        for task in self.tasks:
            if task.output_contract_id and task.output_contract_id not in contract_ids:
                raise ValueError(
                    f"task {task.id} references unknown contract {task.output_contract_id}"
                )
        return self


def _has_cycle(graph: dict[str, list[str]]) -> bool:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for neighbor in graph.get(node, []):
            if visit(neighbor):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    return any(visit(node) for node in graph)


class EvidenceResult(BaseModel):
    """Output of the tool-using Audit Agent (or manual review fallback)."""

    artifact_id: str
    task_id: str
    state: EvidenceState
    summary: str
    report: str = ""
    reviews: list[CriterionReview] = Field(default_factory=list)
    actions_taken: list[dict[str, Any]] = Field(default_factory=list)
    manual_review_required: bool = False
    model: str = ""
    rubric_version: str = "0.4"


class DagNodeChange(BaseModel):
    task_id: str
    manifest_key: str
    title: str
    direction: str  # target | upstream | downstream
    old_status: str
    new_status: str | None = None
    old_criteria: list[str] = Field(default_factory=list)
    new_criteria: list[str] | None = None
    reason: str = ""


class DagChangePreview(BaseModel):
    """Preview of Layer 1 Spec DAG changes & Layer 2 recomputation, awaiting leader approval."""

    id: str
    project_id: str
    task_id: str
    action: str  # reject | force_approve | update_spec
    reason: str
    summary: str
    node_changes: list[DagNodeChange] = Field(default_factory=list)
    contract_notes: list[str] = Field(default_factory=list)
    status: str = "pending"


class RiskOption(BaseModel):
    id: str
    label: str
    requires_leader_approval: bool = True


class ReplanChange(BaseModel):
    action: str
    task_id: str
    detail: str
    target_member_id: str | None = None


class Profile(BaseModel):
    """Task-fit profile, deliberately not a global person score."""

    skills: list[str] = Field(default_factory=list)
    available_hours: float = 8.0
    preferences: list[str] = Field(default_factory=list)
    evidence_links: list[str] = Field(default_factory=list)
    busy_windows: list[str] = Field(default_factory=list)
