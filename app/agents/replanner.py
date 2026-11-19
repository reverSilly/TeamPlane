from __future__ import annotations

from typing import Any

from app.agents.llm import LLMClient
from app.agents.prompts import REPLAN_SYSTEM
from app.config import Settings
from app.models import RiskLevel
from app.phases import current_phase
from app.repository import Repository

ACTIONS = {
    "reduce_scope",
    "split_task",
    "offer_reassignment",
    "add_support",
    "renegotiate_checkpoint",
    "do_nothing_yet",
}


class Replanner:
    """Propose explicit, reversible moves via LLM. No rule-based fallbacks."""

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
            changes = self._changes(project_id, risk, task)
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
                    "method": "model",
                },
            )
            created.append(proposal)
        return created

    def _changes(
        self, project_id: str, risk: dict[str, Any], task: dict[str, Any] | None
    ) -> list[dict[str, Any]]:
        if self.llm.enabled:
            asked = self._ask(project_id, risk, task)
            if asked:
                return asked
        return []

    def _ask(
        self, project_id: str, risk: dict[str, Any], task: dict[str, Any] | None
    ) -> list[dict[str, Any]]:
        members = self.repo.list_members(project_id)
        member_lines = [
            f"- {member['name']}｜每周可投入 {member['available_hours']} 小时"
            for member in members
            if member["role"] != "observer"
        ]
        phase = current_phase(self.settings)

        payload = self.llm.json(
            system=f"{REPLAN_SYSTEM}\n\n{phase.briefing()}",
            user=(
                f"## 风险\n{risk['summary']}\n"
                f"## 涉及任务\n{task['title'] if task else '项目整体'}\n"
                f"（状态 {task['status'] if task else '—'}，预估 {task['estimated_hours'] if task else 0} 小时）\n"
                f"## 成员\n" + "\n".join(member_lines) + "\n\n"
                "提出 1 到 3 个可逆的动作。按代价从小到大排列："
                "先试不改人、不改截止的做法，再考虑拆任务或调范围。"
                "如果现在最好的做法是等一等，就只给 do_nothing_yet 并说明为什么。"
            ),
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

        by_name = {member["name"]: member for member in members}
        changes = []
        for item in payload.get("changes") or []:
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
                system=f"{REPLAN_SYSTEM}\n\n{current_phase(self.settings).briefing()}",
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
                        ),
                        disclosure={
                            "member_visible": True,
                            "shared_with_leader": ["replan_decision", "support_scope"],
                            "private_content_shared": False,
                            "reason": "执行 Leader 已批准的辅助方案。",
                        },
                    )
        return proposal
