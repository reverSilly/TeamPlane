from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.models import ProjectStatus, TaskStatus
from app.repository import Repository
from app.utils import iso


class AssignmentPlanner:
    """Constraint-first task fit.

    This deliberately does not produce a global "person score". Scores exist
    only for a specific task and are always paired with reasons and uncertainty.
    """

    def __init__(self, repository: Repository):
        self.repo = repository

    def propose(self, project_id: str) -> list[dict[str, Any]]:
        project = self.repo.require_project(project_id)
        if not project.get("manifest"):
            raise ValueError("compile and approve a manifest before assigning tasks")
        tasks = self.repo.list_tasks(project_id)
        members = [member for member in self.repo.list_members(project_id) if member["role"] != "observer"]
        if not members:
            raise ValueError("add at least one member before assigning tasks")

        load: dict[str, float] = defaultdict(float)
        proposals: list[dict[str, Any]] = []
        # Assign higher-dependency tasks first so scarce skills are considered early.
        ordered = sorted(tasks, key=lambda task: (len(task["dependencies"]), -task["estimated_hours"]))
        for task in ordered:
            candidates = [self._score(task, member, load) for member in members]
            candidates.sort(key=lambda item: item["score"], reverse=True)
            winner = candidates[0]
            alternative = candidates[1] if len(candidates) > 1 else None
            load[winner["member_id"]] += task["estimated_hours"]
            self.repo.update_task(
                task["id"],
                proposed_owner_id=winner["member_id"],
                status=TaskStatus.PROPOSED.value,
            )
            proposals.append(
                {
                    "task_id": task["id"],
                    "task_title": task["title"],
                    "member_id": winner["member_id"],
                    "member_name": winner["member_name"],
                    "score": round(winner["score"], 3),
                    "reason": winner["reason"],
                    "uncertainty": winner["uncertainty"],
                    "alternative": alternative,
                }
            )

        self.repo.update_project(project_id, assignment_approved_at=None)
        self.repo.add_event(
            project_id=project_id,
            event_type="assignment.proposed",
            actor="agent:assignment-planner",
            payload={"assignments": proposals},
        )
        return proposals

    def _score(
        self, task: dict[str, Any], member: dict[str, Any], load: dict[str, float]
    ) -> dict[str, Any]:
        required = {skill.lower() for skill in task.get("required_skills", [])}
        skills = {skill.lower() for skill in member.get("skills", [])}
        matched = sorted(required & skills)
        missing = sorted(required - skills)
        skill_score = len(matched) / len(required) if required else 0.7

        available = max(member.get("available_hours", 0.0) - load[member["id"]], 0.0)
        capacity = min(available / max(task["estimated_hours"], 0.1), 1.0)

        preferences = " ".join(member.get("preferences", [])).lower()
        task_text = f"{task['title']} {task['description']}".lower()
        preference_hits = [
            preference
            for preference in member.get("preferences", [])
            if preference.lower() in task_text
        ]
        preference_score = 1.0 if preference_hits else 0.5
        if preferences and any(word in preferences for word in task_text.split()[:8]):
            preference_score = max(preference_score, 0.7)

        balance = 1.0 - min(load[member["id"]] / max(member.get("available_hours", 1.0), 0.1), 1.0)
        score = 0.46 * skill_score + 0.28 * capacity + 0.14 * preference_score + 0.12 * balance

        if missing and required:
            reason = (
                f"{member['name']} 具备 {', '.join(matched) or '部分相关经验'}，"
                f"但缺少 {', '.join(missing)}；当前可投入约 {available:.1f} 小时。"
            )
            uncertainty = f"缺少技能证据：{', '.join(missing)}"
        elif required:
            reason = (
                f"{member['name']} 的技能证据覆盖 {', '.join(matched)}，"
                f"当前可投入约 {available:.1f} 小时，任务预估 {task['estimated_hours']:.1f} 小时。"
            )
            uncertainty = "技能为自报或已有证据推断，仍需在首个里程碑验证。"
        else:
            reason = (
                f"该任务未声明硬性技能，{member['name']} 当前负载较低，"
                f"可投入约 {available:.1f} 小时。"
            )
            uncertainty = "任务要求较开放，建议在启动时补充验收边界。"

        return {
            "task_id": task["id"],
            "member_id": member["id"],
            "member_name": member["name"],
            "score": max(score, 0.0),
            "reason": reason,
            "uncertainty": uncertainty,
        }

    def approve(self, project_id: str) -> list[dict[str, Any]]:
        tasks = self.repo.list_tasks(project_id)
        missing = [task["title"] for task in tasks if not task.get("proposed_owner_id")]
        if missing:
            raise ValueError(f"tasks without proposed owner: {missing}")
        approved = []
        for task in tasks:
            task = self.repo.update_task(
                task["id"],
                owner_id=task["proposed_owner_id"],
                status=TaskStatus.ASSIGNED.value,
            )
            approved.append(
                {
                    "task_id": task["id"],
                    "task_title": task["title"],
                    "owner_id": task["owner_id"],
                }
            )
        self.repo.update_project(
            project_id,
            status=ProjectStatus.ACTIVE.value,
            assignment_approved_at=iso(),
        )
        self.repo.add_event(
            project_id=project_id,
            event_type="assignment.approved",
            actor="human:leader",
            payload={"assignments": approved},
        )
        return approved
