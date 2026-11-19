from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

from app.repository import Repository
from app.services.extractors import resolve_artifact_path
from app.utils import iso


class DeliveryService:
    def __init__(self, repository: Repository, artifact_dir: Path | None = None):
        self.repo = repository
        self.artifact_dir = Path(artifact_dir) if artifact_dir is not None else None

    def build(self, project_id: str) -> tuple[bytes, str]:
        project = self.repo.require_project(project_id)
        tasks = self.repo.list_tasks(project_id)
        members = {member["id"]: member for member in self.repo.list_members(project_id)}
        buffer = io.BytesIO()
        report = self._report(project, tasks, members)
        evidence_export = []
        for task in tasks:
            evidence = self.repo.latest_evidence(task["id"])
            if evidence:
                evidence_export.append(
                    {
                        "task": task["title"],
                        "manifest_key": task["manifest_key"],
                        "state": evidence["state"],
                        "summary": evidence["summary"],
                        "report": evidence.get("report", ""),
                        "reviews": evidence.get("reviews", []),
                        "model": evidence.get("model", ""),
                    }
                )

        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                "manifest.json",
                json.dumps(project.get("manifest"), ensure_ascii=False, indent=2),
            )
            archive.writestr(
                "evidence.json",
                json.dumps(evidence_export, ensure_ascii=False, indent=2),
            )
            archive.writestr("report.md", report)
            for task in tasks:
                artifact = self.repo.latest_artifact(task["id"])
                if not artifact or not artifact.get("content_path"):
                    continue
                if self.artifact_dir is not None:
                    path = resolve_artifact_path(self.artifact_dir, artifact["content_path"])
                else:
                    raw = Path(artifact["content_path"])
                    path = raw if raw.is_file() else None
                if path is not None:
                    archive.write(
                        path,
                        arcname=f"artifacts/{task['manifest_key'] or task['id']}/{artifact['filename']}",
                    )
            archive.writestr(
                "README.txt",
                "TeamPlane delivery package\n"
                "Evidence states describe what was observed, not a person's effort.\n"
                f"Generated at {iso()}\n",
            )
        safe_title = "".join(char if char.isalnum() else "_" for char in project["title"])[:60]
        return buffer.getvalue(), f"{safe_title or 'teamplane'}_delivery.zip"

    def _report(
        self,
        project: dict[str, Any],
        tasks: list[dict[str, Any]],
        members: dict[str, dict[str, Any]],
    ) -> str:
        lines = [
            f"# {project['title']} — 交付证据报告",
            "",
            f"- 课程：{project.get('course') or '未注明'}",
            f"- 项目截止：{project['deadline']}",
            f"- 报告生成：{iso()}",
            "",
            "> 本报告以可审计产物为依据。证据缺失只表示“未能验证”，",
            "> 不应被解释为成员没有投入。",
            "",
            "## 任务与证据状态",
            "",
            "| 任务 | 负责人 | 任务状态 | 证据状态 | 最近产物 |",
            "| --- | --- | --- | --- | --- |",
        ]
        for task in tasks:
            owner = members.get(task.get("owner_id"), {}).get("name", "未分配")
            evidence = self.repo.latest_evidence(task["id"])
            artifact = self.repo.latest_artifact(task["id"])
            lines.append(
                f"| {task['title']} | {owner} | {task['status']} | "
                f"{evidence['state'] if evidence else 'missing'} | "
                f"{artifact['filename'] if artifact else '—'} |"
            )

        lines.extend(["", "## 风险与处理记录", ""])
        risks = self.repo.list_risks(project["id"])
        if not risks:
            lines.append("当前没有记录风险。")
        for risk in risks:
            lines.append(
                f"- **{risk['level']} / {risk['kind']}**：{risk['summary']} "
                f"（状态：{risk['status']}）"
            )

        lines.extend(["", "## 沟通与透明记录", ""])
        for item in self.repo.list_interventions(project["id"]):
            lines.append(
                f"- `{item['audience']}` · 第 {item['ladder_step']} 级 · "
                f"{item['created_at']}：{item['message'].splitlines()[0]}"
            )

        lines.extend(
            [
                "",
                "## 验收说明",
                "",
                "1. 所有任务必须由 Leader 基于最新证据记录进行人工验收。",
                "2. 自动化检查覆盖存在性、占位符、重复内容和接口字段；",
                "   语义质量检查为辅助项，不替代课程评分。",
                "3. 人员调整必须经过成员确认，系统不会自动替换负责人。",
            ]
        )
        return "\n".join(lines) + "\n"
