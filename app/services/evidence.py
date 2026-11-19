from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agents.llm import LLMClient
from app.config import Settings
from app.models import (
    CriterionReview,
    EvidenceResult,
    EvidenceState,
    ReleasePolicy,
    TaskStatus,
)
from app.phases import current_phase
from app.repository import Repository
from app.schemas import ManualAuditAction
from app.services.extractors import ExtractorRegistry, resolve_artifact_path

logger = logging.getLogger(__name__)


class AuditAgentOutput(BaseModel):
    """Structured final output of the Pydantic AI tool-using Audit Agent."""

    report: str = Field(description="基于产物原文的自然语言审计报告")
    reviews: list[CriterionReview] = Field(
        default_factory=list,
        description="逐条验收约束的原文引用与对齐说明",
    )


class EvidenceChecker:
    """Event-sourced Layer 2 node-state projector (Tool-Using Audit Agent).

    Task status on Layer 2 is a projection computed from Layer 1 Spec, immutable
    artifact/event history, and upstream projections. Stale nodes are recomputed
    incrementally on write (async) or during reconciliation runs.
    """

    def __init__(
        self,
        repository: Repository,
        llm: LLMClient,
        settings: Settings,
        hook_dispatcher: Any = None,
        extractors: ExtractorRegistry | None = None,
    ):
        self.repo = repository
        self.llm = llm
        self.settings = settings
        self.hook_dispatcher = hook_dispatcher
        self.extractors = extractors or ExtractorRegistry.default()

    def recompute_stale_tasks(self, project_id: str) -> list[dict[str, Any]]:
        """Entry point for write-time async incremental projection recomputation."""
        return self.read_latest(project_id)

    def read_latest(self, project_id: str) -> list[dict[str, Any]]:
        project = self.repo.require_project(project_id)
        tasks = self.repo.list_tasks(project_id)
        manifest = project.get("manifest") or {}
        results: list[dict[str, Any]] = []

        for task in tasks:
            artifact = self.repo.latest_artifact(task["id"])
            if not artifact:
                continue
            existing = self.repo.latest_evidence(task["id"])
            is_stale = bool(task.get("projection_stale"))
            if existing and existing["artifact_id"] == artifact["id"] and not is_stale:
                continue

            based_on_seq = self.repo.latest_event_seq(project_id)
            result = self.read_artifact(project, task, artifact, manifest)
            record = self.repo.add_evidence(
                project_id=project_id,
                task_id=task["id"],
                artifact_id=artifact["id"],
                state=result.state.value,
                summary=result.summary,
                report=result.report,
                model=result.model,
                reviews=[review.model_dump() for review in result.reviews],
            )
            if not result.manual_review_required:
                self.repo.update_task(
                    task["id"],
                    projection_stale=0,
                    projected_seq=based_on_seq,
                )
            else:
                self.repo.update_task(task["id"], projection_stale=1)

            self.repo.add_event(
                project_id=project_id,
                event_type="audit.projected",
                actor="agent:audit-agent",
                payload={
                    "task_id": task["id"],
                    "artifact_id": artifact["id"],
                    "based_on_seq": based_on_seq,
                    "state": result.state.value,
                    "manual_review_required": result.manual_review_required,
                    "actions_taken": result.actions_taken,
                    "model": result.model,
                },
            )
            results.append(record)
        return results

    def read_artifact(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        manifest: dict[str, Any] | None = None,
    ) -> EvidenceResult:
        content, note = self._read_content(artifact)
        if content is None:
            return self._manual_fallback(
                project=project,
                task=task,
                artifact=artifact,
                reason=f"内容暂无法由模型直接读取：{note}",
            )

        if not self.llm.enabled:
            return self._manual_fallback(
                project=project,
                task=task,
                artifact=artifact,
                reason="当前未配置可用模型，已转入人工审核台。",
            )

        prompt = self._build_prompt(project, task, artifact, content, note, manifest)
        if self.llm.supports_native_tools:
            return self._audit_with_pydantic_ai(project, task, artifact, prompt)

        outcome = self.llm.json_result(
            system=self._system(),
            user=prompt,
            schema_hint={
                "report": "string，基于产物原文的审计报告",
                "reviews": [
                    {
                        "criterion": "string，验收项",
                        "quote": "string，产物原文片段",
                        "comment": "string，对齐情况说明",
                    }
                ],
                "tool_calls": [
                    {
                        "tool": "notify_member | report_to_leader | update_task_node_state",
                        "message": "string（notify_member / report_to_leader 时填写）",
                        "needs_intervention": "boolean（report_to_leader 时填写）",
                        "new_status": "in_progress | needs_revision | accepted | evidence_received（update_task_node_state 时填写）",
                        "progress_summary": "string（update_task_node_state 时填写）",
                    }
                ],
            },
        )
        if not outcome.ok or not outcome.value:
            self.repo.add_event(
                project_id=project["id"],
                event_type="audit.failed",
                actor="agent:audit-agent",
                payload={
                    "task_id": task["id"],
                    "artifact_id": artifact["id"],
                    "error_kind": outcome.error_kind,
                    "error_message": outcome.error_message[:300],
                },
            )
            return self._manual_fallback(
                project=project,
                task=task,
                artifact=artifact,
                reason=f"模型调用失败（{outcome.error_kind or 'unknown'}），已保留待审状态并转入人工审核台。",
            )

        return self._execute_agent_payload(project, task, artifact, outcome.value)

    def _audit_with_pydantic_ai(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        prompt: str,
    ) -> EvidenceResult:
        """Run native Pydantic AI tool-calling loop with staged atomic side effects.

        Control-plane tools record into `staged_calls` during the LLM loop and are
        committed to the repository ONLY after the agent finishes cleanly with a
        validated `AuditAgentOutput`, eliminating half-applied states on unstable APIs.
        """
        staged_calls: list[dict[str, Any]] = []
        policy = task.get("release_policy") or ReleasePolicy.AUTO_PASS.value

        def notify_member(message: str) -> str:
            """向负责该任务的成员发送友善、对事不对人、无任何人格评价的进度反馈。"""
            cleaned = message.strip()
            if not cleaned:
                return "忽略：反馈内容不能为空。"
            staged_calls.append({"tool": "notify_member", "message": cleaned})
            return "已暂存成员反馈，将在审计完成时发送。"

        def report_to_leader(message: str, needs_intervention: bool = False) -> str:
            """向组长汇报简明犀利的事实进度、卡点或第一层 Spec 调整建议。"""
            cleaned = message.strip()
            if not cleaned:
                return "忽略：汇报内容不能为空。"
            staged_calls.append(
                {
                    "tool": "report_to_leader",
                    "message": cleaned,
                    "needs_intervention": bool(needs_intervention),
                }
            )
            return "已暂存组长汇报，将在审计完成时写入。"

        def update_task_node_state(
            new_status: Literal[
                "in_progress", "needs_revision", "accepted", "evidence_received"
            ],
            progress_summary: str,
        ) -> str:
            """更新第二层执行状态 DAG 上该任务节点的状态并触发下游 Hook（受放行策略约束）。"""
            staged_calls.append(
                {
                    "tool": "update_task_node_state",
                    "new_status": new_status,
                    "progress_summary": progress_summary.strip(),
                }
            )
            if new_status == "accepted" and policy == ReleasePolicy.LEADER_GATE.value:
                return "已暂存状态更新：由于该节点设为 leader_gate，提交时将保持 evidence_received 并提醒组长终审。"
            return f"已暂存状态更新为 {new_status}，将在审计完成时原子提交。"

        outcome = self.llm.run_agent(
            system=self._system(native_tools=True),
            user=prompt,
            output_type=AuditAgentOutput,
            tools=[notify_member, report_to_leader, update_task_node_state],
            temperature=0.1,
            request_limit=10,
        )
        if not outcome.ok or outcome.value is None:
            self.repo.add_event(
                project_id=project["id"],
                event_type="audit.failed",
                actor="agent:audit-agent",
                payload={
                    "task_id": task["id"],
                    "artifact_id": artifact["id"],
                    "error_kind": outcome.error_kind,
                    "error_message": outcome.error_message[:300],
                    "discarded_staged_calls": len(staged_calls),
                },
            )
            return self._manual_fallback(
                project=project,
                task=task,
                artifact=artifact,
                reason=f"模型工具调用失败（{outcome.error_kind or 'unknown'}），未写入半成品操作，已转入人工审核台。",
            )

        payload = {
            "report": outcome.value.report,
            "reviews": [r.model_dump() for r in outcome.value.reviews],
            "tool_calls": staged_calls,
        }
        return self._execute_agent_payload(project, task, artifact, payload)

    def apply_manual_audit(
        self,
        *,
        project_id: str,
        task_id: str,
        action: ManualAuditAction,
    ) -> dict[str, Any]:
        """Execute equal-capability actions from the Manual Audit Web UI."""
        self.repo.require_project(project_id)
        task = self.repo.require_task(task_id)
        artifact = self.repo.latest_artifact(task_id)
        based_on_seq = self.repo.latest_event_seq(project_id)
        executed: list[dict[str, Any]] = []

        if action.notify_member_message.strip():
            self._tool_notify_member(
                project_id=project_id,
                task=task,
                message=action.notify_member_message.strip(),
                actor="human:manual-reviewer",
            )
            executed.append({"tool": "notify_member", "message": action.notify_member_message.strip()})

        if action.report_to_leader_message.strip():
            self._tool_report_to_leader(
                project_id=project_id,
                task=task,
                message=action.report_to_leader_message.strip(),
                needs_intervention=True,
                actor="human:manual-reviewer",
            )
            executed.append({"tool": "report_to_leader", "message": action.report_to_leader_message.strip()})

        if action.new_status:
            updated_status = self._tool_update_node_state(
                project_id=project_id,
                task=task,
                new_status=action.new_status,
                progress_summary=action.progress_summary,
                allow_leader_gate=True,
                actor="human:manual-reviewer",
            )
            executed.append({"tool": "update_task_node_state", "status": updated_status})

        latest_ev = self.repo.latest_evidence(task_id)
        if latest_ev and action.new_status:
            ev_state = (
                EvidenceState.ACCEPTED
                if action.new_status == TaskStatus.ACCEPTED.value
                else EvidenceState.REVISE_REQUESTED
                if action.new_status == TaskStatus.NEEDS_REVISION.value
                else EvidenceState.REVIEWED
            )
            self.repo.set_evidence_state(latest_ev["id"], ev_state.value)

        self.repo.update_task(
            task_id,
            projection_stale=0,
            projected_seq=based_on_seq,
        )
        self.repo.add_event(
            project_id=project_id,
            event_type="audit.projected",
            actor="human:manual-reviewer",
            payload={
                "task_id": task_id,
                "artifact_id": artifact["id"] if artifact else None,
                "based_on_seq": based_on_seq,
                "actions_taken": executed,
            },
        )
        return {
            "task": self.repo.require_task(task_id),
            "artifact": artifact,
            "actions_taken": executed,
        }

    # ------------------------------------------------------------ tool execution
    def _execute_agent_payload(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        payload: dict[str, Any],
    ) -> EvidenceResult:
        report = str(payload.get("report") or "").strip()
        reviews = [
            CriterionReview(
                criterion=str(item.get("criterion", "")).strip(),
                quote=str(item.get("quote", "")).strip(),
                comment=str(item.get("comment", "")).strip(),
            )
            for item in (payload.get("reviews") or [])
            if isinstance(item, dict) and item.get("criterion")
        ]
        tool_calls = payload.get("tool_calls") or []
        executed: list[dict[str, Any]] = []
        final_ev_state = EvidenceState.REVIEWED

        for call in tool_calls:
            if not isinstance(call, dict):
                continue
            tool = str(call.get("tool") or "").strip()
            if tool == "notify_member" and call.get("message"):
                msg = str(call["message"]).strip()
                self._tool_notify_member(
                    project_id=project["id"],
                    task=task,
                    message=msg,
                    actor="agent:audit-agent",
                )
                executed.append({"tool": "notify_member", "message": msg})
            elif tool == "report_to_leader" and call.get("message"):
                msg = str(call["message"]).strip()
                needs = bool(call.get("needs_intervention", False))
                self._tool_report_to_leader(
                    project_id=project["id"],
                    task=task,
                    message=msg,
                    needs_intervention=needs,
                    actor="agent:audit-agent",
                )
                executed.append({"tool": "report_to_leader", "message": msg, "needs_intervention": needs})
            elif tool == "update_task_node_state" and call.get("new_status"):
                requested = str(call["new_status"]).strip()
                summary = str(call.get("progress_summary") or "").strip()
                actual = self._tool_update_node_state(
                    project_id=project["id"],
                    task=task,
                    new_status=requested,
                    progress_summary=summary,
                    allow_leader_gate=False,
                    actor="agent:audit-agent",
                )
                executed.append({"tool": "update_task_node_state", "requested": requested, "actual": actual})
                if actual == TaskStatus.ACCEPTED.value:
                    final_ev_state = EvidenceState.ACCEPTED
                elif actual == TaskStatus.NEEDS_REVISION.value:
                    final_ev_state = EvidenceState.REVISE_REQUESTED

        first_line = next((line.strip("# ").strip() for line in report.splitlines() if line.strip()), "")
        summary = first_line[:160] or f"已完成 {artifact['filename']} 审计并同步执行状态。"
        return EvidenceResult(
            artifact_id=artifact["id"],
            task_id=task["id"],
            state=final_ev_state,
            summary=summary,
            report=report,
            reviews=reviews,
            actions_taken=executed,
            manual_review_required=False,
            model=self.settings.llm_model,
        )

    def _tool_notify_member(
        self, *, project_id: str, task: dict[str, Any], message: str, actor: str
    ) -> None:
        self.repo.add_event(
            project_id=project_id,
            event_type="audit.member_notified",
            actor=actor,
            payload={
                "task_id": task["id"],
                "owner_id": task.get("owner_id"),
                "message": message,
            },
        )

    def _tool_report_to_leader(
        self,
        *,
        project_id: str,
        task: dict[str, Any],
        message: str,
        needs_intervention: bool,
        actor: str,
    ) -> None:
        self.repo.add_event(
            project_id=project_id,
            event_type="audit.leader_reported",
            actor=actor,
            payload={
                "task_id": task["id"],
                "needs_intervention": needs_intervention,
                "message": message,
            },
        )

    def _tool_update_node_state(
        self,
        *,
        project_id: str,
        task: dict[str, Any],
        new_status: str,
        progress_summary: str,
        allow_leader_gate: bool,
        actor: str,
    ) -> str:
        policy = task.get("release_policy") or ReleasePolicy.AUTO_PASS.value
        actual = new_status
        if new_status == TaskStatus.ACCEPTED.value and policy == ReleasePolicy.LEADER_GATE.value and not allow_leader_gate:
            actual = TaskStatus.EVIDENCE_RECEIVED.value
            self._tool_report_to_leader(
                project_id=project_id,
                task=task,
                message=f"「{task['title']}」已通过 Agent 审计，但该节点设为组长终审（leader_gate），请组长签字放行。",
                needs_intervention=True,
                actor=actor,
            )

        valid_statuses = {s.value for s in TaskStatus}
        if actual not in valid_statuses:
            actual = TaskStatus.EVIDENCE_RECEIVED.value

        self.repo.update_task(task["id"], status=actual)
        self.repo.add_event(
            project_id=project_id,
            event_type="dag.node_state_updated",
            actor=actor,
            payload={
                "task_id": task["id"],
                "old_status": task.get("status"),
                "new_status": actual,
                "progress_summary": progress_summary,
            },
        )
        if self.hook_dispatcher is not None:
            self.hook_dispatcher(project_id, task["id"], progress_summary or f"状态更新为 {actual}")
        return actual

    def _manual_fallback(
        self,
        *,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        reason: str,
    ) -> EvidenceResult:
        self.repo.update_task(task["id"], status=TaskStatus.EVIDENCE_RECEIVED.value)
        return EvidenceResult(
            artifact_id=artifact["id"],
            task_id=task["id"],
            state=EvidenceState.MANUAL_REVIEW_REQUIRED,
            summary=f"已收到 {artifact['filename']}，等待人工审核：{reason}",
            report=f"### 待人工审核\n\n{reason}\n\n请在人工审核台中查看产物原文、向成员/组长发消息并更新节点状态。",
            reviews=[],
            actions_taken=[],
            manual_review_required=True,
            model="",
        )

    # ----------------------------------------------------------------- helpers
    def _system(self, *, native_tools: bool = False) -> str:
        phase = current_phase(self.settings)
        base = (
            "你是 TeamPlane 的 CI/CD 审计 Agent。你只能读取第一层 Spec（任务目标、验收约束、边契约）"
            "并通过工具更新第二层执行状态与通知，绝不能篡改第一层 Spec。\n"
            f"当前项目阶段：{phase.label}。\n"
            "行为准则：\n"
            "1. 成员经常提交阶段性半成品，请根据实质进度灵活调用工具："
            "可调用 notify_member 给出友善、对事不对人、无任何人格评价的反馈；\n"
            "2. 如需组长关注或遇到卡点/契约冲突，调用 report_to_leader 给出简明犀利的事实摘要；\n"
            "3. 调用 update_task_node_state 更新第二层节点状态（in_progress / needs_revision / accepted / evidence_received）；\n"
        )
        if native_tools:
            return base + "4. 完成必要的工具调用后，输出结构化审计报告与逐条原文引用。"
        return base + "4. 只输出合法 JSON。"

    def _build_prompt(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        content: str,
        note: str,
        manifest: dict[str, Any] | None,
    ) -> str:
        criteria = task.get("acceptance_criteria") or []
        upstream_ctx = task.get("upstream_context") or []
        return (
            f"项目：{project['title']}\n"
            f"任务：{task['title']}（放行策略：{task.get('release_policy', 'auto_pass')}）\n"
            f"任务描述：{task.get('description', '')}\n"
            f"验收约束：{criteria}\n"
            f"上游上下文快照：{upstream_ctx}\n"
            f"产物文件名：{artifact['filename']}（v{artifact.get('version', 1)}）\n"
            + (f"提取说明：{note}\n" if note else "")
            + f"产物内容：\n{content[:12000]}"
        )

    def _read_content(self, artifact: dict[str, Any]) -> tuple[str | None, str]:
        path_str = artifact.get("content_path")
        if not path_str:
            return None, "仅提交了外部 URI，无本地文件内容"
        file_path = resolve_artifact_path(self.settings.artifact_dir, path_str)
        if file_path is None:
            return None, "产物文件不存在或路径无效"
        return self.extractors.extract(file_path)
