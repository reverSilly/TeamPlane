from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.config import Settings
from app.services.assistance import cases
from app.services.handoffs import Handoffs, targets, check_fields
from app.phases import current_phase
from app.repository import Repository


class DashboardService:
    def __init__(self, repository: Repository, settings: Settings | None = None):
        self.repo = repository
        self.settings = settings

    def phase(self, project) -> dict[str, Any] | None:
        if not self.settings:
            return None
        phase = current_phase(self.settings, project)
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

        with self.repo.database.connect() as conn:
            requests = cases(conn, project_id)
        task_cards = []
        for task in tasks:
            owner = member_by_id.get(task.get("owner_id"))
            proposed = member_by_id.get(task.get("proposed_owner_id"))
            task_cards.append(
                {
                    **task,
                    "assistance": requests.get(task["id"], []),
                    "owner_name": owner["name"] if owner else None,
                    "proposed_owner_name": proposed["name"] if proposed else None,
                    "latest_evidence": self.repo.latest_evidence(task["id"]),
                    "latest_artifact": self.repo.latest_artifact(task["id"]),
                    "submission": self.repo.latest_submission(task["id"]),
                    "top_risk": risk_by_task.get(task["id"]),
                    # Same Layer 2 fields the member view exposes, so both dashboards
                    # read the projection from one shape.
                    "upstream_hook": task.get("upstream_context") or [],
                    "projection_stale": bool(task.get("projection_stale")),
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
            "phase": self.phase(project),
            "handoffs": Handoffs(self.repo).entries(project, tasks),
            "counts": self.repo.project_counts(project_id),
            "tasks": self._sort_tasks(task_cards),
            "submissions": self.repo.pending_submissions(project_id),
            "members": member_cards,
            "risks": risks,
            "interventions": self.repo.list_interventions(project_id)[:20],
            "replans": replans,
            "pending_replans": sum(item["status"] == "proposed" for item in replans),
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
        tasks = [task for task in all_tasks if task.get("owner_id") == member_id]
        task_ids = {task["id"] for task in tasks}
        by_key = {task["manifest_key"]: task for task in all_tasks}

        with self.repo.database.connect() as conn:
            requests = cases(conn, project_id)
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
                    **{k:v for k,v in task.items() if k != "upstream_context"},
                    "assistance": requests.get(task["id"], []),
                    "latest_artifact": self.repo.latest_artifact(task["id"]),
                    "latest_evidence": self.repo.latest_evidence(task["id"]),
                    "upstream": upstream,
                    # The hook snapshot pushed down by Layer 2: "your upstream moved,
                    # here is what it looks like now" — the note is the why.
                    "upstream_hook": task.get("upstream_context") or [],
                    "projection_stale": bool(task.get("projection_stale")),
                    "can_share": bool(targets(project, task)),
                    "field_check": self._field_check(project, task),
                }
            )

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
        risks = self.repo.list_risks(project_id, status="open")
        titles = {task["id"]: task["title"] for task in all_tasks}
        reasons = [{"task": titles.get(r["task_id"], "项目整体"), "kind": r["kind"],
                    "summary": r["summary"] if r["task_id"] in task_ids else ""} for r in risks]
        return {
            "project": {
                "id": project["id"],
                "title": project["title"],
                "course": project["course"],
                "deadline": project["deadline"],
                "status": project["status"],
            },
            "phase": self.phase(project),
            "handoffs": [h for h in Handoffs(self.repo).entries(project, all_tasks)
                         if h["source_id"] in task_ids or h["target_id"] in task_ids],
            "risk_reasons": reasons,
            "member": {
                "id": member["id"],
                "name": member["name"],
                "skills": member["skills"],
                "available_hours": member["available_hours"],
            },
            "tasks": cards,
            "project_tasks": [{k: t[k] for k in ("manifest_key","title","status","dependencies")} for t in all_tasks],
            "interventions": interventions,
            "events": events,
            "transparency": {
                "leader_sees": [
                    "任务状态及你提交的协助请求与进展",
                    "提交的作品原件、产物审读报告及验收结论",
                    "已影响依赖关系的风险摘要",
                    "系统已提供的支持",
                ],
                "leader_does_not_see": [
                    "与任务无关的私聊内容",
                    "基于在线时长或提交次数的个人排名",
                    "由模型推断的态度或人格评价",
                ],
            },
        }

    def _field_check(self, project, task):
        artifact = self.repo.latest_artifact(task["id"])
        if artifact and artifact["filename"].lower().endswith(".json"):
            return check_fields(project, task, artifact)
        return ""

    @staticmethod
    def _sort_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Stable topological-ish display order for the DAG UI.
        by_key = {task["manifest_key"]: task for task in tasks}
        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()

        def visit(task: dict[str, Any]) -> None:
            if task["id"] in seen:
                return
            seen.add(task["id"])
            for dependency in task.get("dependencies", []):
                upstream = by_key.get(dependency)
                if upstream:
                    visit(upstream)
            ordered.append(task)

        for task in tasks:
            visit(task)
        return ordered


def task_index(tasks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {task["id"]: task for task in tasks}
