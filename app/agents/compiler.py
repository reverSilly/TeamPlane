from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.agents.llm import LLMClient
from app.agents.prompts import COMPILER_SYSTEM
from app.models import (
    CommunicationPolicy,
    ContractSpec,
    ManifestDeliverable,
    ManifestTask,
    ProjectManifest,
    ProjectStatus,
    Requirement,
)
from app.repository import Repository
from app.utils import iso, parse_iso, utcnow


class ProjectCompiler:
    """Compile a brief into a declarative, reviewable project manifest."""

    def __init__(self, repository: Repository, llm: LLMClient):
        self.repo = repository
        self.llm = llm

    def compile(self, project_id: str) -> ProjectManifest:
        project = self.repo.require_project(project_id)
        deadline = parse_iso(project["deadline"]) or (utcnow() + timedelta(days=14))
        manifest = self._compile_with_llm(project, deadline) or self._fallback(project, deadline)
        self._persist(project_id, manifest)
        self.repo.update_project(
            project_id,
            status=ProjectStatus.MANIFEST_READY.value,
            manifest_json=manifest.model_dump_json(),
            manifest_approved_at=None,
            assignment_approved_at=None,
        )
        self.repo.add_event(
            project_id=project_id,
            event_type="manifest.compiled",
            actor="agent:project-compiler",
            payload={
                "task_count": len(manifest.tasks),
                "requirement_count": len(manifest.requirements),
                "mode": "llm" if self.llm.enabled else "manual",
            },
        )
        return manifest

    def approve(self, project_id: str) -> ProjectManifest:
        project = self.repo.require_project(project_id)
        if not project.get("manifest"):
            raise ValueError("project has no compiled manifest")
        manifest = ProjectManifest.model_validate(project["manifest"])
        self.repo.update_project(
            project_id,
            manifest_approved_at=iso(),
            status=ProjectStatus.ACTIVE.value,
        )
        self.repo.add_event(
            project_id=project_id,
            event_type="manifest.approved",
            actor="human:leader",
            payload={"task_count": len(manifest.tasks)},
        )
        return manifest

    def _persist(self, project_id: str, manifest: ProjectManifest) -> None:
        self.repo.delete_tasks(project_id)
        for spec in manifest.tasks:
            self.repo.create_task(
                project_id=project_id,
                manifest_key=spec.id,
                title=spec.title,
                description=spec.description,
                status="proposed",
                release_policy=spec.release_policy.value,
                dependencies=spec.depends_on,
                required_skills=spec.required_skills,
                acceptance_criteria=spec.acceptance_checks,
                expected_artifacts=[item.model_dump() for item in spec.deliverables],
                output_contract_id=spec.output_contract_id,
                estimated_hours=spec.estimated_hours,
                due_at=iso(spec.due_at) if spec.due_at else None,
                evidence_due_at=iso(spec.evidence_due_at) if spec.evidence_due_at else None,
            )

    def _compile_with_llm(
        self, project: dict[str, Any], deadline: datetime
    ) -> ProjectManifest | None:
        payload = self.llm.json(
            system=COMPILER_SYSTEM,
            user=(
                f"项目名称：{project['title']}\n"
                f"课程：{project.get('course') or '未注明'}\n"
                f"最终截止：{iso(deadline)}\n"
                f"项目说明与资料：\n{project['brief']}\n\n"
                "请编译 Manifest。任务数量控制在 3-7 个，适合 2-5 人并行。"
            ),
            schema_hint={
                "schema_version": "0.2",
                "title": "string",
                "deadline": "ISO-8601",
                "summary": "string",
                "requirements": [
                    {"id": "R1", "title": "string", "source_ref": "string", "must_pass": True}
                ],
                "contracts": [
                    {
                        "id": "C1",
                        "name": "string",
                        "producer_task": "T1",
                        "consumer_tasks": ["T2"],
                        "format": "json",
                        "required_fields": ["field"],
                    }
                ],
                "tasks": [
                    {
                        "id": "T1",
                        "title": "string",
                        "description": "string",
                        "depends_on": [],
                        "required_skills": ["python"],
                        "estimated_hours": 4,
                        "due_at": "ISO-8601",
                        "evidence_due_at": "ISO-8601",
                        "deliverables": [
                            {"id": "D1", "title": "string", "artifact_kind": "document"}
                        ],
                        "acceptance_checks": ["string"],
                        "output_contract_id": None,
                        "release_policy": "auto_pass | leader_gate",
                    }
                ],
                "deliverables": [
                    {"id": "D0", "title": "string", "artifact_kind": "document"}
                ],
            },
        )
        if not payload:
            return None
        try:
            payload.setdefault("schema_version", "0.2")
            payload.setdefault("title", project["title"])
            payload["deadline"] = iso(deadline)
            payload.setdefault("communication", CommunicationPolicy().model_dump())
            self._normalize_dates(payload, deadline)
            return ProjectManifest.model_validate(payload)
        except Exception:
            return None

    @staticmethod
    def _normalize_dates(payload: dict[str, Any], deadline: datetime) -> None:
        tasks = payload.get("tasks") or []
        count = max(len(tasks), 1)
        for index, task in enumerate(tasks):
            if not task.get("due_at"):
                fraction = (index + 1) / count
                task["due_at"] = iso(deadline - timedelta(days=max(0.0, (1 - fraction) * 3)))
            due = parse_iso(task["due_at"]) or deadline
            if not task.get("evidence_due_at"):
                task["evidence_due_at"] = iso(due - timedelta(hours=12))

    def _fallback(self, project: dict[str, Any], deadline: datetime) -> ProjectManifest:
        now = utcnow()
        return ProjectManifest(
            title=project["title"],
            course=project.get("course", ""),
            summary="当前未配置可用模型，已生成单节点占位任务供组长在看板中手动拆分。",
            deadline=deadline,
            requirements=[
                Requirement(id="R1", title="按项目说明完成交付", source_ref="project-brief")
            ],
            contracts=[],
            tasks=[
                ManifestTask(
                    id="T1",
                    title="项目主任务（待组长手动拆分）",
                    description=project.get("brief", "")[:500],
                    estimated_hours=8,
                    due_at=deadline,
                    evidence_due_at=max(now, deadline - timedelta(hours=12)),
                    deliverables=[
                        ManifestDeliverable(id="D1", title="项目交付物", artifact_kind="document")
                    ],
                    acceptance_checks=["由组长人工审核确认"],
                )
            ],
            deliverables=[
                ManifestDeliverable(id="D1", title="项目交付物", artifact_kind="document")
            ],
            communication=CommunicationPolicy(),
        )


def manifest_from_project(project: dict[str, Any]) -> ProjectManifest | None:
    raw = project.get("manifest")
    if not raw:
        return None
    return ProjectManifest.model_validate(raw)


def resolve_manifest_task(project: dict[str, Any], manifest_key: str) -> dict[str, Any] | None:
    for task in project.get("tasks", []):
        if task.get("manifest_key") == manifest_key:
            return task
    return None


def task_contract(manifest: ProjectManifest | None, contract_id: str | None):
    if not manifest or not contract_id:
        return None
    return next((contract for contract in manifest.contracts if contract.id == contract_id), None)


def load_manifest(project: dict[str, Any]) -> ProjectManifest | None:
    return ProjectManifest.model_validate(project["manifest"]) if project.get("manifest") else None
