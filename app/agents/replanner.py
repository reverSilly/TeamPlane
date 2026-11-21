from __future__ import annotations

from typing import Any

from app.agents.llm import LLMClient
from app.agents.outputs import ReplanProposal
from app.agents.registry import get_agent
from app.config import Settings
from app.models import RiskLevel
from app.phases import current_phase
from app.repository import Repository
from app.services.agent_tools import build_read_tools

# Fixed vocabulary, not fixed policy: the UI and the decision handler need to
# know what kind of move a proposal is making. What the move *is* comes from the
# model.
ACTIONS = {
    "reduce_scope",
    "split_task",
    "offer_reassignment",
    "add_support",
    "renegotiate_checkpoint",
    "do_nothing_yet",
}


class Replanner:
    """Propose explicit, reversible moves. Never silently reassign people."""

    def __init__(self, repository: Repository, llm: LLMClient, settings: Settings):
        self.repo = repository
        self.llm = llm
        self.settings = settings

    def propose(self, project_id: str) -> list[dict[str, Any]]:
        created = []
        for risk in self.repo.list_risks(project_id, status="open"):
            if risk["level"] not in {RiskLevel.HIGH.value, RiskLevel.CRITICAL.value}:
                continue
            if self.repo.replan_for_risk(risk["id"]):
                continue
            task = self.repo.require_task(risk["task_id"]) if risk["task_id"] else None
            changes, method = self._changes(project_id, risk, task)
            if not changes:
                continue
            summary = self._summary(project_id, risk, task, changes)
            proposal = self.repo.add_replan(
                project_id=project_id,
                risk_id=risk["id"],
                summary=summary,
                changes=changes,
            )
            self.repo.add_event(
                project_id=project_id,
                event_type="replan.proposed",
                actor="agent:replanner",
                payload={
                    "replan_id": proposal["id"],
                    "risk_id": risk["id"],
                    "method": method,
                },
            )
            created.append(proposal)
        return created

    # ------------------------------------------------------------------- model
    def _changes(
        self, project_id: str, risk: dict[str, Any], task: dict[str, Any] | None
    ) -> tuple[list[dict[str, Any]], str]:
        """Return (changes, method). Empty changes means "use the fallback"."""
        if self.llm.enabled:
            asked = self._ask(project_id, risk, task)
            if asked:
                return asked, "model"
        return self._fallback(project_id, risk, task), "fallback"

    def _ask(
        self, project_id: str, risk: dict[str, Any], task: dict[str, Any] | None
    ) -> list[dict[str, Any]]:
        members = self.repo.list_members(project_id)
        member_lines = [
            f"- {member['name']}｜每周可投入 {member['available_hours']} 小时"
            for member in members
            if member["role"] != "observer"
        ]
        phase = current_phase(self.settings, self.repo.require_project(project_id))

        owner = ""
        if task:
            holder = self.repo.get_member(task["owner_id"]) if task.get("owner_id") else None
            owner = holder["name"] if holder else "未分配"
        ask = (
            f"## 风险\n{risk['summary']}\n"
            f"## 涉及任务\n{task['title'] if task else '项目整体'}\n"
            f"（状态 {task['status'] if task else '—'}，"
            f"负责人 {owner or '—'}，"
            f"截止 {task['due_at'] if task else '—'}，"
            f"预估 {task['estimated_hours'] if task else 0} 小时）\n"
            f"## 成员\n" + "\n".join(member_lines) + "\n\n"
            "提出 1 到 3 个可逆的动作。按代价从小到大排列："
            "先试不改人、不改截止的做法，再考虑拆任务或调范围。"
            "如果现在最好的做法是等一等，就只给 do_nothing_yet 并说明为什么。"
        )
        system = f"{get_agent('replan').system}\n\n{phase.briefing()}"
        if bool(getattr(self.llm, "supports_native_tools", False)):
            changes = self._ask_with_tools(project_id, system, ask, task, members)
            if changes:
                return changes
        payload = self.llm.json(
            system=system,
            user=ask,
            schema_hint={
                "changes": [
                    {
                        "action": " | ".join(sorted(ACTIONS)),
                        "detail": "string，具体做什么，一句话",
                        "target_member_name": "string 或空",
                    }
                ],
                "summary": "string，一句话说明这个提议的取舍",
            },
        )
        if not payload:
            return []
        items = payload.get("changes")
        return self._normalise(items if isinstance(items, list) else [], task, members)

    def _ask_with_tools(
        self,
        project_id: str,
        system: str,
        ask: str,
        task: dict[str, Any] | None,
        members: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """The model may read the neighbouring tasks before proposing a move."""
        spec = get_agent("replan")
        tools = build_read_tools(self.repo, project=project_id)
        try:
            run = self.llm.run_agent(
                system=system,
                user=ask,
                output_type=ReplanProposal,
                tools=tools,
                temperature=spec.temperature,
                request_limit=spec.request_limit,
            )
        except Exception:
            return []
        output = getattr(run, "output", None)
        if not isinstance(output, ReplanProposal):
            return []
        return self._normalise(output.changes, task, members)

    @staticmethod
    def _normalise(
        items: list[Any], task: dict[str, Any] | None, members: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        by_name = {member["name"]: member for member in members}
        changes = []
        for item in items:
            if hasattr(item, "model_dump"):
                item = item.model_dump()
            if not isinstance(item, dict):
                continue
            action = str(item.get("action", "")).strip()
            if action not in ACTIONS or not item.get("detail"):
                continue
            target = by_name.get(str(item.get("target_member_name") or "").strip())
            changes.append(
                {
                    "action": action,
                    "task_id": task["id"] if task else None,
                    "detail": str(item["detail"])[:300],
                    "target_member_id": target["id"] if target else None,
                }
            )
        return changes

    def _summary(
        self,
        project_id: str,
        risk: dict[str, Any],
        task: dict[str, Any] | None,
        changes: list[dict[str, Any]],
    ) -> str:
        if self.llm.enabled:
            written = self.llm.text(
                system=f"{get_agent('replan').system}\n\n{current_phase(self.settings, self.repo.require_project(project_id)).briefing()}",
                user=(
                    f"针对这个风险：{risk['summary']}\n"
                    f"涉及任务：{task['title'] if task else '项目整体'}\n"
                    f"拟采取：{'; '.join(change['detail'] for change in changes)}\n\n"
                    "用一句话说明这个提议的取舍（改了什么、放弃了什么），不超过 80 字。"
                    "任何涉及人员的调整都要写成“需本人确认”。"
                ),
            )
            if written:
                return written[:300]
        return (
            f"针对「{task['title'] if task else '项目整体'}」的风险，"
            "建议先缩小本轮范围或重排部分工作；任何人员调整都需征得成员同意。"
        )

    # ---------------------------------------------------------------- fallback
    def _fallback(
        self, project_id: str, risk: dict[str, Any], task: dict[str, Any] | None
    ) -> list[dict[str, Any]]:
        if not task:
            return []
        target = self._lowest_load_member(project_id, exclude=task.get("owner_id"))

        if risk["kind"] == "contract_mismatch":
            return [{"action": "add_support", "task_id": task["id"],
                     "target_member_id": task.get("owner_id"),
                     "detail": "负责人核对字段和单位，提交修订样例并勾选共享。接收人用本版样例读取并回填验证结果。"}]
        if risk["kind"] in {"no_evidence", "overdue", "workload", "scope_drift"}:
            return [
                {
                    "action": "reduce_scope",
                    "task_id": task["id"],
                    "detail": "保留验收所必需的核心路径，把辅助图表/扩展功能移出本轮交付。",
                    "target_member_id": None,
                },
                {
                    "action": "split_task",
                    "task_id": task["id"],
                    "detail": "拆出一个 2 小时内可完成的样例/骨架工作包，便于先建立接口与证据。",
                    "target_member_id": None,
                },
                {
                    "action": "offer_reassignment",
                    "task_id": task["id"],
                    "detail": (
                        f"若负责人同意，可把辅助工作转给 {target['name']}；必须先由双方确认范围。"
                        if target
                        else "当前没有适合接手的成员，优先缩小范围。"
                    ),
                    "target_member_id": target["id"] if target else None,
                },
            ]
        return [
            {
                "action": "add_support",
                "task_id": task["id"],
                "detail": "由 Agent 先提供最小修复示例或 Mock 数据，保留原负责人继续推进。",
                "target_member_id": task.get("owner_id"),
            },
            {
                "action": "renegotiate_checkpoint",
                "task_id": task["id"],
                "detail": "把下一次检查点改为一个可验证的小交付，而不是笼统的完成比例。",
                "target_member_id": task.get("owner_id"),
            },
        ]

    def _lowest_load_member(self, project_id: str, exclude: str | None) -> dict[str, Any] | None:
        members = [
            member
            for member in self.repo.list_members(project_id)
            if member["role"] != "observer" and member["id"] != exclude
        ]
        if not members:
            return None
        load: dict[str, float] = {}
        for task in self.repo.list_tasks(project_id):
            if task.get("owner_id"):
                load[task["owner_id"]] = load.get(task["owner_id"], 0.0) + task["estimated_hours"]
        return min(members, key=lambda member: load.get(member["id"], 0.0))

    def decide(self, project_id: str, proposal_id: str, accepted: bool) -> dict[str, Any]:
        proposal = self.repo.require_replan(proposal_id)
        if proposal["project_id"] != project_id:
            raise ValueError("proposal does not belong to this project")
        proposal = self.repo.decide_replan(proposal_id, accepted)
        self.repo.add_event(
            project_id=project_id,
            event_type="replan.decided",
            actor="human:leader",
            payload={"replan_id": proposal_id, "status": proposal["status"]},
        )
        if accepted:
            self.repo.update_risk(proposal["risk_id"], status="deferred")
            for change in proposal["changes"]:
                if change["action"] == "add_support" and change.get("target_member_id"):
                    member = self.repo.require_member(change["target_member_id"])
                    task = self.repo.require_task(change["task_id"])
                    self.repo.add_intervention(
                        project_id=project_id,
                        risk_id=proposal["risk_id"],
                        member_id=member["id"],
                        audience="member",
                        channel="private",
                        ladder_step=1,
                        message=(
                            f"{member['name']}，Leader 已同意先提供支持，"
                            f"而不是扩大「{task['title']}」的范围。"
                            "我可以先给你一份最小修复示例和 Mock 数据，"
                            "你确认后再决定是否采用。"
                        ),
                        disclosure={
                            "member_visible": True,
                            "shared_with_leader": ["replan_decision", "support_scope"],
                            "private_content_shared": False,
                            "reason": "执行 Leader 已批准的辅助方案。",
                        },
                    )
        return proposal