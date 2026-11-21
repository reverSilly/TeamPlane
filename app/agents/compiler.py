from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.agents.llm import LLMClient
from app.agents.registry import get_agent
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
            system=get_agent("compiler").system,
            user=(
                f"项目名称：{project['title']}\n"
                f"课程：{project.get('course') or '未注明'}\n"
                f"最终截止：{iso(deadline)}\n"
                f"项目说明与资料：\n{project['brief']}\n\n"
                "请编译 Manifest。任务数量控制在 3-7 个，适合 2-5 人并行。"
            ),
            schema_hint={
                "schema_version": "0.1",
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
            payload.setdefault("schema_version", "0.1")
            payload.setdefault("title", project["title"])
            payload["deadline"] = iso(deadline)
            payload.setdefault("communication", CommunicationPolicy().model_dump())
            for task in payload.get("tasks") or []:
                task["release_policy"] = "leader_gate"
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
        total = max((deadline - now).total_seconds(), 3600)
        fractions = [0.35, 0.62, 0.84, 1.0]
        due_dates = [now + timedelta(seconds=total * fraction) for fraction in fractions]
        evidence_dates = [due - timedelta(hours=12) for due in due_dates]

        brief_lines = [
            line.strip(" -•\t")
            for line in project["brief"].splitlines()
            if len(line.strip()) > 4
        ]
        technical = any(
            token in project["brief"].lower()
            for token in ("json", "接口", "数据", "api", "代码", "程序", "系统")
        )

        requirements = [
            Requirement(
                id=f"R{index + 1}",
                title=line[:120],
                source_ref="project-brief",
                must_pass=True,
            )
            for index, line in enumerate(brief_lines[:6])
        ] or [Requirement(id="R1", title="按课程要求提交完整成果", source_ref="project-brief")]

        contracts = []
        if technical:
            contracts.append(
                ContractSpec(
                    id="C1",
                    name="核心数据交付契约",
                    description="供下游分析或可视化任务读取的结构化数据。",
                    producer_task="T2",
                    consumer_tasks=["T3"],
                    format="json",
                    required_fields=["user_id", "started_at", "distance_km"],
                )
            )

        deliverables = [
            ManifestDeliverable(id="D1", title="项目成果文件", artifact_kind="archive"),
            ManifestDeliverable(id="D2", title="最终报告", artifact_kind="document"),
            ManifestDeliverable(id="D3", title="演示材料", artifact_kind="document"),
        ]
        tasks = [
            ManifestTask(
                id="T1",
                title="需求澄清与方案设计",
                description="核对评分要求、确认数据与工具约束，形成可执行方案和接口草案。",
                required_skills=["research", "writing"],
                estimated_hours=4,
                due_at=due_dates[0],
                evidence_due_at=evidence_dates[0],
                deliverables=[
                    ManifestDeliverable(id="D1-1", title="方案与需求记录", artifact_kind="document")
                ],
                acceptance_checks=["覆盖必须满足的要求", "给出输入输出边界", "列出仍未确认的问题"],
            ),
            ManifestTask(
                id="T2",
                title="核心实现与数据处理",
                description="完成主要功能或数据分析，并产出可被下游直接消费的中间成果。",
                depends_on=["T1"],
                required_skills=["python"] if technical else ["implementation"],
                estimated_hours=8,
                due_at=due_dates[1],
                evidence_due_at=evidence_dates[1],
                deliverables=[
                    ManifestDeliverable(id="D1-2", title="核心实现或数据结果", artifact_kind="code"),
                    ManifestDeliverable(id="D1-3", title="接口样例", artifact_kind="data"),
                ],
                acceptance_checks=["核心路径可运行", "输出字段与契约一致", "无占位符或空实现"],
                output_contract_id="C1" if technical else None,
            ),
            ManifestTask(
                id="T3",
                title="验证、可视化与集成",
                description="对核心成果进行验证，完成图表或界面集成，记录失败案例。",
                depends_on=["T2"],
                required_skills=["testing", "visualization"],
                estimated_hours=6,
                due_at=due_dates[2],
                evidence_due_at=evidence_dates[2],
                deliverables=[
                    ManifestDeliverable(id="D1-4", title="验证结果与图表", artifact_kind="document")
                ],
                acceptance_checks=["包含可复现的验证步骤", "图表与数据来源一致", "说明已知局限"],
            ),
            ManifestTask(
                id="T4",
                title="报告撰写与交付",
                description="整合全过程证据，按 Rubric 撰写报告并准备演示。",
                depends_on=["T2", "T3"],
                required_skills=["writing", "presentation"],
                estimated_hours=5,
                due_at=due_dates[3],
                evidence_due_at=evidence_dates[3],
                deliverables=[
                    ManifestDeliverable(id="D2", title="最终报告草稿", artifact_kind="document"),
                    ManifestDeliverable(id="D3", title="演示提纲", artifact_kind="document"),
                ],
                acceptance_checks=["逐项对应评分标准", "结论有数据引用", "术语和格式统一"],
            ),
        ]
        return ProjectManifest(
            title=project["title"],
            course=project.get("course", ""),
            summary="由项目说明自动编译的 MVP 任务图；建议 Leader 在批准前核对验收项。",
            deadline=deadline,
            requirements=requirements,
            contracts=contracts,
            tasks=tasks,
            deliverables=deliverables,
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