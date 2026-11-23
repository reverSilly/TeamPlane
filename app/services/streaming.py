"""Server-sent events for long model answers.

Why a separate service instead of streaming inside the route: the interesting
work is the same work the blocking path already does -- validate the question,
resolve idempotent replays, assemble facts, pick a system prompt, then either
persist a turn or say honestly that no model is configured. Only the middle
step differs. Keeping that shape means the streaming answer and the blocking
answer can never disagree about the facts.

Two invariants this module enforces:

* an interrupted run persists nothing (finish_stream_run with status "error" and
  no chat turn), so a dropped connection cannot leave a half-written answer
  that the next replay returns as if it were complete;
* every frame is also appended to stream_runs.events_json, so a client that
  reloads the page can recover what it missed instead of re-asking the model.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from app.agents.llm import LLMClient
from app.agents.registry import GRADER_SYSTEM, WORKSPACE_ASSISTANT_SYSTEM
from app.services.agent_tools import build_read_tools
from app.services.context_budget import estimate_tokens, truncate_to_tokens
from app.services.copilot import CopilotService
from app.services.dashboard import DashboardService

logger = logging.getLogger(__name__)

# Frames are plain JSON payloads so the browser parser stays small.
TERMINAL_TYPES = {"done", "error"}


def sse(payload: dict[str, Any]) -> str:
    """One SSE frame. ensure_ascii=False keeps Chinese readable in devtools."""
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


class StreamingService:
    """Turns model streams into persisted, resumable SSE runs."""

    def __init__(
        self,
        copilot: CopilotService,
        dashboard: DashboardService,
        llm: LLMClient,
    ):
        self.copilot = copilot
        self.dashboard = dashboard
        self.llm = llm

    # ------------------------------------------------------------- copilot
    async def copilot_stream(
        self,
        *,
        project_id: str,
        role: str,
        message: str,
        request_id: str | None = None,
        member_id: str | None = None,
        show_thinking: bool | None = None,
        deep: bool = False,
        use: dict[str, Any] | None = None,
        uploads: list[str] | None = None,
    ) -> AsyncIterator[str]:
        """Stream one leader/member copilot answer."""
        if role == "member" and not member_id:
            raise ValueError("成员对话需要 member_id")
        if role == "member":
            facts, fallback, owner = self.copilot.member_context(project_id, member_id or "", message)
        else:
            facts, fallback, owner = self.copilot.leader_context(project_id, message)

        prepared = self.copilot.prepare_answer(
            project_id, owner, message, facts, fallback, request_id=request_id, use=use,
            uploads=uploads,
        )
        if prepared["saved"] is not None:
            saved = prepared["saved"]
            # A replay still sends a start frame so the browser can render the
            # answer with the same code path as a live one.
            yield sse(
                {
                    "type": "start",
                    "run_id": "",
                    "mode": saved.get("mode", "manual"),
                    "context": {"estimated_tokens": 0, "budget": 0, "dropped": [], "summarised": False},
                    "replayed": True,
                }
            )
            yield sse({"type": "text", "delta": saved.get("reply", "")})
            yield sse(
                {
                    "type": "done",
                    "mode": saved.get("mode", "manual"),
                    "turn_id": saved.get("turn_id"),
                    "sources": saved.get("sources") or [],
                    "replayed": True,
                }
            )
            return

        prompt, report = self.copilot.build_prompt(prepared)
        # The chat copilot may act, not just advise: when the model can really
        # call tools, hand it the same toolset the blocking endpoint uses. The
        # toolbox records the actual outcome with the stream run ID.
        use_tools = self.copilot.tools_available()
        system = self.copilot.system_for(role, tools=use_tools)
        tools = (
            (lambda run_id: self.copilot.build_tools(project_id, owner, role=role, run_id=run_id))
            if use_tools
            else None
        )
        async for frame in self._run(
            project_id=project_id,
            owner=owner,
            kind=role + "_copilot",
            system=system,
            prompt=prompt,
            prepared=prepared,
            context_report=report,
            request={"message": message, "request_id": request_id, "role": role, "deep": deep},
            show_thinking=show_thinking,
            deep=deep,
            tool_factory=tools,
        ):
            yield frame

    # ----------------------------------------------------------- workspace
    async def workspace_assist_stream(
        self,
        *,
        project_id: str,
        member_id: str,
        instruction: str,
        task_id: str | None = None,
    ) -> AsyncIterator[str]:
        """Draft something for a member inside their workbench (text, checklists)."""
        instruction = (instruction or "").strip()
        if not 1 <= len(instruction) <= 6000:
            raise ValueError("请输入 1 至 6000 个字符")
        data = self.dashboard.member(project_id, member_id)
        tasks = data["tasks"]
        task = next((t for t in tasks if t["id"] == task_id), None) if task_id else (tasks[0] if tasks else None)
        if task is None:
            raise ValueError("这个项目里还没有分配给你的任务")
        facts = {
            "member": data["member"]["name"],
            "task": {
                "title": task["title"],
                "description": task["description"],
                "status": task["status"],
                "due_at": task["due_at"],
                "acceptance_criteria": task["acceptance_criteria"],
                "upstream": task["upstream"],
                "latest_evidence": task["latest_evidence"],
            },
            "请求": instruction,
        }
        body = json.dumps(facts, ensure_ascii=False, indent=1)
        budget = self.copilot.context_budget
        if estimate_tokens(body) > budget:
            body = truncate_to_tokens(body, budget)
        # The workbench writer may read the task, its upstreams and its artifacts
        # before drafting. It still cannot submit anything: the draft goes back to
        # the member and the member decides what to upload.
        use_tools = self.copilot.tools_available()
        async for frame in self._run(
            project_id=project_id,
            owner=member_id,
            kind="workspace_assist",
            system=WORKSPACE_ASSISTANT_SYSTEM,
            prompt=body,
            prepared=None,
            context_report={"budget": budget, "estimated_tokens": estimate_tokens(body)},
            request={"instruction": instruction, "task_id": task["id"]},
            persist=False,
            tool_factory=(lambda run_id: build_read_tools(self.dashboard.repo, project=project_id, run_id=run_id)) if use_tools else None,
        ):
            yield frame

    # --------------------------------------------------------------- grading
    async def grade_stream(
        self,
        *,
        assignment_id: str,
        submission_id: str,
        member_version: bool = True,
    ) -> AsyncIterator[str]:
        """Draft a grading opinion. Reference only -- it never becomes a score.

        The teacher version may cite the answer key; the student version
        (member_version=True) must not leak it, so the key is only inserted for
        the teacher prompt.
        """
        repo = self.dashboard.repo
        assignment = repo.require_assignment(assignment_id)
        submission = repo.require_submission(submission_id)
        if submission["assignment_id"] != assignment_id:
            raise ValueError("这份提交不属于该作业")
        project_id = assignment["project_id"]
        body = submission.get("body") or ""
        artifact_text = ""
        if submission.get("artifact_id"):
            artifact = repo.require_artifact(submission["artifact_id"])
            artifact_text = artifact.get("content") or ""
            if not artifact_text and artifact.get("content_path"):
                try:
                    artifact_text = Path(artifact["content_path"]).read_text("utf-8", errors="ignore")
                except OSError:
                    artifact_text = ""
        answer_key = json.loads(assignment.get("answer_key_json") or "{}")
        rubric = json.loads(assignment.get("rubric_json") or "[]")
        facts = {
            "作业标题": assignment["title"],
            "作业说明": assignment["description"],
            "评分细则": rubric,
            "学生提交": (body or artifact_text)[:12000] or "（学生还没有提交正文）",
            "面向对象": "学生本人（不要包含参考答案）" if member_version else "教师（可以引用参考答案）",
        }
        if not member_version and answer_key:
            facts["参考答案"] = answer_key

        prompt = json.dumps(facts, ensure_ascii=False, indent=1)
        budget = self.copilot.context_budget
        if estimate_tokens(prompt) > budget:
            prompt = truncate_to_tokens(prompt, budget)

        member_id = submission["member_id"]

        def persist(answer: str) -> dict[str, Any]:
            record = repo.add_grading(
                project_id=project_id,
                assignment_id=assignment_id,
                submission_id=submission_id,
                report=answer,
                model=self.llm.model_name,
                state="draft",
            )
            repo.add_event(
                project_id,
                "grader",
                "grading.drafted",
                {
                    "grading_id": record["id"],
                    "assignment_id": assignment_id,
                    "submission_id": submission_id,
                    "reference_only": True,
                },
            )
            return {"grading_id": record["id"], "reference_only": True}

        async for frame in self._run(
            project_id=project_id,
            owner=member_id,
            kind="grader",
            system=GRADER_SYSTEM,
            prompt=prompt,
            prepared=None,
            context_report={"budget": budget, "estimated_tokens": estimate_tokens(prompt)},
            request={
                "assignment_id": assignment_id,
                "submission_id": submission_id,
                "member_version": member_version,
            },
            persist=False,
            finalizer=persist,
        ):
            yield frame

    # ---------------------------------------------------------------- core
    async def _run(
        self,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Runs _pump and closes the ledger even when the browser walks away.

        A dropped connection raises GeneratorExit at whichever yield we were
        parked on, which would otherwise leave stream_runs.status stuck at
        "running" forever and let a reloading client believe a live answer is
        still coming. The frames produced so far are still kept as the audit
        trail, but the run is closed as an error.
        """
        state: dict[str, Any] = {}
        try:
            async for chunk in self._pump(state=state, **kwargs):
                yield chunk
        finally:
            run_id = state.get("run_id")
            if run_id:
                self._close_abandoned_run(run_id)

    def _close_abandoned_run(self, run_id: str) -> None:
        repo = self.dashboard.repo
        try:
            current = repo.require_stream_run(run_id)
        except KeyError:
            return
        if current.get("status") != "running":
            return
        repo.finish_stream_run(run_id, reply="", status="error", error="client_disconnected")

    # ---------------------------------------------------------------- core
    async def _pump(
        self,
        *,
        state: dict[str, Any],
        project_id: str,
        owner: str | None,
        kind: str,
        system: str,
        prompt: str,
        prepared: dict[str, Any] | None,
        context_report: dict[str, Any],
        request: dict[str, Any],
        persist: bool = True,
        show_thinking: bool | None = None,
        deep: bool = False,
        finalizer: Callable[[str], dict[str, Any]] | None = None,
        tool_factory: Callable[[str], list[Any]] | None = None,
    ) -> AsyncIterator[str]:
        repo = self.dashboard.repo
        run = repo.create_stream_run(project_id=project_id, owner=owner or "", kind=kind, request=request)
        run_id = run["id"]
        state["run_id"] = run_id
        emitted: list[dict[str, Any]] = []
        text_parts: list[str] = []

        def frame(payload: dict[str, Any]) -> str:
            emitted.append(payload)
            return sse(payload)

        yield frame(
            {
                "type": "start",
                "run_id": run_id,
                "mode": "llm" if self.llm.enabled else "manual",
                "context": {
                    "estimated_tokens": context_report.get("estimated_tokens"),
                    "budget": context_report.get("budget"),
                    "dropped": context_report.get("dropped", []),
                    "summarised": context_report.get("summarised", False),
                    # 这段对话记住了多少轮、更早的轮次有没有压成摘要。
                    "memory": (prepared or {}).get("memory") or {},
                },
            }
        )

        if not self.llm.enabled:
            # No model: hand over the honest manual answer, in one frame, and
            # mark the run done. The UI shows it as 人工模式 rather than
            # pretending a model produced it.
            if prepared is not None:
                manual = self.copilot.finish(project_id, owner, prepared, None, [], "manual")
            else:
                manual = {
                    "reply": "当前未配置可用模型。请在项目看板中查看任务与产物，或配置模型后重试。",
                    "mode": "manual",
                    "sources": [],
                    "turn_id": None,
                }
            yield frame({"type": "text", "delta": manual["reply"]})
            done = {
                "type": "done",
                "run_id": run_id,
                "mode": "manual",
                "turn_id": manual.get("turn_id"),
                "sources": manual.get("sources") or [],
            }
            repo.append_stream_events(run_id, emitted + [done])
            repo.finish_stream_run(run_id, reply=manual["reply"], status="done")
            yield sse(done)
            return

        error: dict[str, Any] | None = None
        try:
            # Thinking and model choice are per-question here, not
            # deployment-wide: a quick "what should I do now" does not need
            # the reasoning model, and a demo may want to hide the pane.
            want_thinking = (
                bool(getattr(self.llm.settings, "llm_show_reasoning", True))
                if show_thinking is None
                else bool(show_thinking)
            )
            stream = self.llm.stream(
                system=system,
                user=prompt,
                output_type=str,
                tools=tool_factory(run_id) if tool_factory else None,
                temperature=0.3,
                request_limit=8,
                model_name=self.llm.settings.reasoning_model if deep else None,
                show_thinking=want_thinking,
            )
            async for event in stream:
                kind_name = getattr(event, "type", "")
                if kind_name == "thinking":
                    # The runtime already drops thinking parts when asked to,
                    # but a provider can still emit them; the promise made to
                    # the user is that the pane stays empty, so filter here too.
                    if event.text and want_thinking:
                        yield frame({"type": "thinking", "delta": event.text})
                elif kind_name == "text":
                    if event.text:
                        text_parts.append(event.text)
                        yield frame({"type": "text", "delta": event.text})
                elif kind_name == "tool_call":
                    yield frame({"type": "tool_call", "name": event.name, "args": event.args})
                elif kind_name == "tool_result":
                    yield frame({"type": "tool_result", "name": event.name, "preview": event.text})
                    if (event.data or {}).get("retry"):
                        repo.add_tool_invocation(project_id=project_id, run_id=run_id,
                                                 tool_name=event.name or "tool",
                                                 result={"preview": event.text}, ok=False)
                elif kind_name == "tool_args":
                    if event.args:
                        yield frame({"type": "tool_args", "delta": event.args})
                elif kind_name == "error":
                    error = {
                        "type": "error",
                        "kind": (event.data or {}).get("kind") if isinstance(event.data, dict) else "unknown",
                        "message": event.text or "模型调用失败",
                    }
                elif kind_name == "final":
                    if not text_parts and isinstance(event.data, str):
                        text_parts.append(event.data)
        except Exception as exc:  # noqa: BLE001 - the stream must always terminate cleanly
            logger.warning("stream run %s failed: %s", run_id, exc)
            error = {"type": "error", "kind": "stream_failed", "message": str(exc)[:400]}

        if error is not None:
            # Nothing is persisted on failure: no chat turn, no partial reply.
            yield frame(error)
            repo.append_stream_events(run_id, emitted)
            repo.finish_stream_run(run_id, reply="", status="error", error=error["message"])
            return

        answer = "".join(text_parts).strip()
        if not answer:
            yield frame({"type": "error", "kind": "empty_output", "message": "模型没有返回内容"})
            repo.append_stream_events(run_id, emitted)
            repo.finish_stream_run(run_id, reply="", status="error", error="empty_output")
            return

        turn_id: str | None = None
        sources: list[dict[str, Any]] = []
        if persist and prepared is not None:
            question = prepared["question"]
            mentioned = [c for c in prepared["candidates"] if c["author"] in question]
            if mentioned:
                sources = mentioned[:1]
            if owner:
                saved = self.copilot.memory.save(
                    prepared["turn"], project_id, owner, question, answer, "llm", sources
                )
                turn_id = saved.get("turn_id")
                sources = saved.get("sources") or sources

        extra: dict[str, Any] = {}
        if finalizer is not None:
            try:
                extra = finalizer(answer) or {}
            except Exception as exc:  # noqa: BLE001 - reporting must not eat the answer
                logger.warning("stream run %s finalizer failed: %s", run_id, exc)
                extra = {"persist_error": str(exc)[:200]}

        done = {
            "type": "done",
            "run_id": run_id,
            "mode": "llm",
            "turn_id": turn_id,
            "sources": sources,
            **extra,
        }
        repo.append_stream_events(run_id, emitted + [done])
        repo.finish_stream_run(run_id, reply=answer, status="done")
        yield sse(done)
