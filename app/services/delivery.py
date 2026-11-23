from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

from app.repository import Repository
from app.utils import iso, safe_filename


class DeliveryService:
    def __init__(self, repository: Repository, artifact_dir: Path):
        self.repo = repository
        self.artifact_dir = Path(artifact_dir).resolve()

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
                        "recommendation": evidence.get("recommendation", ""),
                        "report": evidence.get("report", ""),
                        "reviews": evidence.get("reviews", []),
                        "model": evidence.get("model", ""),
                    }
                )

        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(project.get("manifest"), ensure_ascii=False, indent=2))
            archive.writestr("evidence.json", json.dumps(evidence_export, ensure_ascii=False, indent=2))
            archive.writestr("report.md", report)
            files = []
            archived_artifacts = set()
            approved = self.repo._all(
                """SELECT d.*, s.artifact_id, a.version FROM deliverables d
                   LEFT JOIN submission_links s ON s.deliverable_id=d.id
                   LEFT JOIN artifacts a ON a.id=s.artifact_id
                   WHERE d.project_id=? AND d.status='approved' ORDER BY d.created_at,d.id""",
                (project_id,),
            )

            def add_file(row, folder, status, task_key, version, author, approved_file=False):
                filename = safe_filename(row["filename"])
                entry = f"{folder}/{row['id']}/{filename}"
                path = Path(row["content_path"]).resolve() if row.get("content_path") else None
                available = bool(path and path.is_relative_to(self.artifact_dir) and path.is_file())
                if available:
                    archive.write(path, arcname=entry)
                elif approved_file and not row.get("external_uri"):
                    raise ValueError(f"交付包缺少已验收文件「{filename}」，请恢复文件再导出")
                files.append({
                    "filename": filename, "task": task_key, "version": version, "status": status,
                    "author": author, "path": entry if available else None,
                    "external_uri": row.get("external_uri"),
                })

            task_keys = {task["id"]: task["manifest_key"] for task in tasks}
            for row in approved:
                add_file(row, "已验收成果", "approved", task_keys.get(row["task_id"]),
                         row["version"], row.get("origin_member_name") or row["submitted_by_name"], True)
                if row["artifact_id"]:
                    archived_artifacts.add(row["artifact_id"])
            for task in tasks:
                artifact = self.repo.latest_artifact(task["id"])
                if not artifact or artifact["id"] in archived_artifacts:
                    continue
                accepted = task["status"] == "accepted"
                add_file(artifact, "已验收成果" if accepted else "过程证据", task["status"],
                         task["manifest_key"], artifact["version"],
                         members.get(artifact["member_id"], {}).get("name"), accepted)
            archive.writestr("文件清单.json", json.dumps(files, ensure_ascii=False, indent=2))
            archive.writestr("README.txt", "已验收成果包含正式入库的文件和已验收任务的作品。\n"
                             "过程证据保留其余任务的最近提交。文件清单记录文件位置、任务、版本及状态。\n")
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
                "1. 任务默认由组长验收。开启自动放行的任务需逐项满足验收条件。",
                "2. 审读以当前文件版本、验收项和原文引述为依据。",
                "   交接记录另行反映下游对共享样例的实际读取结果。",
                "3. 人员调整必须经过成员确认，系统不会自动替换负责人。",
            ]
        )
        return "\n".join(lines) + "\n"
