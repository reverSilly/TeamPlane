from __future__ import annotations

from typing import Any

from app.models import RiskLevel
from app.repository import Repository


class Replanner:
    """Create explicit, reversible proposals. Never silently reassign people."""

    def __init__(self, repository: Repository):
        self.repo = repository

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
            summary = (
                f"针对「{task['title'] if task else '项目整体'}」的风险，"
                "建议缩小本轮范围或重排部分工作；任何人员调整都需征得成员同意。"
            )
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
                payload={"replan_id": proposal["id"], "risk_id": risk["id"]},
            )
            created.append(proposal)
        return created

    def _changes(
        self, project_id: str, risk: dict[str, Any], task: dict[str, Any] | None
    ) -> list[dict[str, Any]]:
        if not task:
            return []
        if risk["kind"] in {"no_evidence", "overdue", "workload"}:
            target = self._lowest_load_member(project_id, exclude=task.get("owner_id"))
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
                        f"若负责人同意，可把辅助工作转给 {target['name']}；"
                        "必须先由双方确认范围。"
                        if target
                        else "当前没有适合接手的成员，优先缩小范围。"
                    ),
                    "target_member_id": target["id"] if target else None,
                },
            ]
        if risk["kind"] in {"evidence_failed", "upstream_block", "blocked"}:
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
        return []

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
                load[task["owner_id"]] = load.get(task["owner_id"], 0.0) + task[
                    "estimated_hours"
                ]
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
