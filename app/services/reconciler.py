from __future__ import annotations

from typing import Any

from app.agents.llm import LLMClient
from app.agents.outputs import SurveyReport
from app.agents.registry import get_agent
from app.config import Settings
from app.services.agent_tools import build_read_tools
from app.services.assistance import cases, active
from app.services.handoffs import Handoffs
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
        survey = self._survey(project, facts)
        observations = self._declared_blockers(facts) + (survey or [])
        written = [self._write(project_id, facts, item) for item in observations]
        if survey is not None:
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

    # ------------------------------------------------------- Layer 2: DAG hooks
    def propagate_node_hook(
        self, project_id: str, source_task_id: str, note: str = ""
    ) -> list[dict[str, Any]]:
        """Push an upstream snapshot down and mark the projection stale.

        Layer 2 is a *derived* projection: when node u changes, every node v that
        depends on u gets the new snapshot and a stale flag, and the audit agent
        recomputes v on the next pass. Nothing here decides whether v is on track
        — that is the model's job; this only records what actually changed.
        """
        tasks = self.repo.list_tasks(project_id)
        source = self.repo.require_task(source_task_id)
        source_key = source.get("manifest_key") or source["id"]
        latest_art = self.repo.latest_artifact(source_task_id)
        latest_ev = self.repo.latest_evidence(source_task_id)

        propagated: list[dict[str, Any]] = []
        for downstream in tasks:
            dependencies = downstream.get("dependencies") or []
            if source_key not in dependencies and source["id"] not in dependencies:
                continue
            existing = [
                item
                for item in (downstream.get("upstream_context") or [])
                if item.get("task_id") != source["id"]
            ]
            snapshot = {
                "task_id": source["id"],
                "manifest_key": source_key,
                "title": source["title"],
                "status": source["status"],
                "latest_artifact": latest_art["filename"] if latest_art else None,
                "summary": (latest_ev or {}).get("summary") or note,
                "note": note,
            }
            existing.append(snapshot)
            update: dict[str, Any] = {"upstream_context": existing}
            if self.repo.latest_artifact(downstream["id"]):
                update["projection_stale"] = 1
            self.repo.update_task(downstream["id"], **update)
            self.repo.add_event(
                project_id=project_id,
                event_type="dag.hook.propagated",
                actor="system:dag-hook",
                payload={
                    "source_task_id": source["id"],
                    "target_task_id": downstream["id"],
                    "source_status": source["status"],
                    "note": note,
                },
            )
            if source["status"] == TaskStatus.ACCEPTED.value and downstream.get("owner_id"):
                self.repo.add_event(
                    project_id=project_id,
                    event_type="dag.downstream_notified",
                    actor="system:dag-hook",
                    payload={
                        "source_task_id": source["id"],
                        "target_task_id": downstream["id"],
                        "owner_id": downstream["owner_id"],
                        "message": f"上游「{source['title']}」已通过门控，可以按最新产物接力推进。",
                    },
                )
            propagated.append(snapshot)
        return propagated

    # --------------------------------------------------------------- observing
    def _observe(self, project_id: str) -> dict[str, Any]:
        project = self.repo.require_project(project_id)
        tasks = self.repo.list_tasks(project_id)
        members = {member["id"]: member for member in self.repo.list_members(project_id)}
        phase = current_phase(self.settings, project)
        with self.repo.database.connect() as conn:
            requests = cases(conn, project_id)
        blockers = {}
        for task_id, history in requests.items():
            case = active(history)
            if case:
                parts = [case["summary"]]
                if case["needs_help_with"]:
                    parts.append("希望获得：" + case["needs_help_with"])
                if case["updates"]:
                    parts.append("最新进展：" + case["updates"][-1]["note"])
                blockers[task_id] = " ".join(parts)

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
                    "member_note": blockers.get(task["id"], "") if task["status"] == "blocked" else "",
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
            "sample_handoffs": [
                {key: entry[key] for key in ("source", "target", "version", "fields", "check")}
                for entry in Handoffs(self.repo).entries(project, tasks)
            ],
            "tasks": task_facts,
        }

    # ---------------------------------------------------------------- judging
    def _survey(self, project: dict[str, Any], facts: dict[str, Any]) -> list[dict[str, Any]] | None:
        if not self.llm.enabled:
            return None

        ask = (
            f"当前时间：{utcnow():%Y-%m-%d %H:%M}\n"
            f"阶段：{facts['project']['phase']}（距离下一个里程碑 "
            f"{facts['project']['days_to_milestone']} 天）\n\n"
            f"事实快照：\n{facts}\n\n"
            "请返回 risks 列表；如果没什么可报的，就返回空数组。"
        )
        items: Any = None
        if bool(getattr(self.llm, "supports_native_tools", False)):
            items = self._survey_with_tools(project, ask)
        if items is None:
            payload = self.llm.json(
                system=get_agent("survey").system,
                user=ask,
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
                return None
            items = payload.get("risks")
        if not isinstance(items, list):
            return None

        observations: list[dict[str, Any]] = []
        for item in items[:8]:
            if hasattr(item, "model_dump"):
                item = item.model_dump()
            if not isinstance(item, dict) or not isinstance(item.get("summary"), str) or not isinstance(item.get("task_key") or "", str):
                return None
            kind = str(item.get("kind", "other")).lower()
            level = str(item.get("level", "watch")).lower()
            observations.append(
                {
                    "task_key": item.get("task_key"),
                    "kind": kind if kind in RISK_KINDS else "other",
                    "level": level if level in LEVELS else RiskLevel.WATCH.value,
                    "summary": str(item["summary"])[:400],
                    "reason": str(item.get("reason", ""))[:400],
                    "options": item["options"] if isinstance(item.get("options"), list) else ["ask_member"],
                    "source": "model",
                }
            )
        return observations

    def _survey_with_tools(self, project: dict[str, Any], ask: str) -> Any:
        """The patrol may open a task or list artifacts before calling a risk.

        Measured facts snapshots get long and lossy; letting the agent read the
        specific task it is suspicious about is the difference between "T3 looks
        behind" and "T3 depends on a JSON contract T2 renamed".
        """
        spec = get_agent("survey")
        tools = build_read_tools(self.repo, project=project["id"])
        try:
            run = self.llm.run_agent(
                system=spec.system,
                user=ask,
                output_type=SurveyReport,
                tools=tools,
                temperature=spec.temperature,
                request_limit=spec.request_limit,
            )
        except Exception:
            return None
        output = getattr(run, "output", None)
        if not isinstance(output, SurveyReport):
            return None
        return output.risks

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