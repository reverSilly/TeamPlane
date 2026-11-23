from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.agents.llm import LLMClient
from app.agents.outputs import AssignmentProposal
from app.agents.registry import get_agent
from app.config import Settings
from app.models import ProjectStatus, TaskStatus
from app.phases import current_phase
from app.repository import Repository
from app.services.agent_tools import build_read_tools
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

        proposals, method = self._ask(project, tasks, members)
        if not proposals:
            proposals = self._by_skill(tasks, members)
            method = "fallback"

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
                "method": method,
            },
        )
        return proposals

    # ------------------------------------------------------------------- model
    def _ask(
        self, project: dict[str, Any], tasks: list[dict[str, Any]], members: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], str]:
        """Return (proposals, method). Empty proposals means "use the fallback"."""
        if not self.llm.enabled:
            return [], "fallback"

        phase = current_phase(self.settings, project)
        task_lines = [
            f"- {task['manifest_key']}｜{task['title']}｜预估 {task['estimated_hours']} 小时"
            f"｜需要 {'、'.join(task.get('required_skills', [])) or '未声明技能'}"
            f"｜依赖 {'、'.join(task.get('dependencies', [])) or '无'}"
            for task in tasks
        ]
        member_lines = [
            f"- {member['name']}｜每周可投入 {member['available_hours']} 小时"
            f"｜自述技能 {'、'.join(member.get('skills', [])) or '未填'}"
            f"｜偏好 {'、'.join(member.get('preferences', [])) or '未填'}"
            f"｜这段时间不方便 {'、'.join(member.get('busy_windows', [])) or '未填'}"
            for member in members
        ]

        ask = (
            f"## 任务\n" + "\n".join(task_lines) + "\n\n"
            f"## 成员\n" + "\n".join(member_lines) + "\n\n"
            "给每个任务指定一个人。判断时考虑：技能是否够用、这段时间是否腾得出"
            "（注意每个人声明的「这段时间不方便」，别把工时排在别人明确说忙的时段）、"
            "谁做能少一次交接、有没有人明显被压太多。"
            "如果某个任务谁都不太合适，直接说明，并把最愿意试的人排在前面。"
            "每个人都要有一条 reason，写清你依据的是上文哪一条事实。"
        )
        system = f"{get_agent('assignment').system}\n\n{phase.briefing()}"
        use_tools = bool(getattr(self.llm, "supports_native_tools", False))
        if use_tools:
            proposals = self._ask_with_tools(project, system, ask, tasks, members)
            if proposals:
                return proposals, "model"
        payload = self.llm.json(
            system=system,
            user=ask,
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
            return [], "fallback"

        items = payload.get("assignments")
        return self._normalise(items if isinstance(items, list) else [], tasks, members), "model"

    def _ask_with_tools(
        self,
        project: dict[str, Any],
        system: str,
        ask: str,
        tasks: list[dict[str, Any]],
        members: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """The model may look up members and tasks before it decides."""
        spec = get_agent("assignment")
        tools = build_read_tools(self.repo, project=project["id"])
        try:
            run = self.llm.run_agent(
                system=system,
                user=ask,
                output_type=AssignmentProposal,
                tools=tools,
                temperature=spec.temperature,
                request_limit=spec.request_limit,
            )
        except Exception:
            # Tool calling failing must not lose the whole proposal: fall through
            # to the prompted-JSON route, which is still a model answer.
            return []
        output = getattr(run, "output", None)
        if not isinstance(output, AssignmentProposal):
            return []
        return self._normalise(output.assignments, tasks, members)

    @staticmethod
    def _normalise(
        items: list[Any], tasks: list[dict[str, Any]], members: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        by_name = {member["name"]: member for member in members}
        proposals: list[dict[str, Any]] = []
        used: set[str] = set()
        for item in items:
            if hasattr(item, "model_dump"):
                item = item.model_dump()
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
        return proposals

    # ---------------------------------------------------------------- fallback
    def _by_skill(
        self, tasks: list[dict[str, Any]], members: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """No model: match skill words and spread the load, and say so plainly."""
        load: dict[str, float] = defaultdict(float)
        ordered = sorted(tasks, key=lambda task: (len(task["dependencies"]), -task["estimated_hours"]))
        proposals: list[dict[str, Any]] = []
        busy = {
            member["id"]: [str(item) for item in member.get("busy_windows", []) if str(item).strip()]
            for member in members
        }

        for task in ordered:
            required = {skill.lower() for skill in task.get("required_skills", [])}

            def rank(member: dict[str, Any]) -> tuple[int, float, int]:
                skills = {skill.lower() for skill in member.get("skills", [])}
                matched = len(required & skills) if required else 0
                room = member["available_hours"] - load[member["id"]]
                # 成员声明的「这段时间不方便」是自由文本，没有可靠的时段解析，
                # 所以不据此硬性排除，只把已声明有冲突的人排在后面，并在理由里说明。
                return (-matched, -room, len(busy.get(member["id"], [])))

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
                        "未配置模型，按自述技能的字面重合度、剩余可投入时间，"
                        "并把已声明时段冲突的人排在后面；"
                        f"当前可投入约 {winner['available_hours'] - load[winner['id']] + task['estimated_hours']:.1f} 小时"
                        + (
                            f"；本人声明的不方便时段：{'、'.join(busy[winner['id']])}。"
                            if busy.get(winner["id"])
                            else "。"
                        )
                    ),
                    "uncertainty": (
                        "字面匹配看不出真实熟练度，建议本人确认一次。"
                        + (
                            f"另需注意{'、'.join(busy[winner['id']])}的时段冲突。"
                            if busy.get(winner["id"])
                            else ""
                        )
                    ),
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
        missing = [task["title"] for task in tasks if not (task.get("proposed_owner_id") or task.get("owner_id"))]
        if missing:
            raise ValueError("请先为以下任务选择负责人：" + "、".join(missing))
        approved = []
        for task in tasks:
            task = self.repo.update_task(
                task["id"],
                owner_id=task.get("proposed_owner_id") or task["owner_id"],
                status=TaskStatus.ASSIGNED.value if task["status"] == TaskStatus.PROPOSED.value else task["status"],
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
