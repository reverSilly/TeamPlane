from __future__ import annotations

from typing import Any

from app.agents.llm import LLMClient
from app.agents.policy import (
    ALLOWED_AUDIENCES,
    ALLOWED_CHANNELS,
    assert_safe_message,
    disclosure_for_member,
)
from app.agents.prompts import INTERVENTION_SYSTEM
from app.models import RiskLevel
from app.repository import Repository


class InterventionAgent:
    """Turn risks into the smallest useful, non-shaming next step."""

    def __init__(self, repository: Repository, llm: LLMClient):
        self.repo = repository
        self.llm = llm

    def run(self, project_id: str) -> list[dict[str, Any]]:
        project = self.repo.require_project(project_id)
        tasks = {task["id"]: task for task in self.repo.list_tasks(project_id)}
        members = {member["id"]: member for member in self.repo.list_members(project_id)}
        created: list[dict[str, Any]] = []
        priority = {"critical": 0, "high": 1, "watch": 2, "info": 3}
        all_risks = {risk["id"]: risk for risk in self.repo.list_risks(project_id)}
        notified_tasks = {
            all_risks[item["risk_id"]]["task_id"]
            for item in self.repo.list_interventions(project_id)
            if item["audience"] == "member"
            and item["risk_id"] in all_risks
            and all_risks[item["risk_id"]]["task_id"]
        }
        risks = sorted(
            self.repo.list_risks(project_id, status="open"),
            key=lambda item: (priority.get(item["level"], 9), item["created_at"]),
        )

        for risk in risks:
            if risk["level"] not in {
                RiskLevel.WATCH.value,
                RiskLevel.HIGH.value,
                RiskLevel.CRITICAL.value,
            }:
                continue
            task = tasks.get(risk["task_id"]) if risk["task_id"] else None
            owner = members.get(task["owner_id"]) if task and task.get("owner_id") else None
            history = self.repo.list_interventions(project_id, risk_id=risk["id"])
            has_member_note = any(item["audience"] == "member" for item in history)
            has_leader_note = any(item["audience"] == "leader" for item in history)

            if owner and not has_member_note and task["id"] not in notified_tasks:
                message = self._member_message(project, task, risk, owner)
                message = self._polish(message, audience="member")
                created.append(
                    self._record(
                        project_id=project_id,
                        risk=risk,
                        member_id=owner["id"],
                        audience="member",
                        channel="private",
                        ladder_step=1,
                        message=message,
                        disclosure=disclosure_for_member(
                            reason="成员需要知道下游依赖和最小下一步，但不公开比较。",
                            shared_fields=["task", "checkpoint", "dependency_impact"],
                        ),
                    )
                )
                notified_tasks.add(task["id"])

            needs_leader = self._leader_should_see(risk, tasks)
            if needs_leader and not has_leader_note:
                message = self._leader_message(project, task, risk, owner, history)
                message = self._polish(message, audience="leader")
                created.append(
                    self._record(
                        project_id=project_id,
                        risk=risk,
                        member_id=owner["id"] if owner else None,
                        audience="leader",
                        channel="leader_inbox",
                        ladder_step=3,
                        message=message,
                        disclosure={
                            "member_visible": True,
                            "shared_with_leader": [
                                "risk_fact",
                                "dependency_impact",
                                "support_already_offered",
                                "options",
                            ],
                            "private_content_shared": False,
                            "reason": "风险已影响关键路径或整体交付，需要 Leader 做范围/资源决策。",
                            "policy": "no public ranking; member sees this summary",
                        },
                    )
                )
        return created

    def _leader_should_see(self, risk: dict[str, Any], tasks: dict[str, dict[str, Any]]) -> bool:
        if risk["level"] == RiskLevel.CRITICAL.value:
            return True
        task = tasks.get(risk["task_id"]) if risk["task_id"] else None
        if not task:
            return False
        key = task.get("manifest_key")
        has_downstream = any(key in other.get("dependencies", []) for other in tasks.values())
        return bool(has_downstream and risk["level"] == RiskLevel.HIGH.value)

    def _record(
        self,
        *,
        project_id: str,
        risk: dict[str, Any],
        member_id: str | None,
        audience: str,
        channel: str,
        ladder_step: int,
        message: str,
        disclosure: dict[str, Any],
    ) -> dict[str, Any]:
        if audience not in ALLOWED_AUDIENCES or channel not in ALLOWED_CHANNELS:
            raise ValueError("communication policy violation: unsupported audience/channel")
        assert_safe_message(message)
        intervention = self.repo.add_intervention(
            project_id=project_id,
            risk_id=risk["id"],
            member_id=member_id,
            audience=audience,
            channel=channel,
            ladder_step=ladder_step,
            message=message,
            disclosure=disclosure,
        )
        self.repo.add_event(
            project_id=project_id,
            event_type="intervention.created",
            actor=f"agent:intervention/{audience}",
            payload={
                "intervention_id": intervention["id"],
                "risk_id": risk["id"],
                "ladder_step": ladder_step,
            },
        )
        return intervention

    def _member_message(
        self, project: dict[str, Any], task: dict[str, Any], risk: dict[str, Any], member
    ) -> str:
        next_step = self._next_step(risk["kind"])
        return (
            f"{member['name']}，我在检查「{task['title']}」时看到了一个需要确认的信号："
            f"{risk['summary']}\n\n"
            f"这不代表你没有投入。为了让你更容易推进，我可以先帮你{next_step}。"
            f"如果现在只有草稿、样例数据或半成品，也可以先放进任务工作区，"
            f"我会先做格式检查，不会直接当作最终成果。\n\n"
            f"你更希望在哪个时间点一起看一次？也可以直接告诉我目前卡在哪里。"
        )

    def _leader_message(
        self,
        project: dict[str, Any],
        task: dict[str, Any] | None,
        risk: dict[str, Any],
        owner,
        history: list[dict[str, Any]],
    ) -> str:
        title = task["title"] if task else "项目整体"
        owner_text = f"负责人：{owner['name']}。" if owner else ""
        offered = "已私信提供最小样例/格式检查帮助" if history else "本轮将先私信提供帮助"
        options = "；".join(option["label"] for option in risk.get("options", [])[:3])
        return (
            f"【风险摘要】{title}\n"
            f"事实：{risk['summary']}\n"
            f"{owner_text}影响：该任务位于当前交付路径上，若继续无有效产物，"
            f"下游集成或最终提交会被推迟。\n"
            f"已做：{offered}，未在群内公开点名，也未推断个人态度。\n"
            f"可选：{options}。\n"
            f"建议：先等待成员回应并提供一个最小检查点；若在下一个检查点仍无产物，"
            f"再批准拆分或范围调整。需要你决定是否现在启动备选方案。"
        )

    def _next_step(self, kind: str) -> str:
        mapping = {
            "no_evidence": "生成一个最小可交付模板，或把你现有的草稿整理成可检查的格式",
            "evidence_failed": "定位未通过的检查项，并给出一个最小修复示例",
            "upstream_block": "检查上游接口字段，并生成一份 Mock 数据让下游先并行",
            "overdue": "把剩余工作拆成今天能完成的最小一步",
            "blocked": "一起定位阻塞点，并给出两套可选解决路径",
            "workload": "重排优先级，先完成对下游最关键的 20%",
        }
        return mapping.get(kind, "把下一步缩小到一个可在今天验证的动作")

    def _polish(self, message: str, *, audience: str) -> str:
        """Optional model polish, constrained by the same hard policy."""

        if not self.llm.enabled:
            return message
        polished = self.llm.text(
            system=INTERVENTION_SYSTEM,
            user=(
                f"受众：{audience}。请在不改变事实、不增加承诺、不指责个人的前提下，"
                f"把下面的话压缩到 180 字以内，并保留一个具体下一步：\n\n{message}"
            ),
        )
        if not polished:
            return message
        try:
            assert_safe_message(polished)
        except ValueError:
            return message
        # Do not allow a model rewrite to silently drop the evidence caveat.
        if audience == "member" and "不代表" not in polished:
            return message
        return polished


def task_impact_summary(task: dict[str, Any], tasks: list[dict[str, Any]]) -> str:
    dependents = [
        item["title"] for item in tasks if task.get("manifest_key") in item.get("dependencies", [])
    ]
    if not dependents:
        return "暂无直接下游任务。"
    return f"直接影响：{'、'.join(dependents)}。"
