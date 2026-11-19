from __future__ import annotations

from typing import Any

from app.agents.llm import LLMClient
from app.config import Settings
from app.models import RiskLevel, TaskStatus
from app.phases import current_phase
from app.repository import Repository
from app.schemas import DagPreviewRequest

SURVEY_SYSTEM = """你在读一个学生小组的当前状态，判断哪里值得提醒 Leader 注意。

你看到的是一份事实快照：任务、时间、谁负责、有没有交东西、最近一次审计结果、
每个人的未完成工作量与自述可用时间。你不需要执行任何规则，请像一个有经验的
项目负责人那样读一遍，然后说出你觉得不对劲的地方。

判断原则：
1. 只有在“可能会影响别人”或“再不动就来不及”的时候才值得报。不要把所有事情都列成风险。
2. 没有交东西不等于没在工作。方案阶段、调研任务、设计任务本来就不产出代码。
   如果你怀疑某人停滞，先建议去问一句，而不是建议催办或换人。
3. 区分「事实」和「你的推测」，在 reason 里写清你依据的是哪几条事实。
4. 如果整体看起来正常，返回空列表。
5. 不要评价个人品格，保持客观、简明、犀利。

风险等级：
- watch：值得知道，但现在不用动
- high：需要在这一两天内处理，否则会影响下游或里程碑
- critical：已经在影响交付，必须现在处理"""


class Reconciler:
    """Two-layer DAG reconciler: Layer 1 Spec previews/apply & Layer 2 Hook propagation."""

    def __init__(self, repository: Repository, llm: LLMClient, settings: Settings):
        self.repo = repository
        self.llm = llm
        self.settings = settings

    # ------------------------------------------------- Layer 2: Hook propagation
    def propagate_node_hook(
        self, project_id: str, source_task_id: str, note: str = ""
    ) -> list[dict[str, Any]]:
        """When upstream node u updates status/artifact/spec, push hook to downstream nodes v."""
        tasks = self.repo.list_tasks(project_id)
        source = self.repo.require_task(source_task_id)
        source_key = source.get("manifest_key") or source["id"]
        latest_art = self.repo.latest_artifact(source_task_id)
        latest_ev = self.repo.latest_evidence(source_task_id)

        propagated: list[dict[str, Any]] = []
        for downstream in tasks:
            deps = downstream.get("dependencies") or []
            if source_key not in deps and source["id"] not in deps:
                continue

            existing_ctx = [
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
                "summary": (latest_ev["summary"] if latest_ev else "") or note,
                "note": note,
            }
            existing_ctx.append(snapshot)
            updates: dict[str, Any] = {"upstream_context": existing_ctx}
            if self.repo.latest_artifact(downstream["id"]):
                updates["projection_stale"] = 1
            self.repo.update_task(downstream["id"], **updates)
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
            if source["status"] == TaskStatus.ACCEPTED.value:
                self.repo.add_event(
                    project_id=project_id,
                    event_type="dag.downstream_notified",
                    actor="system:dag-hook",
                    payload={
                        "source_task_id": source["id"],
                        "target_task_id": downstream["id"],
                        "owner_id": downstream.get("owner_id"),
                        "message": f"上游「{source['title']}」已通过门控，请查收最新产物并接力推进。",
                    },
                )
            propagated.append(snapshot)
        return propagated

    # --------------------------------------- Layer 1: Preview & Apply Spec DAG
    def preview_spec_change(
        self, project_id: str, task_id: str, req: DagPreviewRequest
    ) -> dict[str, Any]:
        """Generate a dry-run preview for Layer 1 Spec DAG changes. Never mutates DAG."""
        project = self.repo.require_project(project_id)
        tasks = self.repo.list_tasks(project_id)
        target = self.repo.require_task(task_id)
        target_key = target.get("manifest_key") or target["id"]
        by_key = {(t.get("manifest_key") or t["id"]): t for t in tasks}

        node_changes: list[dict[str, Any]] = []
        contract_notes: list[str] = []

        if req.action == "force_approve":
            node_changes.append(
                {
                    "task_id": target["id"],
                    "manifest_key": target_key,
                    "title": target["title"],
                    "direction": "target",
                    "old_status": target["status"],
                    "new_status": TaskStatus.ACCEPTED.value,
                    "old_criteria": target.get("acceptance_criteria") or [],
                    "new_criteria": req.updated_criteria,
                    "reason": f"组长强制通过（豁免放宽约束）：{req.reason or '允许带当前版本进入下游'}",
                }
            )
            for t in tasks:
                deps = t.get("dependencies") or []
                if target_key in deps or target["id"] in deps:
                    note = f"上游「{target['title']}」已由组长豁免放行（{req.reason or '约束已放宽'}），请按当前实际版本兼容处理。"
                    contract_notes.append(f"{t['title']}: {note}")
                    node_changes.append(
                        {
                            "task_id": t["id"],
                            "manifest_key": t.get("manifest_key") or t["id"],
                            "title": t["title"],
                            "direction": "downstream",
                            "old_status": t["status"],
                            "new_status": t["status"],
                            "reason": note,
                        }
                    )
            summary = f"强制通过「{target['title']}」（仅向下游传播豁免说明，上游不受影响）。"
        else:
            new_status = (
                TaskStatus.NEEDS_REVISION.value
                if req.action == "reject"
                else target["status"]
            )
            node_changes.append(
                {
                    "task_id": target["id"],
                    "manifest_key": target_key,
                    "title": target["title"],
                    "direction": "target",
                    "old_status": target["status"],
                    "new_status": new_status,
                    "old_criteria": target.get("acceptance_criteria") or [],
                    "new_criteria": req.updated_criteria,
                    "new_description": req.updated_description,
                    "new_dependencies": req.updated_dependencies,
                    "new_release_policy": req.updated_release_policy,
                    "reason": req.reason or "组长调整约束/打回重修",
                }
            )
            upstream_tasks = [
                by_key[dep] for dep in (target.get("dependencies") or []) if dep in by_key
            ]
            downstream_tasks = [
                t
                for t in tasks
                if target_key in (t.get("dependencies") or [])
                or target["id"] in (t.get("dependencies") or [])
            ]
            impacted = self._analyze_bidirectional_impact(
                project=project,
                target=target,
                req=req,
                upstream_tasks=upstream_tasks,
                downstream_tasks=downstream_tasks,
            )
            node_changes.extend(impacted)
            summary = f"「{target['title']}」{req.action} 变更预览：涉及 {len(node_changes)} 个节点，等待组长批准后生效。"

        preview_payload = {
            "project_id": project_id,
            "task_id": task_id,
            "action": req.action,
            "reason": req.reason,
            "summary": summary,
            "node_changes": node_changes,
            "contract_notes": contract_notes,
        }
        return self.repo.add_dag_preview(
            project_id=project_id,
            task_id=task_id,
            action=req.action,
            reason=req.reason,
            preview=preview_payload,
        )

    def apply_dag_preview(
        self, project_id: str, preview_id: str, approved: bool, note: str = ""
    ) -> dict[str, Any]:
        """Apply Layer 1 Spec DAG preview only after explicit leader approval."""
        preview_row = self.repo.require_dag_preview(preview_id)
        if preview_row["project_id"] != project_id:
            raise ValueError("dag preview does not belong to this project")
        if preview_row["status"] != "pending":
            raise ValueError("dag preview has already been decided")

        decided = self.repo.decide_dag_preview(preview_id, approved)
        if not approved:
            self.repo.add_event(
                project_id=project_id,
                event_type="dag.preview_rejected",
                actor="leader",
                payload={"preview_id": preview_id, "note": note},
            )
            return decided

        data = preview_row.get("preview") or {}
        changed_ids: list[str] = []
        for change in data.get("node_changes") or []:
            tid = change.get("task_id")
            if not tid:
                continue
            updates: dict[str, Any] = {}
            if change.get("new_status"):
                updates["status"] = change["new_status"]
            if change.get("new_criteria") is not None:
                updates["acceptance_criteria"] = change["new_criteria"]
            if change.get("new_description") is not None:
                updates["description"] = change["new_description"]
            if change.get("new_dependencies") is not None:
                updates["dependencies"] = change["new_dependencies"]
            if change.get("new_release_policy") is not None:
                updates["release_policy"] = change["new_release_policy"]
            if updates:
                if data.get("action") != "force_approve" and self.repo.latest_artifact(tid):
                    updates["projection_stale"] = 1
                self.repo.update_task(tid, **updates)
                changed_ids.append(tid)

        for tid in changed_ids:
            self.propagate_node_hook(
                project_id, tid, note or data.get("reason") or "组长批准第一层 DAG 变更"
            )

        self.repo.add_event(
            project_id=project_id,
            event_type="dag.preview_approved",
            actor="leader",
            payload={"preview_id": preview_id, "changed_tasks": changed_ids, "note": note},
        )
        return decided

    def _analyze_bidirectional_impact(
        self,
        *,
        project: dict[str, Any],
        target: dict[str, Any],
        req: DagPreviewRequest,
        upstream_tasks: list[dict[str, Any]],
        downstream_tasks: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if self.llm.enabled and (upstream_tasks or downstream_tasks):
            prompt = (
                f"项目：{project['title']}\n"
                f"变更目标节点：{target['title']}（当前状态：{target['status']}）\n"
                f"操作：{req.action}，理由：{req.reason}\n"
                f"上游节点：{[(t['id'], t['title'], t['status']) for t in upstream_tasks]}\n"
                f"下游节点：{[(t['id'], t['title'], t['status']) for t in downstream_tasks]}\n"
                "请分析哪些上游节点可能因新约束不再满足、哪些下游节点受影响需要挂起或重算。"
            )
            payload = self.llm.json(
                system="你是双层 DAG 影响分析器。仅输出合法 JSON，不擅自改变未受影响的节点。",
                user=prompt,
                schema_hint={
                    "impacts": [
                        {
                            "task_id": "string",
                            "direction": "upstream | downstream",
                            "new_status": "needs_revision | assigned | blocked | in_progress",
                            "reason": "string",
                        }
                    ]
                },
            )
            if payload and isinstance(payload.get("impacts"), list):
                out: list[dict[str, Any]] = []
                by_id = {t["id"]: t for t in upstream_tasks + downstream_tasks}
                for item in payload["impacts"]:
                    tid = item.get("task_id")
                    if tid in by_id:
                        t = by_id[tid]
                        out.append(
                            {
                                "task_id": tid,
                                "manifest_key": t.get("manifest_key") or tid,
                                "title": t["title"],
                                "direction": item.get("direction", "downstream"),
                                "old_status": t["status"],
                                "new_status": item.get("new_status") or t["status"],
                                "reason": str(item.get("reason") or "")[:200],
                            }
                        )
                return out

        impacts: list[dict[str, Any]] = []
        for t in upstream_tasks:
            impacts.append(
                {
                    "task_id": t["id"],
                    "manifest_key": t.get("manifest_key") or t["id"],
                    "title": t["title"],
                    "direction": "upstream",
                    "old_status": t["status"],
                    "new_status": t["status"],
                    "reason": "上游依赖节点：请人工确认其产物是否仍满足新约束",
                }
            )
        for t in downstream_tasks:
            impacts.append(
                {
                    "task_id": t["id"],
                    "manifest_key": t.get("manifest_key") or t["id"],
                    "title": t["title"],
                    "direction": "downstream",
                    "old_status": t["status"],
                    "new_status": t["status"],
                    "reason": "下游依赖节点：上游变更后将通过 Hook 同步最新上下文",
                }
            )
        return impacts

    # ------------------------------------------------- Project risk scanning
    def scan(self, project_id: str) -> list[dict[str, Any]]:
        project = self.repo.require_project(project_id)
        facts = self._observe(project_id)
        observations = self._survey(project, facts) + self._declared_blockers(facts)
        written: list[dict[str, Any]] = []
        active_pairs: set[tuple[str | None, str]] = set()
        for item in observations:
            risk = self._write(project_id, facts, item)
            written.append(risk)
            active_pairs.add((risk["task_id"], risk["kind"]))
        self._close_unmentioned(project_id, active_pairs)
        return written

    def _observe(self, project_id: str) -> dict[str, Any]:
        project = self.repo.require_project(project_id)
        tasks = self.repo.list_tasks(project_id)
        members = {member["id"]: member for member in self.repo.list_members(project_id)}
        phase = current_phase(self.settings)

        task_facts = []
        load: dict[str, float] = {}
        for task in tasks:
            owner = members.get(task["owner_id"]) if task.get("owner_id") else None
            artifact = self.repo.latest_artifact(task["id"])
            evidence = self.repo.latest_evidence(task["id"])
            if task.get("owner_id") and task["status"] != TaskStatus.ACCEPTED.value:
                load[task["owner_id"]] = load.get(task["owner_id"], 0.0) + task["estimated_hours"]
            task_facts.append(
                {
                    "key": task["manifest_key"] or task["id"],
                    "id": task["id"],
                    "title": task["title"],
                    "owner": owner["name"] if owner else None,
                    "status": task["status"],
                    "release_policy": task.get("release_policy", "auto_pass"),
                    "due_at": task["due_at"],
                    "latest_artifact": artifact["filename"] if artifact else None,
                    "latest_evidence_summary": evidence["summary"] if evidence else None,
                }
            )
        return {
            "project": {"title": project["title"], "phase": phase.label, "days_to_milestone": phase.days_left},
            "tasks": task_facts,
            "members": [
                {"name": m["name"], "available_hours": m["available_hours"], "unfinished_hours": round(load.get(m["id"], 0.0), 1)}
                for m in members.values()
                if m["role"] != "observer"
            ],
        }

    def _survey(self, project: dict[str, Any], facts: dict[str, Any]) -> list[dict[str, Any]]:
        if not self.llm.enabled:
            return []
        payload = self.llm.json(
            system=SURVEY_SYSTEM,
            user=f"当前项目事实快照：{facts}",
            schema_hint={
                "risks": [
                    {
                        "task_key": "string | null",
                        "kind": "string，自由描述风险类型",
                        "level": "watch | high | critical",
                        "summary": "string",
                        "reason": "string",
                        "suggested_action": "string，自由描述建议动作",
                    }
                ]
            },
        )
        items = (payload or {}).get("risks")
        if not isinstance(items, list):
            return []
        out: list[dict[str, Any]] = []
        for item in items[:8]:
            if not isinstance(item, dict) or not item.get("summary"):
                continue
            level = str(item.get("level", "watch")).lower()
            if level not in {RiskLevel.WATCH.value, RiskLevel.HIGH.value, RiskLevel.CRITICAL.value}:
                level = RiskLevel.WATCH.value
            out.append(
                {
                    "task_key": item.get("task_key"),
                    "kind": str(item.get("kind") or "risk")[:40],
                    "level": level,
                    "summary": str(item["summary"])[:400],
                    "reason": str(item.get("reason", ""))[:400],
                    "suggested_action": str(item.get("suggested_action") or "联系成员确认现状"),
                }
            )
        return out

    def _declared_blockers(self, facts: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for task in facts["tasks"]:
            if task["status"] != TaskStatus.BLOCKED.value:
                continue
            out.append(
                {
                    "task_key": task["key"],
                    "kind": "blocked",
                    "level": RiskLevel.WATCH.value,
                    "summary": f"成员主动声明任务「{task['title']}」受阻。",
                    "reason": "成员主动上报阻塞。",
                    "suggested_action": "协调解决阻塞或调整任务拆分",
                }
            )
        return out

    def _write(self, project_id: str, facts: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        by_key = {t["key"]: t for t in facts["tasks"]}
        tf = by_key.get(item.get("task_key") or "")
        task_id = tf["id"] if tf else None
        options = [{"id": "custom", "label": item.get("suggested_action", "跟进处理"), "requires_leader_approval": True}]
        existing = self.repo.open_risk(project_id, task_id, item["kind"])
        if existing:
            return self.repo.update_risk(
                existing["id"],
                level=item["level"],
                summary=item["summary"],
                options=options,
            )
        return self.repo.add_risk(
            project_id=project_id,
            task_id=task_id,
            level=item["level"],
            kind=item["kind"],
            summary=item["summary"],
            evidence_refs=[item.get("reason", "")],
            options=options,
        )

    def _close_unmentioned(self, project_id: str, active_pairs: set[tuple[str | None, str]]) -> None:
        for risk in self.repo.list_risks(project_id, status="open"):
            if (risk["task_id"], risk["kind"]) not in active_pairs:
                self.repo.update_risk(risk["id"], status="resolved")
