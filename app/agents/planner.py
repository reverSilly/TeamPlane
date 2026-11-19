from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.agents.llm import LLMClient
from app.agents.prompts import ASSIGNMENT_SYSTEM
from app.config import Settings
from app.models import ProjectStatus, TaskStatus
from app.phases import current_phase
from app.repository import Repository
from app.utils import iso


class AssignmentPlanner:
    """Ask who should take what, and record the reasoning next to the answer.

    This used to be a weighted sum: 0.46 skills + 0.28 capacity + 0.14 preference
    + 0.12 balance. Those weights were invented, and they produced advice nobody
    could argue with — the number was the argument.

    Now the model reads the same facts a person would (what the task needs, who
    said they can spend how many hours, who has done what) and writes a reason.
    A reason can be disagreed with, which is the point. The planner still never
    assigns anything: it proposes, and the leader approves.
    """

    def __init__(self, repository: Repository, llm: LLMClient, settings: Settings):
        self.repo = repository
        self.llm = llm
        self.settings = settings

    def propose(self, project_id: str) -> list[dict[str, Any]]:
        project = self.repo.require_project(project_id)
        if not project.get("manifest"):
            raise ValueError("compile and approve a manifest before assigning tasks")

        tasks = self.repo.list_tasks(project_id)
        members = [
            member
            for member in self.repo.list_members(project_id)
            if member["role"] != "observer"
        ]
        if not members:
            raise ValueError("add at least one member before assigning tasks")

        proposals = self._ask(project, tasks, members) or self._by_skill(tasks, members)

        by_key = {task["manifest_key"]: task for task in tasks}
        for proposal in proposals:
            task = by_key.get(proposal["task_key"])
            if not task:
                continue
            self.repo.update_task(
                task["id"],
                proposed_owner_id=proposal["member_id"],
                status=TaskStatus.PROPOSED.value,
            )
            proposal["task_id"] = task["id"]

        self.repo.update_project(project_id, assignment_approved_at=None)
        self.repo.add_event(
            project_id=project_id,
            event_type="assignment.proposed",
            actor="agent:assignment-planner",
            payload={
                "assignments": [
                    {key: value for key, value in item.items() if key != "task_id"}
                    for item in proposals
                ],
                "method": "model" if self.llm.enabled and proposals else "fallback",
            },
        )
        return proposals

    # ------------------------------------------------------------------- model
    def _ask(
        self, project: dict[str, Any], tasks: list[dict[str, Any]], members: list[dict[str, Any]]
    ) -> list[dict[str, Any]] | None:
        if not self.llm.enabled:
            return None

        phase = current_phase(self.settings)
        task_lines = [
            f"- {task['manifest_key']}｜{task['title']}｜预估 {task['estimated_hours']} 小时"
            f"｜需要 {'、'.join(task.get('required_skills', [])) or '未声明技能'}"
            f"｜依赖 {'、'.join(task.get('dependencies', [])) or '无'}"
            for task in tasks
        ]
        member_lines = [
            f"- {member['name']}｜每周可投入 {member['available_hours']} 小时"
            f"｜忙碌时段 {'、'.join(member.get('busy_windows', [])) or '未填'}"
            f"｜自述技能 {'、'.join(member.get('skills', [])) or '未填'}"
            f"｜偏好 {'、'.join(member.get('preferences', [])) or '未填'}"
            f"｜已有作品 {'、'.join(member.get('evidence_links', [])) or '未提供'}"
            for member in members
        ]

        payload = self.llm.json(
            system=f"{ASSIGNMENT_SYSTEM}\n\n{phase.briefing()}",
            user=(
                f"## 任务\n" + "\n".join(task_lines) + "\n\n"
                f"## 成员\n" + "\n".join(member_lines) + "\n\n"
                "给每个任务指定一个人。判断时考虑：技能与已有作品是否够用、这段时间及忙碌时段是否腾得出、"
                "谁做能少一次交接、有没有人明显被压太多。"
                "如果某个任务谁都不太合适，直接说明，并把最愿意试的人排在前面。"
                "每个人都要有一条 reason，写清你依据的是上文哪一条事实。"
            ),
            schema_hint={
                "assignments": [
                    {
                        "task_key": "string，照抄任务编号",
                        "member_name": "string，照抄成员姓名",
                        "reason": "string，为什么是他，引用上文事实",
                        "uncertainty": "string，这个安排哪里可能不准",
                        "alternative": "string，备选成员姓名或空字符串",
                    }
                ]
            },
        )
        if not payload:
            return None

        by_name = {member["name"]: member for member in members}
        proposals: list[dict[str, Any]] = []
        used: set[str] = set()
        for item in payload.get("assignments") or []:
            if not isinstance(item, dict):
                continue
            key = str(item.get("task_key", "")).strip()
            member = by_name.get(str(item.get("member_name", "")).strip())
            if not key or not member or key in used:
                continue
            used.add(key)
            proposals.append(
                {
                    "task_key": key,
                    "task_title": next(
                        (task["title"] for task in tasks if task["manifest_key"] == key), key
                    ),
                    "member_id": member["id"],
                    "member_name": member["name"],
                    "reason": str(item.get("reason", ""))[:400],
                    "uncertainty": str(item.get("uncertainty", ""))[:300],
                    "alternative": (
                        {"member_name": str(item.get("alternative"))}
                        if item.get("alternative")
                        else None
                    ),
                    "method": "model",
                }
            )
        return proposals or None

    # ---------------------------------------------------------------- fallback
    def _by_skill(
        self, tasks: list[dict[str, Any]], members: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """No model: match skill words and spread the load, and say so plainly."""
        load: dict[str, float] = defaultdict(float)
        ordered = sorted(tasks, key=lambda task: (len(task["dependencies"]), -task["estimated_hours"]))
        proposals: list[dict[str, Any]] = []

        for task in ordered:
            required = {skill.lower() for skill in task.get("required_skills", [])}

            def rank(member: dict[str, Any]) -> tuple[int, float]:
                skills = {skill.lower() for skill in member.get("skills", [])}
                matched = len(required & skills) if required else 0
                room = member["available_hours"] - load[member["id"]]
                return (-matched, -room)

            candidates = sorted(members, key=rank)
            winner = candidates[0]
            load[winner["id"]] += task["estimated_hours"]
            proposals.append(
                {
                    "task_key": task["manifest_key"],
                    "task_title": task["title"],
                    "member_id": winner["id"],
                    "member_name": winner["name"],
                    "reason": (
                        "未配置模型，按自述技能的字面重合度和剩余可投入时间排序；"
                        f"当前可投入约 {winner['available_hours'] - load[winner['id']] + task['estimated_hours']:.1f} 小时。"
                    ),
                    "uncertainty": "字面匹配看不出真实熟练度，建议本人确认一次。",
                    "alternative": (
                        {"member_name": candidates[1]["name"]} if len(candidates) > 1 else None
                    ),
                    "method": "fallback",
                }
            )
        return proposals

    # ----------------------------------------------------------------- approve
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
