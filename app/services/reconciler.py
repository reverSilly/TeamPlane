from __future__ import annotations

from typing import Any

from app.agents.llm import LLMClient
from app.agents.prompts import INTERVENTION_SYSTEM
from app.config import Settings
from app.models import ProjectStatus, RiskLevel, TaskStatus
from app.phases import current_phase
from app.repository import Repository
from app.utils import parse_iso, utcnow

OPTIONS = {
    "offer_help": {
        "id": "offer_help",
        "label": "先由 Agent 提供最小样例、脚手架或数据清洗帮助",
        "requires_leader_approval": False,
    },
    "split_task": {
        "id": "split_task",
        "label": "把任务拆出一个可独立交付的小工作包",
        "requires_leader_approval": True,
    },
    "reassign_part": {
        "id": "reassign_part",
        "label": "经成员确认后，将一部分工作转给其他成员",
        "requires_leader_approval": True,
    },
    "adjust_deadline": {
        "id": "adjust_deadline",
        "label": "调整里程碑或降低本轮验收范围",
        "requires_leader_approval": True,
    },
    "ask_member": {
        "id": "ask_member",
        "label": "先问一句现状，再决定要不要动计划",
        "requires_leader_approval": False,
    },
}

RISK_KINDS = {
    "blocked",
    "overdue",
    "no_evidence",
    "evidence_unclear",
    "contract_mismatch",
    "upstream_block",
    "workload",
    "scope_drift",
    "other",
}

LEVELS = {RiskLevel.WATCH.value, RiskLevel.HIGH.value, RiskLevel.CRITICAL.value}

SURVEY_SYSTEM = """你在读一个学生小组的当前状态，判断哪里值得提醒 Leader 注意。

你看到的是一份事实快照：任务、时间、谁负责、有没有交东西、最近一次审读意见、
每个人的未完成工作量与自述可用时间。你不需要执行任何规则，请像一个有经验的
项目负责人那样读一遍，然后说出你觉得不对劲的地方。

判断原则：
1. 只有在“可能会影响别人”或“再不动就来不及”的时候才值得报。不要把所有事情都列成风险。
2. 没有交东西不等于没在工作。方案阶段、调研任务、设计任务本来就不产出代码。
   如果你怀疑某人停滞，先建议去问一句，而不是建议催办或换人。
3. 区分「事实」和「你的推测」，在 reason 里写清你依据的是哪几条事实。
4. 如果整体看起来正常，返回空列表。没有人喜欢一个天天报警的系统。
5. 每个人的工作量要结合他自述的可用时间看，不要因为任务多就说他吃力。

风险等级：
- watch：值得知道，但现在不用动
- high：需要在这一两天内处理，否则会影响下游或里程碑
- critical：已经在影响交付，必须现在处理

不要评价个人品格，不要使用“拖延”“敷衍”这类词。用中文，summary 一句话说清是什么事，
reason 说明你从哪些事实看出来，长度不超过 80 字。"""


class Reconciler:
    """Read the current state and ask the model what deserves attention.

    The previous version was a pile of thresholds: due_at < now, evidence_due
    minus 72 hours, load > available_hours * 1.15. Those numbers encoded
    assumptions about how student teams work, and they fired on the wrong things:
    an empty repository in week one is normal, an empty repository in December is
    not. The model reads the whole picture and decides.

    What stays deterministic is only what is not a judgement: which tasks exist,
    what artifacts arrived, whether a member declared a blocker.
    """

    def __init__(self, repository: Repository, llm: LLMClient, settings: Settings):
        self.repo = repository
        self.llm = llm
        self.settings = settings

    # ------------------------------------------------------------------ public
    def scan(self, project_id: str) -> list[dict[str, Any]]:
        project = self.repo.require_project(project_id)
        if project["status"] not in {
            ProjectStatus.ACTIVE.value,
            ProjectStatus.AT_RISK.value,
            ProjectStatus.DELIVERING.value,
        }:
            return []

        facts = self._observe(project_id)
        if not facts["tasks"]:
            return []

        # Declared blockers are facts, not inferences: a member said it out loud.
        observations = self._declared_blockers(facts) + self._survey(project, facts)
        written = [self._write(project_id, facts, item) for item in observations]
        self._close_unmentioned(project_id, facts, written)

        high = [
            risk
            for risk in self.repo.list_risks(project_id, status="open")
            if risk["level"] in {RiskLevel.HIGH.value, RiskLevel.CRITICAL.value}
        ]
        if project["status"] != ProjectStatus.COMPLETE.value:
            self.repo.update_project(
                project_id,
                status=ProjectStatus.AT_RISK.value if high else ProjectStatus.ACTIVE.value,
            )
        return written

    # --------------------------------------------------------------- observing
    def _observe(self, project_id: str) -> dict[str, Any]:
        project = self.repo.require_project(project_id)
        tasks = self.repo.list_tasks(project_id)
        members = {member["id"]: member for member in self.repo.list_members(project_id)}
        events = self.repo.list_events(project_id, limit=120)
        phase = current_phase(self.settings)

        blockers: dict[str, str] = {}
        for event in events:
            if event["type"] == "blocker.reported":
                blocked_task = event["payload"].get("task_id")
                if blocked_task and blocked_task not in blockers:
                    blockers[blocked_task] = event["payload"].get("summary", "")

        load: dict[str, float] = {}
        for task in tasks:
            if task.get("owner_id") and task["status"] != TaskStatus.ACCEPTED.value:
                load[task["owner_id"]] = load.get(task["owner_id"], 0.0) + task["estimated_hours"]

        by_key = {task["manifest_key"]: task for task in tasks}
        task_facts = []
        for task in tasks:
            artifact = self.repo.latest_artifact(task["id"])
            evidence = self.repo.latest_evidence(task["id"])
            owner = members.get(task.get("owner_id") or "")
            due = parse_iso(task.get("due_at"))
            task_facts.append(
                {
                    "id": task["id"],
                    "key": task["manifest_key"],
                    "title": task["title"],
                    "status": task["status"],
                    "accepted": task["status"] == TaskStatus.ACCEPTED.value,
                    "owner": owner["name"] if owner else "未分配",
                    "due": f"{due:%m-%d %H:%M}" if due else None,
                    "hours_estimated": task["estimated_hours"],
                    "blocked_by": [
                        key
                        for key in task.get("dependencies", [])
                        if by_key.get(key) and by_key[key]["status"] != TaskStatus.ACCEPTED.value
                    ],
                    "has_artifact": bool(artifact),
                    "artifact_count": len(self.repo.list_artifacts(task["id"])),
                    "last_artifact": artifact["filename"] if artifact else None,
                    "checker_state": evidence["state"] if evidence else "missing",
                    "checker_summary": evidence["summary"] if evidence else "",
                    "checker_recommendation": (
                        evidence.get("recommendation") if evidence else ""
                    ),
                    "member_note": blockers.get(task["id"], ""),
                    "criteria": task.get("acceptance_criteria", []),
                }
            )

        member_facts = [
            {
                "name": member["name"],
                "role": member["role"],
                "skills": member.get("skills", []),
                "available_hours": member["available_hours"],
                "unfinished_hours": round(load.get(member["id"], 0.0), 1),
            }
            for member in members.values()
            if member["role"] != "observer"
        ]

        return {
            "project": {
                "title": project["title"],
                "deadline": project["deadline"],
                "phase": phase.label,
                "days_to_milestone": phase.days_left,
                "stance": phase.stance,
            },
            "members": member_facts,
            "tasks": task_facts,
        }

    # ---------------------------------------------------------------- judging
    def _survey(self, project: dict[str, Any], facts: dict[str, Any]) -> list[dict[str, Any]]:
        if not self.llm.enabled:
            return []

        payload = self.llm.json(
            system=SURVEY_SYSTEM,
            user=(
                f"当前时间：{utcnow():%Y-%m-%d %H:%M}\n"
                f"阶段：{facts['project']['phase']}（距离下一个里程碑 "
                f"{facts['project']['days_to_milestone']} 天）\n\n"
                f"事实快照：\n{facts}\n\n"
                "请返回 risks 列表；如果没什么可报的，就返回空数组。"
            ),
            schema_hint={
                "risks": [
                    {
                        "task_key": "string 或 null（项目级问题填 null）",
                        "kind": " | ".join(sorted(RISK_KINDS)),
                        "level": "watch | high | critical",
                        "summary": "string，一句话",
                        "reason": "string，依据了哪几条事实",
                        "options": ["offer_help|split_task|reassign_part|adjust_deadline|ask_member"],
                    }
                ]
            },
        )
        if not payload:
            return []

        items = payload.get("risks")
        if not isinstance(items, list):
            return []

        observations: list[dict[str, Any]] = []
        for item in items[:8]:
            if not isinstance(item, dict) or not item.get("summary"):
                continue
            kind = str(item.get("kind", "other")).lower()
            level = str(item.get("level", "watch")).lower()
            observations.append(
                {
                    "task_key": item.get("task_key"),
                    "kind": kind if kind in RISK_KINDS else "other",
                    "level": level if level in LEVELS else RiskLevel.WATCH.value,
                    "summary": str(item["summary"])[:400],
                    "reason": str(item.get("reason", ""))[:400],
                    "options": item.get("options") or ["ask_member"],
                    "source": "model",
                }
            )
        return observations

    def _declared_blockers(self, facts: dict[str, Any]) -> list[dict[str, Any]]:
        """A member said they are stuck. That is a fact and never needs a model."""
        observations = []
        for task in facts["tasks"]:
            if task["status"] != TaskStatus.BLOCKED.value:
                continue
            note = task["member_note"] or "成员已确认任务受阻。"
            observations.append(
                {
                    "task_key": task["key"],
                    "kind": "blocked",
                    "level": RiskLevel.WATCH.value,
                    "summary": f"成员主动说明卡住了：{note}",
                    "reason": "这是成员自己报告的阻塞，不是系统推断。",
                    "options": ["offer_help", "split_task", "ask_member"],
                    "source": "declared",
                }
            )
        return observations

    # ---------------------------------------------------------------- writing
    def _write(
        self, project_id: str, facts: dict[str, Any], item: dict[str, Any]
    ) -> dict[str, Any]:
        by_key = {task["key"]: task for task in facts["tasks"]}
        task_fact = by_key.get(item.get("task_key") or "")
        task = (
            next(
                (
                    candidate
                    for candidate in self.repo.list_tasks(project_id)
                    if candidate["manifest_key"] == task_fact["key"]
                ),
                None,
            )
            if task_fact
            else None
        )

        options = [
            OPTIONS[option]
            for option in item.get("options", [])
            if isinstance(option, str) and option in OPTIONS
        ] or [OPTIONS["ask_member"]]

        summary = item["summary"]
        if item.get("reason") and item["source"] == "model":
            summary = f"{summary}（依据：{item['reason']}）"

        return self._upsert(
            project_id,
            task,
            kind=item["kind"],
            level=RiskLevel(item["level"]),
            summary=summary,
            options=options,
        )

    def _upsert(
        self,
        project_id: str,
        task: dict[str, Any] | None,
        *,
        kind: str,
        level: RiskLevel,
        summary: str,
        options: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if task is None:
            existing = self.repo.open_risk(project_id, None, kind)
            if existing:
                if existing["summary"] != summary or existing["level"] != level.value:
                    self.repo.update_risk(
                        existing["id"],
                        level=level.value,
                        summary=summary,
                        options_json=options,
                    )
                    return self.repo.require_risk(existing["id"])
                return existing
            risk = self.repo.add_risk(
                project_id=project_id,
                task_id=None,
                level=level.value,
                kind=kind,
                summary=summary,
                options=options,
            )
            self._log_new(project_id, risk)
            return risk

        existing = self.repo.open_risk(project_id, task["id"], kind)
        if existing:
            changed = (
                existing["level"] != level.value
                or existing["summary"] != summary
                or existing["options"] != options
            )
            if changed:
                self.repo.update_risk(
                    existing["id"],
                    level=level.value,
                    summary=summary,
                    options_json=options,
                )
                return self.repo.require_risk(existing["id"])
            return existing

        risk = self.repo.add_risk(
            project_id=project_id,
            task_id=task["id"],
            level=level.value,
            kind=kind,
            summary=summary,
            options=options,
        )
        self._log_new(project_id, risk)
        return risk

    def _log_new(self, project_id: str, risk: dict[str, Any]) -> None:
        self.repo.add_event(
            project_id=project_id,
            event_type="risk.detected",
            actor="agent:reconciler",
            payload={"risk_id": risk["id"], "kind": risk["kind"], "level": risk["level"]},
        )

    def _close_unmentioned(
        self,
        project_id: str,
        facts: dict[str, Any],
        written: list[dict[str, Any]],
    ) -> None:
        """Close risks the survey no longer raises, plus the ones solved by facts.

        The model reads the whole picture on every pass. If it no longer mentions
        something, that thing is no longer a problem; if a task got accepted or a
        blocker was cleared, that is a fact and closes the risk regardless.
        """
        alive = {risk["id"] for risk in written}
        still_blocked = {
            task["id"] for task in facts["tasks"] if task["status"] == TaskStatus.BLOCKED.value
        }

        for risk in self.repo.list_risks(project_id, status="open"):
            if risk["id"] in alive:
                continue
            if risk["kind"] == "blocked" and risk["task_id"] in still_blocked:
                continue
            self.repo.update_risk(risk["id"], status="resolved")
            self.repo.add_event(
                project_id=project_id,
                event_type="risk.resolved",
                actor="agent:reconciler",
                payload={"risk_id": risk["id"], "kind": risk["kind"]},
            )
