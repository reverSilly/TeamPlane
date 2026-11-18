from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.models import ProjectStatus, RiskLevel, TaskStatus
from app.repository import Repository
from app.utils import parse_iso, utcnow

OPTIONS = {
    "help": {
        "id": "offer_help",
        "label": "先由 Agent 提供最小样例、脚手架或数据清洗帮助",
        "requires_leader_approval": False,
    },
    "split": {
        "id": "split_task",
        "label": "把任务拆出一个可独立交付的小工作包",
        "requires_leader_approval": True,
    },
    "reassign": {
        "id": "reassign_part",
        "label": "经成员确认后，将一部分工作转给其他成员",
        "requires_leader_approval": True,
    },
    "extend": {
        "id": "adjust_deadline",
        "label": "调整里程碑或降低本轮验收范围",
        "requires_leader_approval": True,
    },
}


class Reconciler:
    """Compare desired state with observable artifacts and produce risks."""

    def __init__(self, repository: Repository):
        self.repo = repository

    def scan(self, project_id: str) -> list[dict[str, Any]]:
        project = self.repo.require_project(project_id)
        if project["status"] not in {
            ProjectStatus.ACTIVE.value,
            ProjectStatus.AT_RISK.value,
            ProjectStatus.DELIVERING.value,
        }:
            return []
        now = utcnow()
        tasks = self.repo.list_tasks(project_id)
        by_key = {task["manifest_key"]: task for task in tasks}
        triggered: list[dict[str, Any]] = []

        for task in tasks:
            if task["status"] == TaskStatus.ACCEPTED.value:
                continue
            triggered.extend(self._task_risks(project_id, task, by_key, now))

        triggered.extend(self._workload_risks(project_id))

        open_risks = self.repo.list_risks(project_id, status="open")
        active_keys = {(risk["task_id"], risk["kind"]) for risk in triggered}
        for risk in open_risks:
            if (risk["task_id"], risk["kind"]) not in active_keys:
                self._resolve_if_stale(risk, tasks)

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
        return triggered

    def _task_risks(
        self,
        project_id: str,
        task: dict[str, Any],
        by_key: dict[str, dict[str, Any]],
        now,
    ) -> list[dict[str, Any]]:
        risks: list[dict[str, Any]] = []
        due = parse_iso(task.get("due_at"))
        evidence_due = parse_iso(task.get("evidence_due_at"))
        artifact = self.repo.latest_artifact(task["id"])
        evidence = self.repo.latest_evidence(task["id"])

        if task["status"] == TaskStatus.BLOCKED.value:
            blocker_summary = ""
            for event in self.repo.list_events(task["project_id"], limit=80):
                if (
                    event["type"] == "blocker.reported"
                    and event["payload"].get("task_id") == task["id"]
                ):
                    blocker_summary = event["payload"].get("summary", "")
                    break
            detail = f"成员确认阻塞：{blocker_summary}" if blocker_summary else "成员已确认任务受阻。"
            risks.append(
                self._upsert(
                    project_id,
                    task,
                    kind="blocked",
                    level=RiskLevel.HIGH,
                    summary=detail + " 系统不会把阻塞归因为个人投入不足。",
                    options=[OPTIONS["help"], OPTIONS["split"], OPTIONS["reassign"]],
                )
            )

        if due and due < now:
            risks.append(
                self._upsert(
                    project_id,
                    task,
                    kind="overdue",
                    level=RiskLevel.CRITICAL,
                    summary=f"计划截止时间 {due:%m-%d %H:%M} 已过，任务尚未验收。",
                    options=[OPTIONS["split"], OPTIONS["reassign"], OPTIONS["extend"]],
                )
            )

        if evidence_due and evidence_due < now and not artifact:
            risks.append(
                self._upsert(
                    project_id,
                    task,
                    kind="no_evidence",
                    level=RiskLevel.HIGH,
                    summary=(
                        f"在中间检查点 {evidence_due:%m-%d %H:%M} 前尚未检测到可审计产物。"
                        "这只表示证据不足，不等同于成员没有工作。"
                    ),
                    options=[OPTIONS["help"], OPTIONS["split"], OPTIONS["extend"]],
                )
            )

        if evidence and evidence["state"] == "failed" and task["status"] != "accepted":
            hours_left = (due - now).total_seconds() / 3600 if due else 999
            level = RiskLevel.HIGH if hours_left <= 48 else RiskLevel.WATCH
            risks.append(
                self._upsert(
                    project_id,
                    task,
                    kind="evidence_failed",
                    level=level,
                    summary=f"最近一次产物审计未通过：{evidence['summary']}",
                    options=[OPTIONS["help"], OPTIONS["split"]],
                    evidence_refs=[evidence["id"]],
                )
            )

        if evidence_due and evidence_due - now <= timedelta(hours=72):
            for dependency_key in task.get("dependencies", []):
                dependency = by_key.get(dependency_key)
                if dependency and dependency["status"] != TaskStatus.ACCEPTED.value:
                    risks.append(
                        self._upsert(
                            project_id,
                            task,
                            kind="upstream_block",
                            level=RiskLevel.WATCH,
                            summary=(
                                f"{dependency['title']} 尚未验收，而本任务将在 "
                                f"{evidence_due:%m-%d %H:%M} 前需要上游产物。"
                            ),
                            options=[OPTIONS["help"], OPTIONS["split"]],
                        )
                    )
                    break
        return risks

    def _workload_risks(self, project_id: str) -> list[dict[str, Any]]:
        workload: dict[str, float] = {}
        for task in self.repo.list_tasks(project_id):
            if task.get("owner_id") and task["status"] != TaskStatus.ACCEPTED.value:
                workload[task["owner_id"]] = workload.get(task["owner_id"], 0.0) + task[
                    "estimated_hours"
                ]
        risks = []
        for member in self.repo.list_members(project_id):
            load = workload.get(member["id"], 0.0)
            if load > member["available_hours"] * 1.15:
                task = next(
                    (
                        item
                        for item in self.repo.list_tasks(project_id)
                        if item.get("owner_id") == member["id"]
                        and item["status"] != TaskStatus.ACCEPTED.value
                    ),
                    None,
                )
                risks.append(
                    self._upsert(
                        project_id,
                        task,
                        kind="workload",
                        level=RiskLevel.WATCH,
                        summary=(
                            f"{member['name']} 的未完成预估工作量约 {load:.1f} 小时，"
                            f"高于自报可用时间 {member['available_hours']:.1f} 小时。"
                        ),
                        options=[OPTIONS["split"], OPTIONS["reassign"], OPTIONS["extend"]],
                    )
                )
        return risks

    def _upsert(
        self,
        project_id: str,
        task: dict[str, Any] | None,
        *,
        kind: str,
        level: RiskLevel,
        summary: str,
        options: list[dict[str, Any]],
        evidence_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        if task is None:
            return self.repo.add_risk(
                project_id=project_id,
                task_id=None,
                level=level.value,
                kind=kind,
                summary=summary,
                options=options,
                evidence_refs=evidence_refs,
            )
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
                    evidence_refs_json=evidence_refs or existing.get("evidence_refs", []),
                )
                existing = self.repo.require_risk(existing["id"])
            return existing
        risk = self.repo.add_risk(
            project_id=project_id,
            task_id=task["id"],
            level=level.value,
            kind=kind,
            summary=summary,
            options=options,
            evidence_refs=evidence_refs,
        )
        self.repo.add_event(
            project_id=project_id,
            event_type="risk.detected",
            actor="service:reconciler",
            payload={"risk_id": risk["id"], "kind": kind, "level": level.value},
        )
        return risk

    def _resolve_if_stale(self, risk: dict[str, Any], tasks: list[dict[str, Any]]) -> None:
        task = next((item for item in tasks if item["id"] == risk["task_id"]), None)
        kind = risk["kind"]
        should_resolve = False
        if task and task["status"] == TaskStatus.ACCEPTED.value:
            should_resolve = True
        elif kind == "no_evidence" and task and self.repo.latest_artifact(task["id"]):
            should_resolve = True
        elif kind == "evidence_failed" and task:
            evidence = self.repo.latest_evidence(task["id"])
            should_resolve = bool(evidence and evidence["state"] != "failed")
        elif kind == "blocked" and task and task["status"] != TaskStatus.BLOCKED.value:
            should_resolve = True
        if should_resolve:
            self.repo.update_risk(risk["id"], status="resolved")
            self.repo.add_event(
                project_id=risk["project_id"],
                event_type="risk.resolved",
                actor="service:reconciler",
                payload={"risk_id": risk["id"], "kind": kind},
            )

