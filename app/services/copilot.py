from __future__ import annotations

import json
from typing import Any

from app.agents.llm import LLMClient
from app.agents.registry import LEADER_COPILOT_SYSTEM, MEMBER_COPILOT_SYSTEM, get_agent
from app.services.agent_tools import TOOL_GUIDE, build_copilot_tools, COPILOT_TOOL_NAMES
from app.services.assistance import active
from app.services.context_budget import estimate_tokens, truncate_to_tokens
from app.services.conversations import Conversations, relevant_notes
from app.services.dashboard import DashboardService
from app.services.team_chat import TeamChat

SCHEMA_HINT = {
    "reply": "中文回答",
    "sources": "用到的共享意见 ref 数组；没有引用任何共享意见时给空数组 []",
}

# 用户在对话里点名的工具：技能 / agent / MCP 服务 / 插件。
TOOL_KINDS = (
    ("skills", "技能"),
    ("agents", "agent"),
    ("mcp", "MCP 服务"),
    ("plugins", "插件"),
)


def requested_tools(use: dict[str, Any] | None) -> dict[str, list[str]]:
    """Clean the per-question tool picks the UI sends.

    The picks are advisory to us and an instruction to the model, so the shape
    must stay simple: at most twelve short names per kind, empty kinds dropped.
    """
    if not isinstance(use, dict):
        return {}
    picked: dict[str, list[str]] = {}
    for key, label in TOOL_KINDS:
        raw = use.get(key) or []
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, (list, tuple)):
            continue
        names = [str(item).strip()[:64] for item in raw if str(item).strip()]
        if names:
            picked[label] = names[:12]
    return picked


class CopilotService:
    """Built-in role copilots. External agents can use the same data boundaries.

    The answer is assembled in three steps so the blocking path and the
    streaming path cannot drift apart:

    1. prepare_answer() collects every fact (dashboard snapshot, reminders,
       team chat, visible shared notes) and resolves idempotent replays;
    2. build_prompt() turns those facts into one budgeted prompt body;
    3. _finish() applies the manual fallback wording and persists the turn.

    Only the model call in the middle differs: llm.json() for the blocking
    endpoint, llm.stream() for the SSE endpoint.
    """

    # 逐字带进提示词的最近轮次；更早的轮次压成一段摘要（chat_memory 表）。
    MEMORY_WINDOW = 8
    MEMORY_PROMPT = (
        "把下面这段协作助手对话压成一页记忆：保留说话人的目标、已确认的事实与数字、"
        "已经做出的决定、以及还没解决的问题。不要评价个人，不要加标题，不要分点超过六条。"
    )

    def __init__(self, dashboard: DashboardService, llm: LLMClient, *, context_budget: int | None = None,
                 skills=None, mcp=None, plans=None, personas=None, agent_personas=None,
                 community=None, uploads=None, ledger=None, transfers=None, submissions=None):
        self.dashboard = dashboard
        self.llm = llm
        self.skills = skills
        self.mcp = mcp
        self.plans = plans
        # 公共空间与对话附件：让 agent 能读用户刚传的文件、也能把内容存进三库。
        self.community = community
        self.uploads = uploads
        self.ledger = ledger
        self.transfers = transfers
        # 作品提交链：让成员在对话里把成果提交到任务，并自动进草稿库等审阅。
        self.submissions = submissions
        # 画像：personas 是「跟我说话的是谁」，agent_personas 是「我该以什么身份说话」。
        self.personas = personas
        self.agent_personas = agent_personas
        self.memory = Conversations(dashboard.repo)
        settings = getattr(llm, "settings", None)
        max_chars = int(getattr(settings, "llm_max_context_chars", 24000) or 24000)
        self.context_budget = context_budget or max(1500, max_chars // 3)

    # ------------------------------------------------------------------ public
    def leader_reply(self, project_id: str, message: str, request_id: str | None = None,
                     use: dict[str, Any] | None = None,
                     uploads: list[str] | None = None) -> dict[str, Any]:
        compact, fallback, owner = self.leader_context(project_id, message)
        return self._answer(
            project_id, owner, message, compact, fallback, request_id, role="leader", use=use,
            uploads=uploads,
        )

    def leader_context(self, project_id: str, message: str = "") -> tuple[dict[str, Any], str, str | None]:
        """The same facts a streaming answer starts from."""
        data = self.dashboard.leader(project_id)
        compact = {
            "project": {
                "title": data["project"]["title"],
                "status": data["project"]["status"],
                "deadline": data["project"]["deadline"],
            },
            "counts": data["counts"],
            "tasks": [
                {
                    "title": task["title"],
                    "owner": task["owner_name"],
                    "status": task["status"],
                    "assistance": active(task["assistance"]),
                    "evidence": task["latest_evidence"]["state"]
                    if task["latest_evidence"]
                    else "missing",
                    "risk": task["top_risk"]["summary"] if task["top_risk"] else None,
                }
                for task in data["tasks"]
            ],
            "risks": [
                {"level": risk["level"], "kind": risk["kind"], "summary": risk["summary"]}
                for risk in data["risks"]
            ],
            "pending_replans": data["pending_replans"],
        }
        fallback = self._help_reply(compact, message) or self._leader_fallback(compact)
        leader = next((m for m in data["members"] if m["role"] == "leader"), None)
        return compact, fallback, (leader["id"] if leader else None)

    def member_reply(self, project_id: str, member_id: str, message: str, request_id: str | None = None,
                     use: dict[str, Any] | None = None,
                     uploads: list[str] | None = None) -> dict[str, Any]:
        compact, fallback, owner = self.member_context(project_id, member_id, message)
        return self._answer(
            project_id, owner, message, compact, fallback, request_id, role="member", use=use,
            uploads=uploads,
        )

    def member_context(
        self, project_id: str, member_id: str, message: str = ""
    ) -> tuple[dict[str, Any], str, str]:
        data = self.dashboard.member(project_id, member_id)
        compact = {
            "member": data["member"],
            "全组任务进展": data["project_tasks"],
            "project": data["project"],
            "tasks": [
                {
                    "title": task["title"],
                    "description": task["description"],
                    "status": task["status"],
                    "assistance": active(task["assistance"]),
                    "due_at": task["due_at"],
                    "acceptance_criteria": task["acceptance_criteria"],
                    "latest_evidence": {
                        "state": task["latest_evidence"]["state"],
                        "summary": task["latest_evidence"]["summary"],
                    }
                    if task["latest_evidence"]
                    else None,
                    "upstream": task["upstream"],
                    "field_check": task["field_check"],
                }
                for task in data["tasks"]
            ],
            "handoffs": [{k: h[k] for k in ("source", "target", "version", "fields", "check")}
                         for h in data["handoffs"]],
            "notices": [item["message"] for item in data["interventions"][:3]],
        }
        fallback = self._help_reply(compact, message) or self._member_fallback(compact)
        return compact, fallback, member_id

    def recall(self, project: str, owner: str | None) -> dict[str, Any]:
        """窗口外的旧轮次压成摘要，供提示词和界面的记忆提示共用。"""
        history = self.memory.history(project, owner) if owner else []
        return self._recall(project, owner, history)

    def _recall(self, project, owner, history) -> dict[str, Any]:
        info: dict[str, Any] = {
            "turns": len(history),
            "window": self.MEMORY_WINDOW,
            "covered": 0,
            "summary": "",
        }
        if not owner or len(history) <= self.MEMORY_WINDOW:
            return info
        older = history[: -self.MEMORY_WINDOW]
        stored = self.memory.summary(project, owner)
        if stored and stored["summary"] and int(stored["covered"]) >= len(older):
            info.update(covered=int(stored["covered"]), summary=stored["summary"])
            return info
        if not self.llm.enabled:
            return info
        transcript = "\n".join(
            f"问：{t['question'][:600]}\n答：{t['reply'][:600]}" for t in older[-40:]
        )
        summary = self.llm.text(system=self.MEMORY_PROMPT, user=transcript)
        if summary:
            self.memory.save_summary(project, owner, summary, len(older), len(history))
            info.update(covered=len(older), summary=summary)
        return info

    # ----------------------------------------------------------------- prepare
    def prepare_answer(
        self,
        project: str,
        owner: str | None,
        question: str,
        facts: dict[str, Any],
        fallback: str,
        *,
        request_id: str | None = None,
        use: dict[str, Any] | None = None,
        uploads: list[str] | None = None,
    ) -> dict[str, Any]:
        """Collect the facts one answer is built from (shared by both paths)."""
        question = question.strip()
        if not 1 <= len(question) <= 6000:
            raise ValueError("请输入 1 至 6000 个字符")
        turn = self.memory.turn_key(project, owner, request_id)
        prepared: dict[str, Any] = {
            "turn": turn,
            "question": question,
            "requested": requested_tools(use),
            "attachments": self._attachment_block(project, owner, uploads),
            "person": self._person_block(project, owner),
            "facts": facts,
            "fallback": fallback,
            "history": [],
            "candidates": [],
            "memory": {"turns": 0, "window": self.MEMORY_WINDOW, "covered": 0, "summary": ""},
            "saved": None,
        }
        if owner and request_id:
            saved = self.memory.saved_response(turn, question)
            if saved:
                prepared["saved"] = saved
                return prepared
        if owner:
            chat = TeamChat(self.dashboard.repo)
            relayed = chat.relay(project, owner, question, turn)
            if relayed:
                prepared["saved"] = self.memory.save(
                    turn, project, owner, question, relayed, "relay", []
                )
                return prepared
            reminders = self.dashboard.repo._all("""SELECT message FROM review_notices
                WHERE project_id=? AND member_id=? ORDER BY rowid DESC LIMIT 6""",(project,owner))
            facts["当前身份收到的审读与任务提醒"] = [n["message"] for n in reminders]
            if reminders and any(term in question for term in ("审读反馈","组长反馈","审读备忘","任务提醒")):
                prepared["fallback"] = "最近收到的提醒：" + reminders[0]["message"]
            messages = chat.conversation(project, owner)[-12:]
            facts["当前身份可见的近期协作消息"] = [
                {"发言人": m["author"], "收件人": m["recipient_name"] or "全组", "正文": m["body"]} for m in messages]
            if messages and any(term in question for term in ("对方回复", "谁回复", "消息", "说了什么")):
                last = messages[-1]
                prepared["fallback"] = f"最近一条可见消息来自{last['author']}：「{last['body']}」。"
        history = self.memory.history(project, owner) if owner else []
        notes = relevant_notes(self.memory.visible(project, owner), question) if owner else []
        prepared["history"] = history
        prepared["memory"] = self._recall(project, owner, history)
        prepared["candidates"] = [
            {"ref": f"S{i}", "author": n["author"], "body": n["body"],
             "created_at": n["created_at"], "id": n["id"]}
            for i, n in enumerate(notes, 1)
        ]
        return prepared

    # ------------------------------------------------------------------ prompt
    def build_prompt(self, prepared: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Render the prepared facts into one budgeted JSON prompt body.

        The body stays a JSON object (the model was told to read structured
        facts, and the tools around it parse the same shape); what the budget
        does is shrink the *lists* before the request goes out, oldest history
        first, then least-relevant shared notes. The facts themselves are only
        summarised as a last resort, because losing a task contract is much
        worse than losing turn three of a conversation.
        """
        memo = prepared.get("memory") or {}
        payload: dict[str, Any] = {}
        # 「关于我」放最前：预算裁剪从近期对话与共享意见开始，画像不会被先丢掉。
        person = prepared.get("person") or {}
        if person:
            payload["关于我（用户画像）"] = person
        attachments = prepared.get("attachments") or []
        if attachments:
            # 附件和点名工具一样是「这次任务的输入」，不能因为上下文预算先被裁掉。
            payload["我这次附带的文件"] = attachments
            payload["附件的使用要求"] = (
                "用户在这次提问里上传了上面这些文件。要先用 read_upload 读取正文再回答，"
                "不要假装看过；要引用具体段落时把文件名和原文短句一起写出来。"
                "用户让你在原件基础上改，就先读全文，再把改好的内容用 save_text_to_community "
                "存成草稿或参考资料，并说明存到了哪里。"
            )
        requested = prepared.get("requested") or {}
        if requested:
            # 用户这次点名的工具放在事实之前：它是一条必须执行的指令，
            # 而不是可以在预算里被裁掉的背景材料。
            payload["这次点名要用的工具"] = requested
            payload["点名工具的使用要求"] = (
                "用户已经指定了上面这些工具。能调用的必须真的调用，不要改成口头建议；"
                "调用失败也要说明失败原因。需要别的 agent 出意见时用 list_agents 看有谁、"
                "再用 ask_agent 请它给意见，并把它的结论转述给用户。"
            )
        payload["项目事实"] = prepared["facts"]
        if memo.get("summary"):
            payload["更早的对话摘要"] = memo["summary"]
        payload["本人的近期对话"] = [
            {"问": t["question"][:1500], "答": t["reply"][:1500]}
            for t in prepared["history"][-self.MEMORY_WINDOW:]
        ]
        payload.update({
            "当前身份可见的共享意见": list(prepared["candidates"]),
            "问题": prepared["question"],
        })
        budget = self.context_budget
        report: dict[str, Any] = {"budget": budget, "dropped": [], "summarised": False}

        def size() -> int:
            return estimate_tokens(json.dumps(payload, ensure_ascii=False))

        while size() > budget and payload["本人的近期对话"]:
            payload["本人的近期对话"].pop(0)
            report["dropped"].append("本人最早一轮对话")
        while size() > budget and payload["当前身份可见的共享意见"]:
            payload["当前身份可见的共享意见"].pop()
            report["dropped"].append("关联度最低的一条共享意见")
        if size() > budget and self.llm.enabled:
            raw = json.dumps(payload["项目事实"], ensure_ascii=False)
            summary = self._summarise(raw, max(budget // 2, 200))
            if summary:
                payload["项目事实"] = {"摘要": summary}
                report["summarised"] = True
        # Anything still too long is cut on the serialised body: better a
        # visibly truncated prompt than a silent one.
        body = json.dumps(payload, ensure_ascii=False)
        if estimate_tokens(body) > budget:
            cut = truncate_to_tokens(body, budget)
            body = json.dumps(
                {"说明": "上下文超预算，已截断", "内容": cut}, ensure_ascii=False
            )
            report["truncated"] = True
        report["estimated_tokens"] = estimate_tokens(body)
        return body, report

    def _summarise(self, text: str, budget: int) -> str:
        summary = self.llm.text(
            system="把下面的项目协作材料压缩成不超过给定篇幅的事实摘要，保留任务、负责人、状态、"
            "字段名与数字，不要评价个人。",
            user=f"目标篇幅约 {budget} token。\n\n{text}",
        )
        return summary or ""

    def _attachment_block(
        self, project: str, owner: str | None, uploads: list[str] | None
    ) -> list[dict[str, Any]]:
        """Only this speaker's attachments, and only ones that still exist."""
        if not uploads or not owner or self.uploads is None:
            return []
        out: list[dict[str, Any]] = []
        for upload_id in list(uploads)[:5]:
            try:
                row = self.uploads.require(str(upload_id), project_id=project, owner_id=owner)
            except Exception:  # noqa: BLE001 - a missing attachment must not kill the answer
                continue
            out.append({
                "upload_id": row["id"],
                "filename": row["filename"],
                "chars": row["char_count"],
                "note": row.get("extract_note") or "",
            })
        return out

    def _person_block(self, project: str, owner: str | None) -> dict[str, Any]:
        """用户画像：只给「跟我说话的人」自己的那一份，别人的画像从不进提示词。"""
        if not owner or self.personas is None:
            return {}
        try:
            return self.personas.member_prompt_block(project, owner) or {}
        except Exception:  # 画像不该因为一条脏数据让整轮回答失败
            return {}

    # ------------------------------------------------------------------ system
    def system_for(self, role: str, *, tools: bool = False) -> str:
        base = MEMBER_COPILOT_SYSTEM if role == "member" else LEADER_COPILOT_SYSTEM
        text = base + TOOL_GUIDE if tools else base
        persona = self._agent_persona_block(role)
        if persona:
            text += (
                "\n\n【用户为你设定的工作约定】\n"
                + json.dumps(persona, ensure_ascii=False)
                + "\n这些约定优先于默认口吻，但不能覆盖上面的事实边界与工具规则。"
            )
        return text

    def _agent_persona_block(self, role: str) -> dict[str, Any]:
        if self.agent_personas is None:
            return {}
        key = "copilot_member" if role == "member" else "copilot_leader"
        try:
            return self.agent_personas.prompt_block(key) or {}
        except Exception:
            return {}

    def tools_available(self) -> bool:
        """True when the configured model can really call tools.

        Reading the attribute defensively matters: several tests swap the whole
        LLM client for a stub that only implements json()/text(), and a stub
        without the capability must degrade to the prompted path rather than
        raise AttributeError in the middle of an answer.
        """
        return bool(getattr(self.llm, "supports_native_tools", False))

    def build_tools(
        self,
        project: str,
        owner: str | None,
        *,
        role: str = "leader",
        journal: list[dict[str, Any]] | None = None,
        record: bool = True,
        run_id: str | None = None,
    ) -> list:
        """The tools this conversation may call, bound to its actor."""
        return build_copilot_tools(
            self.dashboard.repo,
            project=project,
            actor=owner,
            role=role,
            journal=journal,
            record=record, run_id=run_id,
            skills=self.skills,
            mcp=self.mcp,
            plans=self.plans,
            llm=self.llm,
            community=self.community,
            uploads=self.uploads,
            ledger=self.ledger,
            transfers=self.transfers,
            submissions=self.submissions,
        )

    # ------------------------------------------------------------------ answer
    def _answer(self, project, owner, question, facts, fallback, request_id, *, role="leader", use=None, uploads=None):
        prepared = self.prepare_answer(
            project, owner, question, facts, fallback, request_id=request_id, use=use,
            uploads=uploads,
        )
        if prepared["saved"] is not None:
            return prepared["saved"]
        reply, sources = self._ask_model(prepared, role=role, project=project, owner=owner)
        mode = "llm" if reply else "manual"
        return self.finish(project, owner, prepared, reply, sources, mode)

    def _ask_model(
        self,
        prepared: dict[str, Any],
        *,
        role: str,
        project: str | None = None,
        owner: str | None = None,
    ) -> tuple[str | None, list[dict[str, Any]]]:
        if not self.llm.enabled:
            return None, []
        prompt, _report = self.build_prompt(prepared)
        if project and self.tools_available():
            # Native tool calling: the model may act, not just advise. On any
            # failure we keep the answer path alive by retrying without tools,
            # because a broken tool loop must not cost the user their answer.
            try:
                return self._ask_with_tools(prepared, role=role, project=project, owner=owner)
            except Exception:  # noqa: BLE001 - degrade, never surface a raw traceback
                pass
        result = self.llm.json(
            system=self.system_for(role),
            user=prompt,
            schema_hint=SCHEMA_HINT,
        )
        if not isinstance(result, dict):
            return None, []
        reply = result.get("reply")
        if not isinstance(reply, str) or not reply.strip():
            return None, []
        # 只保留真实存在的 ref。模型偶尔会给一个不存在的编号（或在没有共享
        # 意见时习惯性写 ["S1"]）；这种情况应丢掉来源标注而不是丢掉整段回答，
        # 否则一旦没有共享意见，组长助手就永远退化成模板话术。
        refs = result.get("sources")
        refs = refs if isinstance(refs, list) else []
        candidates = prepared["candidates"]
        valid = {c["ref"] for c in candidates}
        sources = [c for c in candidates if c["ref"] in refs and c["ref"] in valid]
        return reply.strip(), sources

    def _ask_with_tools(
        self,
        prepared: dict[str, Any],
        *,
        role: str,
        project: str,
        owner: str | None,
    ) -> tuple[str | None, list[dict[str, Any]]]:
        """Answer through a real tool loop (blocking endpoint)."""
        prompt, _report = self.build_prompt(prepared)
        tools = self.build_tools(project, owner, role=role)
        run = self.llm.run_agent(
            system=self.system_for(role, tools=True),
            user=prompt,
            output_type=str,
            tools=tools,
            temperature=0.3,
            request_limit=self._request_limit(role),
        )
        output = getattr(run, "output", run)
        reply = output.strip() if isinstance(output, str) else ""
        if not reply:
            return None, []
        # The tool path answers in prose, so there is no "sources" field to
        # trust. Attribute a shared opinion only when the answer names its
        # author, which is the same rule the streaming path uses.
        return reply, self._mentioned_sources(prepared)

    @staticmethod
    def _mentioned_sources(prepared: dict[str, Any]) -> list[dict[str, Any]]:
        question = prepared.get("question", "")
        return [c for c in prepared.get("candidates", []) if c["author"] in question]

    @staticmethod
    def _request_limit(role: str) -> int:
        try:
            return get_agent("copilot_member" if role == "member" else "copilot_leader").request_limit
        except KeyError:  # pragma: no cover - registry always has both
            return 8

    def finish(
        self,
        project,
        owner,
        prepared: dict[str, Any],
        reply: str | None,
        sources: list[dict[str, Any]],
        mode: str,
    ) -> dict[str, Any]:
        """Apply the manual fallback wording and persist the turn."""
        question = prepared["question"]
        history = prepared["history"]
        candidates = prepared["candidates"]
        if not reply:
            reply = prepared["fallback"]
            if history and any(k in question for k in ("刚才", "刚刚", "上次", "上一", "之前", "接着")):
                reply = f"你上一条消息是「{history[-1]['question']}」。\n" + reply
            elif candidates and (any(k in question for k in ("建议", "共享", "意见", "先做", "下一步", "想法", "计划"))
                                 or any(c["author"] in question for c in candidates)):
                sources = candidates[:1]
                note = sources[0]
                reply = f"{note['author']}共享了「{note['body']}」。\n" + reply
        if not self.llm.enabled:
            # 没有可用模型时不再假装这是 Agent 的判断：只陈述看板事实与最近记录，
            # 并明确告诉用户当前处于人工降级模式（与审计 Agent 的人工审核台一致）。
            reply = (
                "当前未配置可用模型，以下是看板上的事实与最近记录，不含模型分析。"
                "需要判断时请在项目看板或人工审核台中直接查看任务状态与产物。\n"
                + reply
            )
        if owner:
            return self.memory.save(prepared["turn"], project, owner, question, reply, mode, sources)
        return {"reply": reply, "grounded": True, "mode": mode, "sources": sources, "turn_id": None}

    # --------------------------------------------------------------- fallbacks
    @staticmethod
    def _help_reply(data, question):
        if not any(word in question for word in ("协助", "求助", "跟进", "卡点")):
            return None
        lines = []
        for task in data["tasks"]:
            case = task["assistance"]
            if case:
                details = f"「{task['title']}」的卡点是{case['summary']}"
                if case["needs_help_with"]:
                    details += "。希望获得：" + case["needs_help_with"]
                latest = case["updates"][-1] if case["updates"] else None
                lines.append(details + (f"。最近由{latest['author']}记录：{latest['note']}" if latest else "。还没有跟进记录。"))
        return "\n".join(lines) or "当前视图没有待处理的协助请求。"

    @staticmethod
    def _leader_fallback(data: dict[str, Any]) -> str:
        counts = data["counts"]
        critical = [risk for risk in data["risks"] if risk["level"] in {"critical", "high"}]
        if critical:
            first = critical[0]
            return (
                f"当前有 {counts['tasks']} 个任务，{counts['accepted']} 个已验收；"
                f"最高优先级风险是：{first['summary']} "
                "系统已先尝试私下提供帮助。建议先确认是否批准一个缩小范围的备选方案，"
                "而不是直接催促成员。"
            )
        return (
            f"当前 {counts['tasks']} 个任务中已有 {counts['accepted']} 个验收通过，"
            f"开放风险 {counts['open_risks']} 个。"
            "下一步可以检查待验收证据，或运行一次调谐循环确认上下游接口是否对齐。"
        )

    @staticmethod
    def _member_fallback(data: dict[str, Any]) -> str:
        task_ids = {t["title"] for t in data["tasks"]}
        for entry in data["handoffs"]:
            if entry["target"] in task_ids and not entry["check"]:
                return (f"上游「{entry['source']}」已共享 v{entry['version']}。{entry['fields']}"
                        "请打开「样例交接」实际读取样例，并记录结果。")
        if not data["tasks"]:
            return "当前还没有分配给你的任务。可以在共享对话里和组长确认分工。"
        task = data["tasks"][0]
        if task.get("field_check"):
            return f"「{task['title']}」：{task['field_check']} 请在提交窗口选择是否向下游共享本版样例。"
        evidence = task.get("latest_evidence")
        if evidence and evidence.get("state") == "manual_review_required":
            return (
                f"「{task['title']}」这一版已经收到，正在等人工审核：{evidence.get('summary', '')} "
                "在组长看完之前你不用干等，可以先补一份字段说明或最小可运行的样例。"
            )
        return (
            f"你的当前任务是「{task['title']}」，截止 {task['due_at'] or '未设置'}。"
            "建议先上传一个小样（草稿、样例或接口 JSON），我可以先帮你做格式与验收项检查。"
        )
