from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agents.compiler import load_manifest
from app.agents.llm import LLMClient, LLMRuntimeError
from app.agents.registry import get_agent
from app.agents.policy import assert_safe_message
from app.config import Settings
from app.models import (
    CriterionReview,
    CriterionVerdict,
    EvidenceResult,
    EvidenceState,
    TaskStatus,
)
from app.services.llm_runtime import LLMCallOutcome
from app.phases import current_phase
from app.repository import Repository
from app.services.document_text import MAX_CHARS, OFFICE_FORMATS, extract
from app.services.review import latest_file, log, notice, set_status, task_row
from app.utils import dumps, iso, new_id


TEXT_SUFFIXES = {
    ".md", ".markdown", ".txt", ".rst", ".csv", ".json", ".yaml", ".yml",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".vue", ".go", ".java", ".c",
    ".cpp", ".h", ".sql", ".html", ".css", ".sh", ".toml", ".ini",
}

BINARY_FORMATS = {
    ".xlsx": "Excel 表格", ".xls": "Excel 表格", ".docx": "Word 文档",
    ".doc": "Word 文档", ".pptx": "幻灯片", ".pdf": "PDF",
    ".png": "图片", ".jpg": "图片", ".jpeg": "图片", ".zip": "压缩包",
}


class AuditAgentOutput(BaseModel):
    """What the tool-using audit agent must produce before anything is committed.

    The agent may call control-plane tools while it reads, but those calls are
    staged. Only a clean run with a validated output of this shape releases the
    staged actions, so an unstable endpoint can never leave a half-applied state.
    """

    report: str = ""
    recommendation: Literal["accept", "revise", "need_more_info"] = "need_more_info"
    reviews: list[CriterionReview] = Field(default_factory=list)


class EvidenceChecker:
    """Read an artifact and write a report about it.

    This used to be a rule engine that compared word counts, placeholder
    patterns and JSON field names. That approach broke on everything except
    code: a two-line chart caption is finished work, and a legitimate TODO list
    in a report was scored as an unfinished deliverable.

    Now the checker reads the artifact the way a careful reader would, writes a
    report that quotes what it is responding to, and recommends one of three
    next moves. The task release policy determines whether a fully supported
    positive report is eligible for automatic release.
    """

    def __init__(
        self,
        repository: Repository,
        artifact_dir: Path,
        llm: LLMClient,
        settings: Settings,
        hook_dispatcher: Any = None,
    ):
        self.repo = repository
        self.artifact_dir = artifact_dir
        self.llm = llm
        self.settings = settings
        # Layer 2 projection hook: called after a node's status actually moves so
        # downstream nodes receive the new snapshot and turn stale.
        self.hook_dispatcher = hook_dispatcher

    def recompute_stale_tasks(
        self, project_id: str, skip_task_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Write-time incremental recomputation: only re-read stale projections.

        A node is worth recomputing here when it already had a report that an
        upstream change invalidated. A node whose *own* artifact was just
        replaced has no report for the new version yet, and the next explicit
        audit pass is the right place to read it.
        """
        results: list[dict[str, Any]] = []
        for task in self.repo.list_tasks(project_id):
            if task["id"] == skip_task_id or not task.get("projection_stale"):
                continue
            if not self.repo.latest_evidence(task["id"]):
                continue
            results.extend(self.read_latest(project_id, task_id=task["id"]))
        return results

    # ------------------------------------------------------------------ public
    def read_latest(self, project_id: str, *, task_id=None, retry=False) -> list[dict[str, Any]]:
        project = self.repo.require_project(project_id)
        manifest = load_manifest(project)
        tasks = [self.repo.require_task(task_id)] if task_id else self.repo.list_tasks(project_id)
        results = []
        for task in tasks:
            artifact = self.repo.latest_artifact(task["id"])
            if not artifact:
                continue
            prior = self.repo.latest_evidence(task["id"])
            # projection_stale is the write-time invalidation flag: someone
            # upstream changed, so the previous report no longer describes the
            # state this node depends on and has to be recomputed.
            is_stale = bool(task.get("projection_stale"))
            if prior and not is_stale and (not retry or task["status"] in {"accepted", "needs_revision"}):
                results.append(prior)
                continue
            based_on_seq = self.repo.latest_event_seq(project_id)
            result = self.read_artifact(project, task, artifact, manifest)
            # The audit agent may legitimately move the node (dag.node_state_updated),
            # so the staleness guard compares against the state *after* our own run
            # instead of the row we started from.
            expected_updated_at = self.repo.require_task(task["id"])["updated_at"]
            with self.repo.database.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                current = task_row(conn, task["id"])
                newest = latest_file(conn, task["id"])
                if not newest or newest["id"] != artifact["id"] or current["updated_at"] != expected_updated_at:
                    continue
                last = conn.execute("""SELECT * FROM evidence_records WHERE artifact_id=? AND spec_revision=?
                    ORDER BY created_at DESC,rowid DESC LIMIT 1""", (artifact["id"], task["spec_revision"])).fetchone()
                if last and (not prior or last["id"] != prior["id"]):
                    results.append(Repository._decode(last))
                    continue
                record_id = new_id("evd")
                conn.execute("""INSERT INTO evidence_records(id,project_id,task_id,artifact_id,state,summary,
                    report,recommendation,model,reviews_json,spec_revision,actions_taken_json,
                    manual_review_required,review_reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (record_id,project_id,task["id"],artifact["id"],result.state.value,result.summary,result.report,
                     result.recommendation,result.model,dumps([r.model_dump(mode="json") for r in result.reviews]),
                     task["spec_revision"],dumps(result.actions_taken),
                     1 if result.manual_review_required else 0,result.review_reason,iso()))
                log(conn,project_id,"agent:evidence-checker","evidence.reported",{
                    "task_id": task["id"], "artifact_id": artifact["id"], "state": result.state.value,
                    "model": result.model, "recommendation": result.recommendation,
                    "manual_review_required": result.manual_review_required,
                    "review_reason": result.review_reason,
                    "actions_taken": result.actions_taken,
                    "unmet": [r.criterion for r in result.reviews if r.verdict == CriterionVerdict.NOT_MET]})
                if result.manual_review_required:
                    log(conn,project_id,"agent:evidence-checker","audit.manual_queue",{
                        "task_id": task["id"], "artifact_id": artifact["id"],
                        "reason": result.review_reason})
                # Clear (or keep) the staleness flag: a manual hand-off keeps the
                # node stale so it is picked up again once a person decides.
                if result.manual_review_required:
                    conn.execute(
                        "UPDATE tasks SET projection_stale=1, updated_at=? WHERE id=?",
                        (iso(), task["id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE tasks SET projection_stale=0, projected_seq=?, updated_at=? WHERE id=?",
                        (based_on_seq, iso(), task["id"]),
                    )
                next_status = None if result.manual_review_required else self._release_status(task, result)
                if next_status:
                    set_status(conn, current, next_status, "agent:evidence-checker", "按本任务的自动审读设置更新")
                if result.member_feedback or not next_status:
                    notice(conn,task,task["owner_id"],f"{artifact['filename']} v{artifact['version']} · {result.member_feedback or result.summary}")
                if result.leader_alert:
                    message = f"{task['manifest_key']} · {artifact['filename']} v{artifact['version']} · {result.leader_alert}"
                    for (leader,) in conn.execute("SELECT id FROM members WHERE project_id=? AND role='leader'", (project_id,)):
                        notice(conn,task,leader,message)
                    notice(conn,task,task["owner_id"],"已同步给组长的审读提醒：" + message)
                results.append(Repository._decode(conn.execute("SELECT * FROM evidence_records WHERE id=?",
                                                              (record_id,)).fetchone()))
        return results

    @staticmethod
    def _release_status(task, result):
        if task["release_policy"] != "auto_pass" or task["status"] != "evidence_received":
            return None
        criteria = task.get("acceptance_criteria") or []
        if not criteria or sorted(r.criterion for r in result.reviews) != sorted(criteria):
            return None
        if result.recommendation == "accept" and all(r.verdict == CriterionVerdict.MET and r.quote for r in result.reviews):
            return "accepted"
        if result.recommendation == "revise" and result.proposed_status == "needs_revision":
            if any(r.verdict == CriterionVerdict.NOT_MET and r.quote for r in result.reviews):
                return "needs_revision"
        if result.proposed_status == "in_progress" and result.recommendation == "need_more_info":
            if any(r.verdict == CriterionVerdict.PARTIAL and r.quote for r in result.reviews):
                return "in_progress"
        return None

    def read_artifact(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        manifest=None,
    ) -> EvidenceResult:
        content, unreadable_reason = self._read_content(artifact)
        if content is None:
            return self._manual_fallback(
                project=project,
                task=task,
                artifact=artifact,
                reason=f"内容暂无法由模型直接读取：{unreadable_reason}",
            )
        if not self.llm.enabled:
            return self._manual_fallback(
                project=project,
                task=task,
                artifact=artifact,
                reason="当前未配置可用模型，已转入人工审核台。",
            )

        prompt = self._build_prompt(project, task, artifact, content, unreadable_reason, manifest)
        if self.llm.supports_native_tools:
            return self._audit_with_pydantic_ai(project, task, artifact, prompt, content, unreadable_reason)

        # The endpoint cannot call tools: ask for one flat JSON answer, then run
        # the very same dispatch path so both modes leave identical state behind.
        outcome = self.llm.json_result(
            system=self._system(project),
            user=prompt,
            schema_hint={
                "report": "string，多段自然语言报告，引用产物原文",
                "recommendation": "accept | revise | need_more_info",
                "tool_calls": [{"tool":"notify_member | report_to_leader | update_task_node_state",
                                "message":"只写与该作品有关的提醒", "needs_intervention":"boolean，明确影响下游才为 true",
                                "new_status":"in_progress | needs_revision | accepted | evidence_received",
                                "progress_summary":"string，更新状态时的一句话说明"}],
                "reviews": [
                    {
                        "criterion": "string，照抄验收项",
                        "verdict": "met | partial | not_met | unclear | not_applicable",
                        "quote": "string，产物中的原文片段",
                        "comment": "string，为什么这样读",
                    }
                ],
            },
        )
        if not outcome.ok or not isinstance(outcome.value, dict) or not outcome.value:
            self.repo.add_event(
                project_id=project["id"],
                event_type="audit.failed",
                actor="agent:evidence-checker",
                payload={
                    "task_id": task["id"],
                    "artifact_id": artifact["id"],
                    "error_kind": outcome.error_kind or "not_configured",
                    "error_message": (outcome.error_message or "模型没有返回可解析的 JSON")[:300],
                },
            )
            return self._manual_fallback(
                project=project,
                task=task,
                artifact=artifact,
                reason=f"模型调用失败（{outcome.error_kind or 'unknown'}），已保留待审状态并转入人工审核台。",
            )
        return self._execute_agent_payload(
            project, task, artifact, outcome.value, content=content, unreadable_reason=unreadable_reason
        )

    # ----------------------------------------------------------------- helpers
    def _system(self, project, *, native_tools: bool = False) -> str:
        phase = current_phase(self.settings, project)
        guidance = (
            "\n\n## 本次可用工具\n"
            "你可以调用 notify_member（私下提醒作者）、report_to_leader（向组长汇报，"
            "明确影响下游才把 needs_intervention 设为 true）、update_task_node_state"
            "（更新节点执行状态）。工具调用会先被暂存，只有你在最后给出结构化审读结论后"
            "才会真正生效；不要为了调用工具而调用，也不要在没有依据时改动节点状态。"
            if native_tools
            else ""
        )
        return f"{get_agent('checker').system}\n\n{phase.briefing()}{guidance}"

    def _build_prompt(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        content: str,
        note: str,
        manifest,
    ) -> str:
        criteria = task.get("acceptance_criteria") or []
        contracts = []
        if manifest and task.get("output_contract_id"):
            contract = next(
                (item for item in manifest.contracts if item.id == task["output_contract_id"]),
                None,
            )
            if contract:
                contracts.append(
                    f"- 契约 {contract.id}（{contract.name}）：下游需要字段 "
                    f"{', '.join(contract.required_fields) or '未指定'}，格式 {contract.format}"
                )

        upstream = []
        for key in task.get("dependencies") or []:
            dependency = self.repo.task_by_manifest_key(project["id"], key)
            if dependency:
                upstream_file = self.repo.latest_artifact(dependency["id"])
                version = f" v{upstream_file['version']}" if upstream_file else ""
                upstream.append(f"{key} {dependency['title']} ({dependency['status']}{version})")
        excerpt = content[:MAX_CHARS]
        truncated = len(content) > MAX_CHARS

        return (
            f"## 任务\n{task['title']}\n{task.get('description', '')}\n\n"
            f"## 验收项（逐条回应，不要合并）\n"
            + ("\n".join(f"{index + 1}. {item}" for index, item in enumerate(criteria)) or "（未声明）")
            + "\n\n"
            + ("## 上下游契约\n" + "\n".join(contracts) + "\n\n" if contracts else "")
            + (f"## 上游任务\n{', '.join(upstream)}\n\n" if upstream else "")
            + f"## 产物\n文件名：{artifact['filename']}（类型 {artifact['kind']}）\n"
            + (f"读取说明：{note}\n" if note else "")
            + f"\n```\n{excerpt}\n```\n"
            + (f"\n（内容较长，只截取了前 {MAX_CHARS} 字；请说明你的判断可能受此限制。）\n" if truncated else "")
            + "\n## 输出要求\n"
            "- report：写给这位成员看的报告。先说这份产物现在能支撑什么，再说缺什么。"
            "数据样例无法证明代码没有空实现。与当前产物类型无关的验收项请用 not_applicable 并说明原因。"
            "字段名须精确匹配，单位未知时请作者核实。给作者和接收人各一个可执行动作。"
            "引用原文说明你依据的是哪一段，不要只给结论。\n"
            "- recommendation：accept（可以进入人工确认）/ revise（建议再改一版）/ "
            "need_more_info（信息不足，需要作者补充说明）。\n"
            "- reviews：每条验收项一条，verdict 只能是 met/partial/not_met/unclear/not_applicable，"
            "quote 必须是产物里真实存在的原文，找不到就留空并在 comment 里说明。\n"
            "- 不要评价成员本人，不要猜测他投入了多少时间。"
            "没有找到某条证据，只说“这份产物里没有看到”，不要说“没做”。\n"
        )

    # ---------------------------------------------------------- agent dispatch
    @staticmethod
    def _parse_reviews(raw_reviews: Any) -> list[CriterionReview]:
        reviews: list[CriterionReview] = []
        for item in raw_reviews if isinstance(raw_reviews, list) else []:
            if not isinstance(item, dict) or not item.get("criterion"):
                continue
            verdict_raw = str(item.get("verdict", "unclear")).lower()
            verdict = (
                CriterionVerdict(verdict_raw)
                if verdict_raw in set(CriterionVerdict)
                else CriterionVerdict.UNCLEAR
            )
            reviews.append(
                CriterionReview(
                    criterion=str(item["criterion"])[:300],
                    verdict=verdict,
                    quote=str(item.get("quote", ""))[:500],
                    comment=str(item.get("comment", ""))[:800],
                )
            )
        return reviews

    def _audit_with_pydantic_ai(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        prompt: str,
        content: str,
        unreadable_reason: str,
    ) -> EvidenceResult:
        """Let the model read the artifact and, if it wants, act on the control plane.

        Every tool call is staged first and released only after a clean run that
        produced a validated AuditAgentOutput. A dropped connection therefore
        leaves the board exactly as it was, instead of half-reviewed.
        """
        staged: list[dict[str, Any]] = []
        policy = task.get("release_policy") or "leader_gate"

        def notify_member(message: str) -> str:
            """给这份作品的作者发一条只与本作品有关的私下提醒。message 为空则忽略。"""
            cleaned = str(message or "").strip()[:1000]
            if not cleaned:
                return "忽略：提醒内容不能为空。"
            staged.append({"tool": "notify_member", "message": cleaned})
            return "已暂存给作者的提醒，将在审计完成时一并发出。"

        def report_to_leader(message: str, needs_intervention: bool = False) -> str:
            """向组长汇报需要他决定或知情的事。明确影响下游时才把 needs_intervention 设为 true。"""
            cleaned = str(message or "").strip()[:1000]
            if not cleaned:
                return "忽略：汇报内容不能为空。"
            staged.append(
                {"tool": "report_to_leader", "message": cleaned,
                 "needs_intervention": bool(needs_intervention)}
            )
            return "已暂存给组长的汇报，将在审计完成时一并发出。"

        def update_task_node_state(
            new_status: Literal["in_progress", "needs_revision", "accepted", "evidence_received"],
            progress_summary: str = "",
        ) -> str:
            """更新该节点的执行状态。accepted 只代表证据充分，是否放行仍由放行策略决定。"""
            staged.append(
                {"tool": "update_task_node_state", "new_status": new_status,
                 "progress_summary": str(progress_summary or "").strip()[:500]}
            )
            if new_status == "accepted" and policy == "leader_gate":
                return "已暂存状态更新：该节点设为组长终审（leader_gate），提交时将保持待验收状态并提醒组长签字。"
            return "已暂存节点状态更新，将在审计完成时生效。"

        try:
            run = self.llm.run_agent(
                system=self._system(project, native_tools=True),
                user=prompt,
                output_type=AuditAgentOutput,
                tools=[notify_member, report_to_leader, update_task_node_state],
                temperature=get_agent("checker").temperature,
                request_limit=get_agent("checker").request_limit,
            )
            output = getattr(run, "output", None)
            if not isinstance(output, AuditAgentOutput):
                raise LLMRuntimeError("parse_error", "模型没有返回可用的审计结论")
        except LLMRuntimeError as exc:
            self._log_audit_failure(project, task, artifact, exc.kind, exc.message, len(staged))
            return self._manual_fallback(
                project=project,
                task=task,
                artifact=artifact,
                reason=f"模型工具调用失败（{exc.kind or 'unknown'}），未写入半成品操作，已转入人工审核台。",
            )
        except Exception as exc:  # endpoint died mid-run, tool schema rejected, etc.
            self._log_audit_failure(
                project, task, artifact, type(exc).__name__, str(exc), len(staged)
            )
            return self._manual_fallback(
                project=project,
                task=task,
                artifact=artifact,
                reason="模型在工具调用过程中中断，未写入半成品操作，已转入人工审核台。",
            )

        payload = {
            "report": output.report,
            "recommendation": output.recommendation,
            "reviews": [review.model_dump(mode="json") for review in output.reviews],
            "tool_calls": staged,
        }
        return self._execute_agent_payload(
            project, task, artifact, payload, content=content, unreadable_reason=unreadable_reason
        )

    def _execute_agent_payload(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        payload: dict[str, Any],
        *,
        content: str | None = None,
        unreadable_reason: str = "",
    ) -> EvidenceResult:
        """Turn an audit payload into a result, dispatching the staged actions for real."""
        report = str(payload.get("report") or "").strip()
        recommendation = str(payload.get("recommendation") or "").lower()
        if recommendation not in {"accept", "revise", "need_more_info"}:
            recommendation = "need_more_info"
        reviews = self._parse_reviews(payload.get("reviews"))

        # A quote the reader cannot find in the artifact is not evidence.
        if content is not None:
            for review in reviews:
                if review.quote and review.quote not in content[:MAX_CHARS]:
                    review.quote = ""
        degraded = bool(unreadable_reason) or (content is not None and len(content) > MAX_CHARS)

        executed: list[dict[str, Any]] = []
        actual = str(task["status"])
        calls = payload.get("tool_calls")
        for call in (calls if isinstance(calls, list) else [])[:6]:
            if not isinstance(call, dict):
                continue
            tool = call.get("tool")
            if tool == "update_task_node_state":
                new_status = str(call.get("new_status") or "").strip()
                if degraded and new_status in {"accepted", "needs_revision"}:
                    executed.append(
                        {"tool": "update_task_node_state", "status": actual,
                         "skipped": "内容被截断或无法完整读取，只保留待审状态"}
                    )
                    continue
                actual = self._tool_update_node_state(
                    project_id=project["id"],
                    task=task,
                    new_status=new_status,
                    progress_summary=str(call.get("progress_summary") or "").strip(),
                    actor="agent:evidence-checker",
                )
                executed.append({"tool": "update_task_node_state", "status": actual})
                continue
            message = str(call.get("message") or "").strip()[:1000]
            if not message:
                continue
            try:
                assert_safe_message(message)
            except ValueError:
                continue
            if tool == "notify_member":
                self._tool_notify_member(
                    project_id=project["id"], task=task, message=message,
                    actor="agent:evidence-checker",
                )
                executed.append({"tool": "notify_member", "message": message})
            elif tool == "report_to_leader" and call.get("needs_intervention") is True:
                self._tool_report_to_leader(
                    project_id=project["id"], task=task, message=message,
                    needs_intervention=True, actor="agent:evidence-checker",
                )
                executed.append({"tool": "report_to_leader", "message": message})

        if degraded and recommendation == "accept":
            recommendation = "need_more_info"

        state = EvidenceState.REVIEWED
        if actual == TaskStatus.ACCEPTED.value:
            state = EvidenceState.ACCEPTED
        elif actual == TaskStatus.NEEDS_REVISION.value:
            state = EvidenceState.REVISE_REQUESTED
        if not report:
            report = "模型没有写出报告正文；请人工判断这份产物。"
        first_line = next((line.strip("# ").strip() for line in report.splitlines() if line.strip()), "")
        summary = first_line[:160] or f"已完成 {artifact['filename']} 审计并同步执行状态。"
        return EvidenceResult(
            artifact_id=artifact["id"],
            task_id=task["id"],
            state=state,
            summary=self._summarize(report, recommendation, len(reviews)) if reviews else summary,
            report=report,
            recommendation=recommendation,
            reviews=reviews,
            actions_taken=executed,
            manual_review_required=False,
            model=self.settings.llm_model,
        )

    def _tool_notify_member(self, *, project_id: str, task: dict[str, Any], message: str, actor: str):
        self.repo.add_event(
            project_id=project_id,
            event_type="audit.member_notified",
            actor=actor,
            payload={"task_id": task["id"], "owner_id": task.get("owner_id"), "message": message},
        )
        if task.get("owner_id"):
            with self.repo.database.connect() as conn:
                notice(conn, task, task["owner_id"], message)

    def _tool_report_to_leader(
        self, *, project_id: str, task: dict[str, Any], message: str,
        needs_intervention: bool, actor: str,
    ):
        self.repo.add_event(
            project_id=project_id,
            event_type="audit.leader_reported",
            actor=actor,
            payload={"task_id": task["id"], "needs_intervention": needs_intervention, "message": message},
        )
        with self.repo.database.connect() as conn:
            leaders = [row[0] for row in conn.execute(
                "SELECT id FROM members WHERE project_id=? AND role='leader'", (project_id,))]
            for leader in leaders:
                notice(conn, task, leader, message)
            if task.get("owner_id"):
                notice(conn, task, task["owner_id"], "已同步给组长的审读提醒：" + message)

    def _tool_update_node_state(
        self, *, project_id: str, task: dict[str, Any], new_status: str,
        progress_summary: str, actor: str,
    ) -> str:
        allowed = {"in_progress", "needs_revision", "accepted", "evidence_received"}
        actual = new_status if new_status in allowed else TaskStatus.EVIDENCE_RECEIVED.value
        policy = task.get("release_policy") or "leader_gate"
        if actual == TaskStatus.ACCEPTED.value and policy == "leader_gate":
            actual = TaskStatus.EVIDENCE_RECEIVED.value
            self._tool_report_to_leader(
                project_id=project_id,
                task=task,
                message=f"「{task['title']}」已通过 Agent 审读，但该节点设为组长终审（leader_gate），请组长签字放行。",
                needs_intervention=True,
                actor=actor,
            )
        old_status = str(task.get("status") or "")
        if actual != old_status:
            self.repo.update_task(task["id"], status=actual)
        self.repo.add_event(
            project_id=project_id,
            event_type="dag.node_state_updated",
            actor=actor,
            payload={
                "task_id": task["id"],
                "old_status": old_status,
                "new_status": actual,
                "progress_summary": progress_summary,
            },
        )
        if self.hook_dispatcher is not None:
            self.hook_dispatcher(
                project_id, task["id"], progress_summary or f"状态更新为 {actual}"
            )
        return actual

    def _manual_fallback(
        self, *, project: dict[str, Any], task: dict[str, Any],
        artifact: dict[str, Any], reason: str,
    ) -> EvidenceResult:
        """Hand the artifact to a person, with the same context the agent would have had.

        The task status is left untouched: an artifact already puts the task at
        evidence_received, and the manual queue is derived from this state.
        """
        return EvidenceResult(
            artifact_id=artifact["id"],
            task_id=task["id"],
            state=EvidenceState.MANUAL_REVIEW_REQUIRED,
            summary=f"已收到 {artifact['filename']}，等待人工审核：{reason}",
            report=(
                f"### 待人工审核\n\n{reason}\n\n"
                "请在人工审核台中查看产物原文、向成员/组长发消息并更新节点状态。"
            ),
            recommendation="need_more_info",
            reviews=[],
            actions_taken=[],
            manual_review_required=True,
            review_reason=reason,
            model="",
        )

    def _log_audit_failure(self, project, task, artifact, kind, message, staged_count):
        self.repo.add_event(
            project_id=project["id"],
            event_type="audit.failed",
            actor="agent:evidence-checker",
            payload={
                "task_id": task["id"],
                "artifact_id": artifact["id"],
                "error_kind": kind or "unknown",
                "error_message": (message or "")[:300],
                "discarded_staged_calls": staged_count,
            },
        )

    @staticmethod
    def _summarize(report: str, recommendation: str, review_count: int) -> str:
        head = " ".join(report.replace("\n", " ").split())
        head = head[:110] + ("…" if len(head) > 110 else "")
        label = {
            "accept": "建议确认",
            "revise": "建议再改一版",
            "need_more_info": "需要补充信息",
        }.get(recommendation, recommendation)
        return f"[{label} · {review_count} 条意见] {head}"

    def _read_content(self, artifact: dict[str, Any]) -> tuple[str | None, str]:
        """Return (text, note). ``text`` is None when the model cannot read it."""
        path = artifact.get("content_path")
        if not path:
            uri = artifact.get("external_uri")
            return None, f"这是一个外部链接（{uri}），模型无法访问链接里的内容"

        file_path = Path(path)
        if not file_path.exists():
            return None, "登记的文件已经不在服务器上"

        suffix = Path(artifact["filename"]).suffix.lower()
        if suffix in OFFICE_FORMATS:
            return extract(file_path, suffix)
        if suffix in BINARY_FORMATS:
            return None, (
                f"这是{BINARY_FORMATS[suffix]}（{suffix}），请人工查看此类文件；"
                "需要导出为文本或补充一段文字说明"
            )
        if suffix and suffix not in TEXT_SUFFIXES:
            return None, f"未知的二进制格式（{suffix}），无法按文本读取"

        try:
            with file_path.open(encoding="utf-8-sig", errors="replace") as handle:
                text = handle.read(MAX_CHARS + 1)
        except OSError as exc:
            return None, f"读取失败：{exc}"

        if not text.strip():
            return None, "文件是空的"
        return text, ""


def describe_reviews(reviews: list[dict[str, Any]]) -> str:
    """Render stored reviews as a short text block for the delivery package."""
    if not reviews:
        return "（无逐条意见）"
    lines = []
    for item in reviews:
        lines.append(
            f"- [{item.get('verdict', 'unclear')}] {item.get('criterion', '')}\n"
            f"  {item.get('comment', '')}"
            + (f"\n  引用：{item['quote'][:160]}" if item.get("quote") else "")
        )
    return "\n".join(lines)


def load_reviews(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Reviews are stored as JSON text; tolerate old rows that only have checks."""
    raw = evidence.get("reviews")
    if isinstance(raw, list):
        return raw
    try:
        return json.loads(evidence.get("reviews_json") or "[]")
    except json.JSONDecodeError:
        return []