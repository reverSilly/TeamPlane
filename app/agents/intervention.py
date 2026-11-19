from __future__ import annotations

from typing import Any

from app.agents.llm import LLMClient
from app.agents.policy import (
    ALLOWED_AUDIENCES,
    ALLOWED_CHANNELS,
    assert_no_person_judgement,
    assert_safe_message,
    disclosure_for_member,
)
from app.agents.prompts import ESCALATION_SYSTEM, INTERVENTION_SYSTEM
from app.config import Settings
from app.models import RiskLevel
from app.phases import current_phase
from app.repository import Repository


class InterventionAgent:
    """Turn a risk into the smallest useful, non-shaming next step.

    Two things here stay fixed on purpose, and neither is a judgement:

    * a member hears about a problem before their leader does (``private first``);
    * nobody gets publicly ranked or named in a group channel.

    Those are ethical constraints, not optimisations. Everything else — whether
    to bother the leader at all, what to actually say, which kind of help to
    offer — is written by the model, because it depends on the person and the
    week in a way no template can capture.
    """

    def __init__(self, repository: Repository, llm: LLMClient, settings: Settings):
        self.repo = repository
        self.llm = llm
        self.settings = settings

    def run(self, project_id: str) -> list[dict[str, Any]]:
        project = self.repo.require_project(project_id)
        tasks = {task["id"]: task for task in self.repo.list_tasks(project_id)}
        members = {member["id"]: member for member in self.repo.list_members(project_id)}
        created: list[dict[str, Any]] = []
        priority = {"critical": 0, "high": 1, "watch": 2, "info": 3}
        all_risks = {risk["id"]: risk for risk in self.repo.list_risks(project_id)}
        # Deduplicate member interventions by (task_id, risk_kind) rather than
        # locking out the entire task forever if a new kind of risk appears later.
        notified_pairs = {
            (
                all_risks[item["risk_id"]]["task_id"],
                all_risks[item["risk_id"]]["kind"],
            )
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
            pair = (task["id"], risk["kind"]) if task else None

            if owner and not has_member_note and pair not in notified_pairs:
                message = self._compose(
                    project=project,
                    task=task,
                    risk=risk,
                    member=owner,
                    audience="member",
                    history=history,
                )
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
                if pair:
                    notified_pairs.add(pair)

            if has_leader_note:
                continue
            escalate, reason = self._escalation(project, risk, task, owner, history)
            if not escalate:
                continue
            message = self._compose(
                project=project,
                task=task,
                risk=risk,
                member=owner,
                audience="leader",
                history=history,
                reason=reason,
            )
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
                        "reason": reason,
                        "policy": "no public ranking; member sees this summary",
                    },
                )
            )
        return created

    # --------------------------------------------------------------- deciding
    def _escalation(
        self,
        project: dict[str, Any],
        risk: dict[str, Any],
        task: dict[str, Any] | None,
        owner: dict[str, Any] | None,
        history: list[dict[str, Any]],
    ) -> tuple[bool, str]:
        """Ask the model for factual downstream/irreversible impact; code gates escalation."""
        if not self.llm.enabled:
            # No model: only the loudest signal goes up. Silence is the safer error.
            return risk["level"] == RiskLevel.CRITICAL.value, "未配置模型，只升级 critical"

        phase = current_phase(self.settings)
        payload = self.llm.json(
            system=ESCALATION_SYSTEM,
            user=(
                f"{phase.briefing()}\n\n"
                f"## 这件事\n"
                f"任务：{task['title'] if task else '项目整体'}\n"
                f"负责人：{owner['name'] if owner else '未分配'}\n"
                f"风险等级（初步）：{risk['level']}\n"
                f"情况：{risk['summary']}\n"
                f"可选动作：{', '.join(item['id'] for item in risk.get('options', []))}\n"
                f"已经私下联系过成员：{'是' if history else '否'}\n"
            ),
            schema_hint={
                "affects_downstream": "true|false，是否影响下游或存在不可逆风险",
                "escalate": "true|false",
                "reason": "string，60 字以内",
            },
        )
        if not payload or ("escalate" not in payload and "affects_downstream" not in payload):
            return risk["level"] == RiskLevel.CRITICAL.value, "模型未返回判断，按最保守规则处理"
        should_escalate = bool(
            payload.get("affects_downstream", payload.get("escalate"))
        )
        return should_escalate, str(payload.get("reason", ""))[:200]

    # -------------------------------------------------------------- composing
    def _compose(
        self,
        *,
        project: dict[str, Any],
        task: dict[str, Any] | None,
        risk: dict[str, Any],
        member: dict[str, Any] | None,
        audience: str,
        history: list[dict[str, Any]],
        reason: str = "",
    ) -> str:
        if self.llm.enabled:
            message = self._write(project, task, risk, member, audience, history, reason)
            if message:
                try:
                    assert_safe_message(message)
                    return message
                except ValueError:
                    pass
        return self._fallback(task, risk, member, audience, history)

    def _write(
        self,
        project: dict[str, Any],
        task: dict[str, Any] | None,
        risk: dict[str, Any],
        member: dict[str, Any] | None,
        audience: str,
        history: list[dict[str, Any]],
        reason: str,
    ) -> str | None:
        phase = current_phase(self.settings)
        evidence = self.repo.latest_evidence(task["id"]) if task else None
        report = (evidence or {}).get("report", "")

        if audience == "member":
            instruction = (
                f"给 {member['name'] if member else '这位成员'} 写一段话，不要写成通知。\n"
                f"开头先说你能帮他做什么，不要提“系统检测到”。\n"
                f"如果他其实已经在推进，这段话要让他觉得被理解而不是被怀疑。\n"
                f"必须保留一句意思为“这不代表你没有投入”的话。\n"
                f"结尾提一个很小的、具体的时间点或动作，让他容易答应。\n"
                f"180 字以内，只用中文。"
            )
        else:
            instruction = (
                "给 Leader 写一段风险摘要，他要在 30 秒内决定要不要动计划。\n"
                "结构：事实 → 影响 → 已经做了什么 → 可选项 → 你建议的下一步。\n"
                "不要评价成员，不要写“某某不靠谱”或“投入不足”。\n"
                "如果他其实不需要现在决定，就直说“可以先观察”。\n"
                f"升级理由：{reason or '（未提供）'}\n"
                "200 字以内，只用中文。"
            )

        return self.llm.text(
            system=f"{INTERVENTION_SYSTEM}\n\n{phase.briefing()}",
            user=(
                f"## 上下文\n"
                f"任务：{task['title'] if task else '项目整体'}\n"
                f"任务状态：{task['status'] if task else '—'}\n"
                f"风险：{risk['summary']}\n"
                f"审读意见：{report[:1200] or '（还没有审读意见）'}\n"
                f"可选动作：{', '.join(item['label'] for item in risk.get('options', []))}\n"
                f"已经联系过：{'是' if history else '否'}\n\n"
                f"## 你要写的\n{instruction}"
            ),
        )

    # --------------------------------------------------------------- fallback
    def _fallback(
        self,
        task: dict[str, Any] | None,
        risk: dict[str, Any],
        member: dict[str, Any] | None,
        audience: str,
        history: list[dict[str, Any]],
    ) -> str:
        """Used only when no model is configured. Plain, honest, no diagnosis."""
        options = "；".join(option["label"] for option in risk.get("options", [])[:3])
        if audience == "member":
            return (
                f"{member['name'] if member else '你好'}，「{task['title'] if task else '这个任务'}」"
                f"这边有一个信号想跟你确认一下：{risk['summary']}\n\n"
                "这不代表你没有投入。如果你现在只有草稿、样例或半成品，也可以先放进来，"
                "我先帮你看看格式和缺什么，不会当成最终成果。\n\n"
                f"我能先做的是：{options}。你希望什么时候一起看一次？"
            )
        return (
            f"【风险摘要】{task['title'] if task else '项目整体'}\n"
            f"事实：{risk['summary']}\n"
            f"已做：{'此前已私下联系成员' if history else '准备先私下联系成员'}，"
            "未在群内点名，未推断个人态度。\n"
            f"可选：{options}。\n"
            "建议：先等成员回应并约一个最小检查点；需要你决定的是要不要现在启动备选方案。"
        )

    # ---------------------------------------------------------------- writing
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
        assert_no_person_judgement(message)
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


def task_impact_summary(task: dict[str, Any], tasks: list[dict[str, Any]]) -> str:
    dependents = [
        item["title"] for item in tasks if task.get("manifest_key") in item.get("dependencies", [])
    ]
    if not dependents:
        return "暂无直接下游任务。"
    return f"直接影响：{'、'.join(dependents)}。"
