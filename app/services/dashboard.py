from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.config import Settings
from app.phases import current_phase
from app.repository import Repository


class DashboardService:
    def __init__(self, repository: Repository, settings: Settings | None = None):
        self.repo = repository
        self.settings = settings

    def phase(self) -> dict[str, Any] | None:
        if not self.settings:
            return None
        phase = current_phase(self.settings)
        return {
            "key": phase.key,
            "label": phase.label,
            "milestone": phase.milestone,
            "days_left": phase.days_left,
            "stance": phase.stance,
        }

    def leader(self, project_id: str) -> dict[str, Any]:
        project = self.repo.require_project(project_id)
        tasks = self.repo.list_tasks(project_id)
        members = self.repo.list_members(project_id)
        member_by_id = {member["id"]: member for member in members}
        workload: dict[str, float] = defaultdict(float)
        task_count: dict[str, int] = defaultdict(int)
        for task in tasks:
            if task.get("owner_id"):
                workload[task["owner_id"]] += task["estimated_hours"]
                task_count[task["owner_id"]] += 1

        risks = self.repo.list_risks(project_id, status="open")
        risk_by_task: dict[str, dict[str, Any]] = {}
        for risk in risks:
            if risk["task_id"]:
                current = risk_by_task.get(risk["task_id"])
                priority = {"critical": 4, "high": 3, "watch": 2, "info": 1}
                if not current or priority[risk["level"]] > priority[current["level"]]:
                    risk_by_task[risk["task_id"]] = risk

        task_cards = []
        for task in tasks:
            owner = member_by_id.get(task.get("owner_id"))
            proposed = member_by_id.get(task.get("proposed_owner_id"))
            task_cards.append(
                {
                    **task,
                    "owner_name": owner["name"] if owner else None,
                    "proposed_owner_name": proposed["name"] if proposed else None,
                    "latest_evidence": self.repo.latest_evidence(task["id"]),
                    "latest_artifact": self.repo.latest_artifact(task["id"]),
                    "top_risk": risk_by_task.get(task["id"]),
                }
            )

        member_cards = [
            {
                **member,
                "assigned_hours": round(workload[member["id"]], 1),
                "task_count": task_count[member["id"]],
            }
            for member in members
        ]
        replans = self.repo.list_replans(project_id)
        return {
            "project": project,
            "phase": self.phase(),
            "counts": self.repo.project_counts(project_id),
            "tasks": self._sort_tasks(task_cards),
            "members": member_cards,
            "risks": risks,
            "interventions": self.repo.list_interventions(project_id)[:20],
            "replans": replans,
            "pending_replans": sum(item["status"] == "proposed" for item in replans),
            "pending_dag_previews": self.repo.list_dag_previews(project_id, status="pending"),
            "manual_audit_queue": [
                item for item in task_cards
                if item.get("latest_evidence") and item["latest_evidence"].get("state") == "manual_review_required"
            ],
            "events": self.repo.list_events(project_id, limit=30),
            "runs": self.repo.list_agent_runs(project_id)[:5],
            "display_contract": {
                "progress_model": "evidence states, not self-reported percentages",
                "no_work_inference": "missing evidence never means the member did no work",
            },
        }

    def member(self, project_id: str, member_id: str) -> dict[str, Any]:
        project = self.repo.require_project(project_id)
        member = self.repo.require_member(member_id)
        if member["project_id"] != project_id:
            raise PermissionError("member does not belong to this project")
        all_tasks = self.repo.list_tasks(project_id)
        members = {item["id"]: item for item in self.repo.list_members(project_id)}
        tasks = [task for task in all_tasks if task.get("owner_id") == member_id]
        task_ids = {task["id"] for task in tasks}
        by_key = {task["manifest_key"]: task for task in all_tasks}

        cards = []
        for task in tasks:
            upstream = []
            for key in task.get("dependencies", []):
                dependency = by_key.get(key)
                if not dependency:
                    continue
                artifact = self.repo.latest_artifact(dependency["id"])
                upstream.append(
                    {
                        "title": dependency["title"],
                        "status": dependency["status"],
                        "artifact": {
                            "filename": artifact["filename"],
                            "version": artifact["version"],
                        }
                        if artifact
                        else None,
                    }
                )
            cards.append(
                {
                    **task,
                    "latest_artifact": self.repo.latest_artifact(task["id"]),
                    "latest_evidence": self.repo.latest_evidence(task["id"]),
                    "upstream": upstream,
                }
            )

        project_tasks = [
            {
                "id": task["id"],
                "manifest_key": task["manifest_key"],
                "title": task["title"],
                "status": task["status"],
                "owner_id": task.get("owner_id"),
                "owner_name": members.get(task.get("owner_id") or "", {}).get("name"),
                "due_at": task.get("due_at"),
                "dependencies": task.get("dependencies", []),
                "latest_artifact": self.repo.latest_artifact(task["id"]),
                "latest_evidence": self.repo.latest_evidence(task["id"]),
            }
            for task in self._sort_tasks(all_tasks)
        ]

        interventions = [
            item
            for item in self.repo.list_interventions(project_id, member_id=member_id)
            if item.get("disclosure", {}).get("member_visible", True)
        ]
        events = [
            event
            for event in self.repo.list_events(project_id, limit=80)
            if event["payload"].get("task_id") in task_ids
            or event["payload"].get("member_id") == member_id
        ][:20]
        return {
            "project": {
                "id": project["id"],
                "title": project["title"],
                "course": project["course"],
                "deadline": project["deadline"],
                "status": project["status"],
                "brief": project["brief"],
            },
            "phase": self.phase(),
            "member": {
                "id": member["id"],
                "name": member["name"],
                "skills": member["skills"],
                "available_hours": member["available_hours"],
            },
            "tasks": cards,
            "project_tasks": project_tasks,
            "project_risks": self.repo.list_risks(project_id, status="open"),
            "interventions": interventions,
            "events": events,
            "transparency": {
                "leader_sees": [
                    "任务状态",
                    "产物审读结论",
                    "已影响依赖关系的风险摘要",
                    "系统已提供的支持",
                ],
                "leader_does_not_see": [
                    "与任务无关的私聊内容",
                    "基于在线时长或提交次数的个人排名",
                ],
            },
        }

    @staticmethod
    def _sort_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_key = {task["manifest_key"]: task for task in tasks}
        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()

        def visit(task: dict[str, Any]) -> None:
            if task["id"] in seen:
                return
            for dependency in task.get("dependencies", []):
                upstream = by_key.get(dependency)
                if upstream:
                    visit(upstream)
            seen.add(task["id"])
            ordered.append(task)

        for task in tasks:
            visit(task)
        return ordered


def task_index(tasks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {task["id"]: task for task in tasks}
