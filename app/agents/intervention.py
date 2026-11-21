from __future__ import annotations

from typing import Any

from app.agents.llm import LLMClient
from app.agents.outputs import EscalationDecision
from app.agents.policy import (
    ALLOWED_AUDIENCES,
    ALLOWED_CHANNELS,
    assert_safe_message,
    disclosure_for_member,
)
from app.agents.registry import get_agent
from app.config import Settings
from app.models import RiskLevel
from app.phases import current_phase
from app.repository import Repository
from app.services.agent_tools import build_read_tools
from app.services.channels import ChannelDispatcher, WebInboxChannel, WebhookChannel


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

    def __init__(
        self,
        repository: Repository,
        llm: LLMClient,
        settings: Settings,
        plugin_service: Any = None,
    ):
        self.repo = repository
        self.llm = llm
        self.settings = settings
        # v0.8.0: the webhook list stopped being a hard-coded setting. Whatever
        # channel plugins are enabled in the settings panel become dispatch
        # targets; the in-product inbox stays first because it cannot fail.
        channels: list[Any] = [WebInboxChannel()]
        plugin_channels = plugin_service.channels() if plugin_service is not None else []
        if plugin_channels:
            channels.extend(plugin_channels)
        elif settings.member_webhooks:
            channels.append(WebhookChannel(settings.member_webhooks))
        self.dispatcher = ChannelDispatcher(channels)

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
        # 组长升级按「风险等级」去重，而不是「同一个任务升级过一次就永久沉默」：
        # 同一等级的同一风险只打扰组长一次（保证重复运行的幂等），
        # 但风险升级（watch -> high -> critical）时必须再次提醒，否则组长会错过恶化。
        escalated_levels: dict[str, set[str]] = {}
        for item in self.repo.list_interventions(project_id):
            if item["audience"] != "leader":
                continue
            seen = all_risks.get(item["risk_id"])
            if seen and seen.get("task_id"):
                escalated_levels.setdefault(seen["task_id"], set()).add(seen["level"])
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
            # Dedupe is per (task, level): a member is told once about a task, and
            # the leader is told once per risk level so a worsening risk still
            # escalates while a stable one does not spam the inbox.
            has_member_note = any(item["audience"] == "member" for item in history)

            if owner and not has_member_note and task["id"] not in notified_tasks:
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
                notified_tasks.add(task["id"])

            if risk["level"] in escalated_levels.get(task["id"], set()):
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
        """Ask the model whether this is worth the leader's attention."""
        if not self.llm.enabled:
            # No model: only the loudest signal goes up. Silence is the safer error.
            return risk["level"] == RiskLevel.CRITICAL.value, "未配置模型，只升级 critical"

        phase = current_phase(self.settings, project)
        ask = (
            f"{phase.briefing()}\n\n"
            f"## 这件事\n"
            f"任务：{task['title'] if task else '项目整体'}\n"
            f"负责人：{owner['name'] if owner else '未分配'}\n"
            f"风险等级（初步）：{risk['level']}\n"
            f"情况：{risk['summary']}\n"
            f"可选动作：{', '.join(item['id'] for item in risk.get('options', []))}\n"
            f"已经私下联系过成员：{'是' if history else '否'}\n"
        )
        spec = get_agent("escalation")
        system = spec.system
        if bool(getattr(self.llm, "supports_native_tools", False)):
            decided = self._escalation_with_tools(project, ask, system)
            if decided is not None:
                return decided
        payload = self.llm.json(
            system=system,
            user=ask,
            schema_hint={"escalate": "true|false", "reason": "string，60 字以内"},
        )
        if not payload or "escalate" not in payload:
            return risk["level"] == RiskLevel.CRITICAL.value, "模型未返回判断，按最保守规则处理"
        return bool(payload.get("escalate")), str(payload.get("reason", ""))[:200]

    def _escalation_with_tools(
        self, project: dict[str, Any], ask: str, system: str
    ) -> tuple[bool, str] | None:
        """Let the agent check the task and its neighbours before paging the leader."""
        spec = get_agent("escalation")
        tools = build_read_tools(self.repo, project=project["id"])
        try:
            run = self.llm.run_agent(
                system=system,
                user=ask,
                output_type=EscalationDecision,
                tools=tools,
                temperature=spec.temperature,
                request_limit=spec.request_limit,
            )
        except Exception:
            return None
        output = getattr(run, "output", None)
        if not isinstance(output, EscalationDecision):
            return None
        return bool(output.escalate), str(output.reason or "")[:200]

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
        phase = current_phase(self.settings, project)
        evidence = self.repo.latest_evidence(task["id"]) if task else None
        report = (evidence or {}).get("report", "")

        if audience == "member":
            instruction = (
                f"给 {member['name'] if member else '这位成员'} 写一段话，不要写成通知。\n"
                f"开头先说你能帮他做什么，不要提“系统检测到”。\n"
                f"如果他其实已经在推进，这段话要让他觉得被理解而不是被怀疑。\n"
                f"像同学一样简短地说明遇到的具体问题，并提供一种可选的帮助。\n"
                f"如果需要对方回复，只问一个有助于解决问题的具体问题。\n"
                f"180 字以内，只用中文。"
            )
        else:
            instruction = (
                "给 Leader 写一段风险摘要，他要在 30 秒内决定要不要动计划。\n"
                "结构：问题 → 影响 → 已经做了什么 → 可选项 → 你建议的下一步。\n"
                "不要评价成员，不要写“某某不靠谱”。\n"
                "如果他其实不需要现在决定，就直说“可以先观察”。\n"
                f"升级理由：{reason or '（未提供）'}\n"
                "200 字以内，只用中文。"
            )

        ask = (
            f"## 上下文\n"
            f"任务：{task['title'] if task else '项目整体'}\n"
            f"任务状态：{task['status'] if task else '—'}\n"
            f"风险：{risk['summary']}\n"
            f"审读意见：{report[:1200] or '（还没有审读意见）'}\n"
            f"可选动作：{', '.join(item['label'] for item in risk.get('options', []))}\n"
            f"已经联系过：{'是' if history else '否'}\n\n"
            f"## 你要写的\n{instruction}"
        )
        system = f"{get_agent('intervention').system}\n\n{phase.briefing()}"
        if bool(getattr(self.llm, "supports_native_tools", False)):
            written = self._write_with_tools(project, system, ask)
            if written:
                return written
        return self.llm.text(system=system, user=ask)

    def _write_with_tools(self, project: dict[str, Any], system: str, ask: str) -> str | None:
        """Let the writer open the task it is writing about before it writes.

        The message is the part a member actually reads; guessing at what the
        blocker is produces the generic "let me know if you need help" note that
        everyone ignores.
        """
        spec = get_agent("intervention")
        tools = build_read_tools(self.repo, project=project["id"])
        try:
            run = self.llm.run_agent(
                system=system,
                user=ask,
                output_type=str,
                tools=tools,
                temperature=spec.temperature,
                request_limit=spec.request_limit,
            )
        except Exception:
            return None
        output = getattr(run, "output", None)
        if not isinstance(output, str) or not output.strip():
            return None
        return output.strip()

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
                "有一条样例或一小段草稿就可以发来，"
                "我先帮你看看格式和缺什么，不会当成最终成果。\n\n"
                f"我能先做的是：{options}。你想从哪一项开始？"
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
        delivered = self.dispatcher.dispatch(intervention, self.repo.get_member(member_id) if member_id else None)
        self.repo.add_event(
            project_id=project_id,
            event_type="intervention.created",
            actor=f"agent:intervention/{audience}",
            payload={
                "intervention_id": intervention["id"],
                "delivered_via": delivered,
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