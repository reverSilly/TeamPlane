"""Real tools the in-app agents may call.

Every function here really does the thing and returns a short Chinese
confirmation. That is the whole point: a model that called the tool cannot
afterwards claim to have done something it did not, and a model that did not
call it cannot pretend a message went out.

Two conventions hold for every tool:

* failures come back as text, never as exceptions. A rejected call must not
  destroy an otherwise good answer, and the rejection is still logged.
* every attempt is journalled through repo.add_tool_invocation so the
  dashboard, the stream view and the audit trail agree on what happened.
"""
from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

from app.agents.policy import assert_safe_message
from app.services.assistance import create as open_blocker
from app.services.plan_editor import PlanEditor
from app.services.team_chat import TeamChat

TEAM_ROOM_ALIASES = {"全组", "全体", "所有人", "团队", "大家", "all", "team", "project", ""}
MAX_MESSAGE = 2000

TOOL_GUIDE = (
    "\n\n你可以调用工具。规则：\n"
    "1. 只有当用户确实要求你去做一件事（发消息、登记卡点、更新进展）时才调用工具；"
    "只是询问状态、征求意见时不要调用。\n"
    "2. 工具返回中文结果。把结果如实告诉用户，不要声称做了没做过的事。\n"
    "3. 发给全组可见的信息要能被所有人读到，不要写对个人的评价、排名或催促。\n"
    "4. 用户要一份可提交的文件（周报、会议纪要、幻灯、表格）时，先 run_skill 生成文件，"
    "再把文件名和下载位置告诉用户；不知道有哪些技能就先 list_skills。\n"
    "5. 工具调用完成后，用一段中文回答收尾，说明你做了什么、对方会看到什么。\n"
    "6. 用户要「整份重排计划 / 重新拆一遍」时调用 propose_plan，它只写一份待审批草稿；"
    "回答里要说明草稿已生成、请用户去「项目计划与状态」里改并点「发布计划」，"
    "绝不能说任务板已经改好了。\n"
    "7. 用户在提问旁边点名了技能 / agent / MCP 服务 / 插件时，能在工具里找到的就真的要调用，"
    "不要只给建议；对应的工具分别是 run_skill、ask_agent、call_mcp_tool。\n"
    "8. 需要别的 agent 的意见（审计、分工、风险、重规划）时，先 list_agents 看有谁，"
    "再用 ask_agent 把具体请托传过去，然后转述它的结论；不要假装自己已经叫过它。\n"
    "9. 用户在对话里上传了文件时，先用 read_upload 读正文再回答；没读过的文件不要假装看过。"
    "文件很长就分段读（offset），引用时把文件名和原文短句一起写出来。要在他上传的原件基础上改，"
    "先读全文，再把改好的内容用 save_text_to_community 存成草稿或参考资料，并说明存到了哪里。\n"
    "10. 用户让你去项目参考资料 / 产出成果 / 草稿库里找文件时，先 list_community_files 看清单，"
    "再用 read_community_file 读正文；要把内容放进这三处，用 save_text_to_community（写文字）或"
    " attach_upload_to_community（转存他刚上传的附件）。存成果时成员提交会先等组长确认，不要回答成已入库。\n"
    "11. 用户只想新增 / 修改 / 删除计划里的一条任务时，用 add_plan_task、update_plan_task、"
    "drop_plan_task（只有组长能改，直接写任务板）；要整份重排才用 propose_plan 出待审批草稿。"
    "多个计划操作逐项核对工具结果。若编号冲突，先 list_tasks 核实现有编号与负责人，再说明哪项成功或失败。已有成果时无法发布整份替换计划。\n"
    "12. 用户要改公共空间里的文字资料时，先 read_community_file 读到原文，改完用 "
    "update_community_doc(doc_id, content) 写回；只能改参考资料，成果与草稿不要直接覆盖。\n"
    "13. 用户要把技能产物放进公共空间时，先 list_skill_outputs 找到 output_id，再用 "
    "attach_skill_output_to_community(output_id, kind, title)；kind 取 docs / deliverables / drafts。\n"
    "14. 用户要把文件转发给组长或组员时，用 send_file_to_members(recipients, source, item_id, note)。"
    "recipients 写姓名，多人用顿号或逗号分隔；source 取 upload（对话附件）/ doc / deliverable / "
    "draft / receipt / skill；从公共空间转发时 item_id 用清单里的 id，草稿可带 version。\n"
    "15. 项目流水：先 list_ledger 看汇总与最近记录；记一笔用 add_ledger_entry(kind, title, amount, "
    "category, occurred_on, owner, note)；改一笔用 update_ledger_entry(entry_id, ...)，删一笔用 "
    "delete_ledger_entry(entry_id)；用户上传了票据时用 attach_upload_receipt(entry_id, upload_id) 挂上。"
    "金额单位是元，不要写成分。\n"
    "16. 用户上传流水表格或截图让你「自动识别」时，用 parse_ledger_upload(upload_id) 只做识别预览，"
    "把识别到的条目逐条念给用户确认；用户确认后再逐条 add_ledger_entry，不要一次直接写账。\n"
    "17. 用户让你把自己的成果提交到任务提交区时，用 submit_task_artifact(task, upload_id 或 "
    "skill_output_id 或 content, note)。提交成功会同时写进公共空间草稿库并通知组长审阅；"
    "回答要说明「已提交、已进草稿库、等组长审阅」，绝不能说已经进成果库——成果库要等组长验收通过后由 Agent 自动归档。"
    "\n"
)


# Read-only agents are on a latency budget. The SJTU gateway allows roughly ten
# requests per minute and answers in 10-25 seconds, so every extra tool call is
# a visible tax on the whole patrol: measured without a cap, one reconciliation
# cycle made 81 tool calls and took 8 minutes, against ~2.5 minutes when the
# prompts carried everything. The tools exist for the case the snapshot does not
# cover; two calls is enough to open the task you were asked about and one
# neighbour, and past that the model is re-reading what it already knows.
READ_TOOL_GUIDE = (
    "\n\n你可以调用只读工具查看任务、成员、风险与产物，但有成本：每调用一次都要等模型往返。\n"
    "1. 默认直接用上面给出的事实作答，不要为了确认而调用工具。\n"
    "2. 只有当你要引用的具体信息（某个任务的验收项、某个产物的内容、某条风险）"
    "确实不在上面的快照里时，才调用一次工具。\n"
    "3. 最多调用 2 次。拿到就停，按实际读到的内容作答，不要编造没读到的字段。"
)

MAX_READ_CALLS = 2


class Toolbox:
    """One actor's set of tools, bound to a project and a member identity."""

    def __init__(self, repo, *, project: str, actor: str | None, role: str = "leader",
                 journal: list[dict[str, Any]] | None = None, record: bool = True, run_id: str | None = None,
                 skills=None, mcp=None, plans=None, llm=None, community=None, uploads=None,
                 ledger=None, transfers=None, submissions=None):
        self.repo = repo
        self.skills = skills
        self.mcp = mcp
        self.plans = plans
        self.llm = llm
        # 公共空间三库与对话附件：agent 既要能读，也要能把内容存回去。
        self.community = community
        self.uploads = uploads
        self.ledger = ledger
        self.transfers = transfers
        # 作品提交链：把任务成果同时写进任务提交区与草稿库，并通知组长。
        self.submissions = submissions
        self.project = project
        self.actor = actor
        self.role = role
        self.journal = journal if journal is not None else []
        # Bind the real tool outcome to its originating streamed run.
        self.run_id = run_id
        self.record = record

    # ------------------------------------------------------------- internals
    def _log(self, name: str, args: dict[str, Any], result: Any, ok: bool) -> None:
        self.journal.append({"tool": name, "args": args, "result": result, "ok": ok})
        if not self.record:
            return
        record = result if isinstance(result, (str, int, float, bool, type(None))) else str(result)[:400]
        try:
            self.repo.add_tool_invocation(
                project_id=self.project, tool_name=name, args=args, result={"preview": record}, ok=ok, run_id=self.run_id
            )
        except Exception:  # pragma: no cover - audit must never break a tool
            pass

    def _members(self) -> list[dict[str, Any]]:
        return self.repo.list_members(self.project)

    def _find_member(self, name: str) -> dict[str, Any] | None:
        wanted = (name or "").strip().lstrip("@")
        if not wanted:
            return None
        members = self._members()
        for member in members:
            if member["name"] == wanted:
                return member
        for member in members:
            if wanted in member["name"] or member["name"] in wanted:
                return member
        return None

    def _find_task(self, title: str) -> dict[str, Any] | None:
        wanted = (title or "").strip()
        if not wanted:
            return None
        tasks = self.repo.list_tasks(self.project)
        for task in tasks:
            if task["id"] == wanted:
                return task
        for task in tasks:
            if (task.get("manifest_key") or "").upper() == wanted.upper() or task["title"] == wanted:
                return task
        for task in tasks:
            if wanted in task["title"] or task["title"] in wanted:
                return task
        return None

    # ---------------------------------------------------------------- tools
    def send_shared_message(self, recipient: str, message: str) -> str:
        """给组员或全组发一条共享消息。recipient 填成员姓名，或填「全组」发到团队房间。"""
        args = {"recipient": recipient, "message": message}
        body = (message or "").strip()[:MAX_MESSAGE]
        if not body:
            return self._fail("send_shared_message", args, "没有消息内容，未发送。")
        try:
            assert_safe_message(body)
        except ValueError as exc:
            return self._fail("send_shared_message", args, f"这条消息不符合沟通规则（{exc}），请改写后再发。")
        if not self.actor:
            return self._fail("send_shared_message", args, "当前无法确定发送人身份，未发送。")
        target = (recipient or "").strip()
        if target.lower() in TEAM_ROOM_ALIASES or target in TEAM_ROOM_ALIASES:
            member = None
        else:
            member = self._find_member(target)
            if member is None:
                names = "、".join(m["name"] for m in self._members())
                return self._fail(
                    "send_shared_message", args,
                    f"没有找到叫「{target}」的成员。当前成员：{names}。未发送。",
                )
        try:
            TeamChat(self.repo).send(self.project, self.actor, (member or {}).get("id"), body, via="agent")
        except (KeyError, ValueError, PermissionError) as exc:
            return self._fail("send_shared_message", args, f"消息未发送：{exc}")
        where = f"{member['name']} 的共享对话" if member else "团队房间（全组可见）"
        result = f"已发送到{where}：「{body}」"
        self._log("send_shared_message", args, result, True)
        return result

    def list_shared_messages(self, limit: int = 10) -> str:
        """查看当前身份可见的共享消息（最近若干条），用来确认对方是否回复。"""
        args = {"limit": limit}
        if not self.actor:
            return self._fail("list_shared_messages", args, "当前无法确定身份，未读取。")
        try:
            rows = TeamChat(self.repo).conversation(self.project, self.actor)
        except (KeyError, PermissionError) as exc:
            return self._fail("list_shared_messages", args, f"读取失败：{exc}")
        try:
            count = max(1, min(int(limit or 10), 30))
        except (TypeError, ValueError):
            count = 10
        rows = rows[-count:]
        if not rows:
            result = "当前没有可见的共享消息。"
        else:
            result = "\n".join(
                f"{row['author']} → {row['recipient_name'] or '全组'}：{row['body']}"
                + ("（助手发送）" if row.get("via") == "agent" else "")
                for row in rows
            )
        self._log("list_shared_messages", args, result, True)
        return result

    def list_tasks(self) -> str:
        """列出项目里全部任务及其负责人、状态、截止时间。"""
        tasks = self.repo.list_tasks(self.project)
        if not tasks:
            result = "这个项目还没有任务。"
        else:
            owners = {m["id"]: m["name"] for m in self._members()}
            result = "\n".join(
                f"{(t.get('manifest_key') or '')}「{t['title']}」— "
                f"{owners.get(t['owner_id'], '未分配')} · {t['status']} · 截止 {t['due_at'] or '未设置'}"
                for t in tasks
            )
        self._log("list_tasks", {}, result, True)
        return result

    def update_task_progress(self, task: str, note: str) -> str:
        """给某个任务记一条进展说明，写进任务时间线，负责人和组长都能看到。"""
        args = {"task": task, "note": note}
        cleaned = (note or "").strip()[:1000]
        if not cleaned:
            return self._fail("update_task_progress", args, "没有进展说明，未记录。")
        try:
            assert_safe_message(cleaned)
        except ValueError as exc:
            return self._fail("update_task_progress", args, f"进展说明不符合沟通规则（{exc}），请改写。")
        found = self._find_task(task)
        if found is None:
            return self._fail("update_task_progress", args, f"没有找到任务「{task}」。未记录。")
        if self.actor and found["owner_id"] != self.actor and self.role != "leader":
            return self._fail("update_task_progress", args, "只能更新自己负责的任务的进展。")
        try:
            self.repo.update_task(found["id"], progress_note=cleaned)
        except (KeyError, ValueError) as exc:
            return self._fail("update_task_progress", args, f"更新失败：{exc}")
        self.repo.add_event(
            self.project, "task", "task.progress_noted",
            {"task_id": found["id"], "note": cleaned, "actor": f"agent:{self.role}"},
        )
        result = f"已把「{found['title']}」的进展记为：{cleaned}"
        self._log("update_task_progress", args, result, True)
        return result

    def request_assistance(self, task: str, summary: str, needs_help_with: str = "") -> str:
        """为当前用户负责的任务登记一个卡点，会把任务标记为受阻并通知组长。"""
        args = {"task": task, "summary": summary, "needs_help_with": needs_help_with}
        text = (summary or "").strip()[:1000]
        if not text:
            return self._fail("request_assistance", args, "请先说明卡在哪里，未登记。")
        if not self.actor:
            return self._fail("request_assistance", args, "当前无法确定身份，未登记。")
        found = self._find_task(task)
        if found is None:
            return self._fail("request_assistance", args, f"没有找到任务「{task}」。未登记。")
        try:
            open_blocker(self.repo, found["id"], self.actor, text, (needs_help_with or "").strip()[:500])
        except (KeyError, ValueError, PermissionError) as exc:
            return self._fail("request_assistance", args, f"登记失败：{exc}")
        result = f"已为「{found['title']}」登记卡点：{text}。组长会在风险列表里看到。"
        self._log("request_assistance", args, result, True)
        return result

    # ------------------------------------------------------------- read tools
    def _owner_name(self, task: dict[str, Any]) -> str:
        owner = self.repo.get_member(task["owner_id"]) if task.get("owner_id") else None
        return owner["name"] if owner else "未分配"

    def read_task_context(self, task: str) -> str:
        """读取一个任务的完整上下文：验收项、期望产物、上游依赖、最近一次审读意见。"""
        args = {"task": task}
        found = self._find_task(task)
        if found is None:
            return self._fail("read_task_context", args, f"没有找到任务「{task}」。")
        lines = [
            f"任务：{found.get('manifest_key') or ''}「{found['title']}」",
            f"状态：{found['status']}",
            f"负责人：{self._owner_name(found)}",
            f"截止：{found.get('due_at') or '未设置'}",
        ]
        if found.get("description"):
            lines.append(f"说明：{found['description']}")
        criteria = found.get("acceptance_criteria") or []
        if criteria:
            lines.append("验收项：" + "；".join(str(item) for item in criteria))
        expected = found.get("expected_artifacts") or []
        if expected:
            lines.append("期望产物：" + "、".join(str(item) for item in expected))
        if found.get("progress_note"):
            lines.append(f"最近进展备注：{found['progress_note']}")
        dependencies = found.get("dependencies") or []
        if dependencies:
            rows = []
            for key in dependencies:
                upstream = self.repo.task_by_manifest_key(self.project, key)
                if upstream is None:
                    rows.append(f"{key}（未找到该任务）")
                    continue
                artifact = self.repo.latest_artifact(upstream["id"])
                tail = (
                    f"，最新产物 {artifact['filename']} v{artifact['version']}"
                    if artifact
                    else "，还没有产物"
                )
                rows.append(f"{key}「{upstream['title']}」{upstream['status']}{tail}")
            lines.append("上游依赖：" + "；".join(rows))
        evidence = self.repo.latest_evidence(found["id"])
        if evidence:
            lines.append(f"最近审读：{evidence['state']}｜{evidence.get('summary') or ''}")
            report = (evidence.get("report") or "").strip()
            if report:
                lines.append("审读原文：" + report[:1200])
        else:
            lines.append("最近审读：还没有审读记录。")
        result = "\n".join(lines)
        self._log("read_task_context", args, result, True)
        return result

    def list_members(self) -> str:
        """列出项目成员：角色、每周可投入工时、自述技能、已声明的不可用时段、当前已承担的工作量。"""
        members = self._members()
        if not members:
            message = "这个项目还没有成员。"
            self._log("list_members", {}, message, True)
            return message
        load: dict[str, float] = {}
        for task in self.repo.list_tasks(self.project):
            if task.get("owner_id"):
                load[task["owner_id"]] = load.get(task["owner_id"], 0.0) + task["estimated_hours"]
        rows = []
        for member in members:
            rows.append(
                f"{member['name']}｜{member['role']}｜每周可投入 {member['available_hours']} 小时"
                f"｜已承担 {load.get(member['id'], 0.0):.1f} 小时"
                f"｜技能 {'、'.join(member.get('skills') or []) or '未填'}"
                f"｜偏好 {'、'.join(member.get('preferences') or []) or '未填'}"
                f"｜不方便 {'、'.join(member.get('busy_windows') or []) or '未填'}"
            )
        result = "\n".join(rows)
        self._log("list_members", {}, result, True)
        return result

    def list_risks(self) -> str:
        """列出当前未关闭的风险：等级、类型、涉及任务与一句话说明。"""
        risks = self.repo.list_risks(self.project, status="open")
        if not risks:
            result = "当前没有未关闭的风险。"
        else:
            tasks = {task["id"]: task for task in self.repo.list_tasks(self.project)}
            rows = []
            for risk in risks:
                task = tasks.get(risk.get("task_id")) if risk.get("task_id") else None
                where = f"{task.get('manifest_key') or ''}「{task['title']}」" if task else "项目整体"
                rows.append(f"{risk['level']}｜{risk['kind']}｜{where}｜{risk['summary']}")
            result = "\n".join(rows)
        self._log("list_risks", {}, result, True)
        return result

    def list_artifacts(self, task: str) -> str:
        """列出一个任务提交过的所有产物版本，以及每个版本的审读状态。"""
        args = {"task": task}
        found = self._find_task(task)
        if found is None:
            return self._fail("list_artifacts", args, f"没有找到任务「{task}」。")
        artifacts = self.repo.list_artifacts(found["id"])
        if not artifacts:
            result = f"「{found['title']}」还没有提交过产物。"
        else:
            rows = []
            for artifact in artifacts:
                rows.append(
                    f"v{artifact['version']}｜{artifact['filename']}｜{artifact['kind']}"
                    f"｜sha256 {artifact['sha256'][:12]}｜{artifact['created_at']}"
                )
            result = "\n".join(rows)
        self._log("list_artifacts", args, result, True)
        return result

    # ---------------------------------------------------------------- helper
    def _fail(self, name: str, args: dict[str, Any], message: str) -> str:
        self._log(name, args, message, False)
        return message

    def list_skills(self) -> str:
        """What this project can generate as a real file."""
        if not self.skills:
            return self._fail("list_skills", {}, "当前没有可用的技能服务。")
        try:
            rows = [r for r in self.skills.list(self.project) if r.get("enabled")]
        except Exception as exc:  # noqa: BLE001 - a listing must not kill the answer
            return self._fail("list_skills", {}, f"读取技能列表失败：{exc}")
        if not rows:
            result = "当前项目没有启用任何技能，用户可以去技能工作台启用或新建。"
        else:
            result = "可用技能：\n" + "\n".join(
                f"- {r['name']}（{r.get('kind')}）：{r.get('description')}" for r in rows
            )
        self._log("list_skills", {}, result, True)
        return result

    def run_skill(self, skill: str, instruction: str = "") -> str:
        """Run one skill and hand back the file it actually wrote."""
        args = {"skill": skill, "instruction": instruction}
        if not self.skills:
            return self._fail("run_skill", args, "当前没有可用的技能服务。")
        try:
            result = self.skills.run(
                name=skill,
                project_id=self.project,
                instruction=instruction or "",
                member_id=self.actor if self.role == "member" else None,
            )
        except Exception as exc:  # noqa: BLE001 - report, never raise into the loop
            return self._fail("run_skill", args, f"技能「{skill}」没有执行成功：{exc}")
        text = (
            f"技能「{result['skill']}」已生成《{result['filename']}》"
            f"（{result.get('kind')}，{result.get('bytes', 0)} 字节）。"
            f"下载地址 {result.get('download_url')}；技能工作台的「最近产出」里也能直接下载。"
        )
        self._log("run_skill", args, text, True)
        return text

    def list_mcp_tools(self) -> str:
        """What the plugged-in MCP servers can actually do right now."""
        if not self.mcp:
            return self._fail("list_mcp_tools", {}, "当前没有配置 MCP 服务。")
        try:
            rows = [r for r in self.mcp.list() if r.get("enabled")]
        except Exception as exc:  # noqa: BLE001 - a listing must not kill the answer
            return self._fail("list_mcp_tools", {}, f"读取 MCP 服务失败：{exc}")
        if not rows:
            message = "当前没有启用的 MCP 服务。用户可以在工作台「MCP」页签里添加，交大应用在「交大」页签里一键接入。"
            self._log("list_mcp_tools", {}, message, True)
            return message
        lines = []
        for row in rows:
            tools = row.get("tools") or []
            head = f"- {row['name']}（{row.get('zone') or 'custom'}，{row.get('status') or 'unknown'}）"
            if row.get("last_error"):
                head += f" 最近错误：{row['last_error'][:120]}"
            if tools:
                lines.append(head)
                for tool in tools[:12]:
                    lines.append(f"    · {tool['name']}：{(tool.get('description') or '')[:100]}")
            else:
                lines.append(head + " 还没有探测到工具，先在工作台点一次「探测」。")
        result = "可用 MCP 服务与工具：\n" + "\n".join(lines)
        self._log("list_mcp_tools", {}, result, True)
        return result

    def call_mcp_tool(self, server: str, tool: str, arguments: str = "{}") -> str:
        """Call one remote MCP tool; arguments is a JSON object string."""
        args = {"server": server, "tool": tool, "arguments": arguments}
        if not self.mcp:
            return self._fail("call_mcp_tool", args, "当前没有配置 MCP 服务。")
        try:
            parsed = json.loads(arguments or "{}")
        except json.JSONDecodeError as exc:
            return self._fail("call_mcp_tool", args, f"arguments 不是合法 JSON：{exc}")
        if not isinstance(parsed, dict):
            return self._fail("call_mcp_tool", args, "arguments 必须是一个 JSON 对象")
        try:
            result = self.mcp.call_by_name(server, tool, parsed)
        except Exception as exc:  # noqa: BLE001 - report, never raise into the loop
            return self._fail("call_mcp_tool", args, f"MCP 调用失败：{exc}")
        text = (result.get("text") or "").strip() or "(这个工具没有返回文本)"
        if result.get("is_error"):
            text = "工具返回错误：" + text
        text = f"{server}.{tool} 返回：\n{text[:4000]}"
        self._log("call_mcp_tool", args, text, not result.get("is_error"))
        return text

    def propose_plan(self, instruction: str = "") -> str:
        """按项目说明和用户补充要求，拆出一份「待审批」的任务计划草稿。

        这个工具只写草稿，绝不改任务板：草稿会出现在「项目计划与状态」里，
        用户改完按「发布计划」才真正落库。
        """
        from app.services.proposals import PlanProposalService

        args = {"instruction": instruction}
        service = self.plans or PlanProposalService(self.repo, None)
        try:
            draft = service.analyze(
                self.project,
                instruction=instruction or "",
                author=f"agent:copilot:{self.role}",
                source="agent",
            )
        except Exception as exc:  # noqa: BLE001 - report, never raise into the loop
            return self._fail("propose_plan", args, f"计划草稿没有生成成功：{exc}")
        tasks = ((draft.get("payload") or {}).get("tasks")) or []
        lines = [f"{t.get('key')} {t.get('title')}（{t.get('estimated_hours') or 0}h）" for t in tasks[:10]]
        text = (
            f"已生成计划草稿《{draft.get('title') or '计划草案'}》，共 {len(tasks)} 个任务，"
            "状态是「待审批」，还没有写进任务板：\n"
            + "\n".join(lines)
            + "\n用户可以在「项目计划与状态」里直接改标题、截止时间和验收标准，"
            "按「发布计划」之后才会真正落到任务板；按「取消草稿」就什么也不发生。"
        )
        self._log("propose_plan", args, text, True)
        return text

    # ------------------------------------------------------- 跨 agent 协作
    def _project_brief(self) -> str:
        """One compact fact sheet shared with a consulted agent."""
        try:
            project = self.repo.require_project(self.project)
            tasks = self.repo.list_tasks(self.project)
        except Exception:  # noqa: BLE001 - a brief is best effort
            return "（项目信息暂时读不到）"
        lines = [
            f"项目：{project.get('title')}（{project.get('course') or '未写课程'}），"
            f"状态 {project.get('status')}，截止 {project.get('deadline')}",
            f"项目说明：{(project.get('brief') or '')[:400]}",
            "任务：",
        ]
        for task in tasks[:20]:
            owner = task.get("owner_id") or "未分配"
            lines.append(
                f"- {task.get('manifest_key') or task.get('id')} {task.get('title')}"
                f"（{task.get('status')}，负责人 {owner}，截止 {task.get('due_at')}）"
            )
        return "\n".join(lines)

    def list_agents(self) -> str:
        """列出可以请来出意见的其他 agent。"""
        from app.agents.registry import list_agents as registry_agents

        args: dict[str, Any] = {}
        rows = []
        for spec in registry_agents():
            if not spec.get("wired", True):
                continue
            rows.append(f"{spec['name']}（{spec['label']}）")
        text = "可以请来出意见的 agent：" + "、".join(rows)
        self._log("list_agents", args, text, True)
        return text

    def ask_agent(self, agent: str, instruction: str) -> str:
        """请另一个 agent 就当前项目给一份意见。

        这是「协助」而不是「代做」：被请的 agent 只读项目事实并回答，
        不拿工具、不改任务板，结论由当前助手转述给用户。
        """
        from app.agents.registry import get_agent

        args = {"agent": agent, "instruction": instruction[:200]}
        name = (agent or "").strip()
        try:
            spec = get_agent(name)
        except KeyError:
            return self._fail(
                "ask_agent", args, f"没有叫 {name} 的 agent；先调用 list_agents 看看能找谁。"
            )
        if not spec.wired:
            return self._fail("ask_agent", args, f"{spec.label} 还没有接上，暂时不能请它出意见。")
        if self.llm is None or not getattr(self.llm, "enabled", False):
            return self._fail("ask_agent", args, "当前没有可用模型，无法请其他 agent 出意见。")
        user = (
            f"项目事实：\n{self._project_brief()}\n\n"
            f"另一名助手的请托：{instruction.strip()[:2000]}\n\n"
            "请用中文给出你的专业意见：结论先行，再给理由与下一步。"
        )
        system = (
            spec.system
            + "\n\n你现在是被另一名助手请来提供意见的。只输出中文意见，"
            "不要调用任何工具，也不要声称自己执行了任何操作；所有改动都要由人确认后才生效。"
        )
        try:
            answer = self.llm.run_agent(
                system=system, user=user, temperature=0.2, request_limit=2
            )
        except Exception as exc:  # noqa: BLE001 - report, never raise into the loop
            return self._fail("ask_agent", args, f"请 {spec.label} 出意见时出错：{exc}")
        text = str(getattr(answer, "output", answer) or "").strip()
        if not text:
            return self._fail("ask_agent", args, f"{spec.label} 这次没有给出意见。")
        result = f"{spec.label}的意见：\n{text[:2000]}"
        self._log("ask_agent", args, result, True)
        return result

    def list_plugins(self) -> str:
        """列出投递插件与最近一次投递结果。"""
        from app.services.plugins import PluginService

        args: dict[str, Any] = {}
        try:
            rows = PluginService(self.repo).list()
        except Exception as exc:  # noqa: BLE001
            return self._fail("list_plugins", args, f"插件列表读不到：{exc}")
        if not rows:
            text = "现在还没有插件。"
        else:
            lines = []
            for row in rows:
                state = "启用" if row.get("enabled") else "停用"
                last = row.get("status") or "unknown"
                lines.append(f"- {row.get('label')}（{row.get('name')}，{state}，最近投递 {last}）")
            text = "现有插件：\n" + "\n".join(lines)
        self._log("list_plugins", args, text, True)
        return text

    def test_plugin(self, plugin: str) -> str:
        """给一个插件发一次连通性测试，并把结果记到插件行上。"""
        from app.services.plugins import PluginService

        args = {"plugin": plugin}
        name = (plugin or "").strip()
        service = PluginService(self.repo)
        row = self.repo.plugin_by_name(name)
        if row is None:
            return self._fail("test_plugin", args, f"没有叫 {name} 的插件；先调用 list_plugins。")
        try:
            result = service.test(row["id"], member_id=self.actor if self.actor else None)
        except Exception as exc:  # noqa: BLE001
            return self._fail("test_plugin", args, f"测试 {name} 时出错：{exc}")
        if result.get("ok"):
            text = f"{row.get('label') or name} 测试投递成功。"
        else:
            text = f"{row.get('label') or name} 测试投递失败：{result.get('error') or '未知原因'}"
        self._log("test_plugin", args, text, bool(result.get("ok")))
        return text

    # ------------------------------------------------------- 附件与公共空间
    def list_my_uploads(self, limit: int = 10) -> str:
        """列出我在这次项目对话里上传过的文件（供读取或转存）。"""
        args = {"limit": limit}
        if not self.actor:
            return self._fail("list_my_uploads", args, "当前对话没有绑定成员身份。")
        if self.uploads is None:
            return self._fail("list_my_uploads", args, "附件服务没有接上。")
        rows = self.uploads.list(self.project, owner_id=self.actor, limit=limit)
        if not rows:
            message = "这个项目里还没有你传给对话的文件。"
            self._log("list_my_uploads", {}, message, True)
            return message
        lines = [
            "- %s · %s（%d 字，%s）" % (
                row["id"], row["filename"], row["char_count"], (row.get("created_at") or "")[:16]
            )
            for row in rows
        ]
        text = "你在对话里传过的文件：\n" + "\n".join(lines)
        self._log("list_my_uploads", args, text, True)
        return text

    def read_upload(self, upload_id: str, offset: int = 0, limit: int = 6000) -> str:
        """读取我在对话里上传的附件正文；大文件可用 offset 续读。"""
        args = {"upload_id": upload_id, "offset": offset, "limit": limit}
        if not self.actor:
            return self._fail("read_upload", args, "当前对话没有绑定成员身份。")
        if self.uploads is None:
            return self._fail("read_upload", args, "附件服务没有接上。")
        try:
            data = self.uploads.read(
                upload_id, offset=offset, limit=limit, project_id=self.project, owner_id=self.actor
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("read_upload", args, "读不了这份附件：%s" % exc)
        if not data["text"]:
            text = "%s 没有可读正文（%s）。可以请用户换成 docx / pdf / 文本再传。" % (
                data["filename"], data.get("note") or "格式不支持"
            )
        else:
            head = "%s（第 %d-%d 字 / 共 %d 字%s）" % (
                data["filename"], data["offset"] + 1, data["offset"] + len(data["text"]),
                data["total"], ("，" + data["note"]) if data.get("note") else "",
            )
            text = head + "\n" + data["text"]
            if data.get("has_more"):
                text += "\n\n（还没读完，继续读请把 offset 设为 %d）" % (data["offset"] + len(data["text"]))
        self._log("read_upload", args, text[:800], True)
        return text

    @staticmethod
    def _file_kind(kind: str) -> str:
        value = (kind or "").strip().lower()
        aliases = {
            "资料": "docs", "参考": "docs", "reference": "docs", "references": "docs", "doc": "docs",
            "成果": "deliverables", "deliverable": "deliverables", "output": "deliverables",
            "草稿": "drafts", "draft": "drafts",
        }
        return aliases.get(value, value)

    def list_community_files(self, kind: str = "docs", limit: int = 20) -> str:
        """列出公共空间的文件。kind 取 docs（参考资料）/ deliverables（成果）/ drafts（草稿）。"""
        args = {"kind": kind, "limit": limit}
        if self.community is None:
            return self._fail("list_community_files", args, "公共空间服务没有接上。")
        kind = self._file_kind(kind or "docs")
        limit = max(1, min(int(limit or 20), 50))
        try:
            if kind == "docs":
                rows = self.community.docs(self.project)[:limit]
                lines = [
                    "- %s · %s（%s，%d 字，上传者 %s）" % (
                        row["id"], row["title"], row["filename"], row["char_count"], row["uploaded_by_name"]
                    )
                    for row in rows
                ]
                heading = "项目参考资料库"
            elif kind == "deliverables":
                member_id = None if self.role == "leader" else self.actor
                rows = self.community.deliverables(self.project, member_id)[:limit]
                lines = [
                    "- %s · %s（%s，作者 %s）" % (
                        row["id"], row["title"], row.get("status_label") or row["status"],
                        row.get("author_names") or row["submitted_by_name"],
                    )
                    for row in rows
                ]
                heading = "产出成果仓库"
            elif kind == "drafts":
                rows = self.community.drafts(self.project)[:limit]
                lines = []
                for row in rows:
                    latest = row.get("latest") or {}
                    lines.append("- %s · %s（共 %d 版，最新 v%s，发起人 %s）" % (
                        row["id"], row["title"], row["current_version"], latest.get("version", "?"),
                        row["owner_name"],
                    ))
                heading = "草稿库"
            else:
                return self._fail("list_community_files", args, "kind 只能是 docs、deliverables 或 drafts。")
        except Exception as exc:  # noqa: BLE001
            return self._fail("list_community_files", args, "读公共空间失败：%s" % exc)
        text = ("%s：\n" % heading) + ("\n".join(lines) if lines else "（还没有文件）")
        self._log("list_community_files", args, text[:800], True)
        return text

    def read_community_file(self, kind: str, item_id: str, version: int = 0, offset: int = 0, limit: int = 6000) -> str:
        """读取公共空间里的文件正文。草稿可通过 version 指定版本，0 表示最新版。"""
        args = {"kind": kind, "item_id": item_id, "version": version, "offset": offset, "limit": limit}
        if self.community is None:
            return self._fail("read_community_file", args, "公共空间服务没有接上。")
        kind = self._file_kind(kind)
        try:
            if kind == "docs":
                item = next((row for row in self.community.docs(self.project) if row["id"] == item_id), None)
                if item is None:
                    raise KeyError("没有这份参考资料")
                label = item["title"]
                filename = item["filename"]
                path = item.get("content_path")
            elif kind == "deliverables":
                item = self.community.deliverable_path(item_id)
                if item["project_id"] != self.project:
                    raise PermissionError("这份成果不属于当前项目")
                if self.role != "leader" and item["status"] != "approved" and item["submitted_by"] != self.actor:
                    raise PermissionError("这份成果还没有入库，只有提交者和组长能看")
                label = item["title"]
                filename = item["filename"]
                path = item.get("content_path")
            elif kind == "drafts":
                draft = self.community.draft(item_id)
                if draft["project_id"] != self.project:
                    raise PermissionError("这份草稿不属于当前项目")
                if version and int(version) > 0:
                    item = self.community.draft_version(item_id, int(version))
                else:
                    latest = (draft.get("versions") or [None])[0]
                    if not latest:
                        raise KeyError("这份草稿还没有版本")
                    item = latest
                label = "%s · v%s" % (draft["title"], item["version"])
                filename = item["filename"]
                path = item.get("content_path")
            else:
                return self._fail("read_community_file", args, "kind 只能是 docs、deliverables 或 drafts。")
            text, note = self.community.text_of(path, filename)
        except Exception as exc:  # noqa: BLE001
            return self._fail("read_community_file", args, "读不了这份文件：%s" % exc)
        start = max(0, int(offset or 0))
        size = max(200, min(int(limit or 6000), 12000))
        chunk = text[start:start + size]
        if not chunk:
            body = "%s 没有可读正文（%s）。" % (label, note or "可能是扫描件或格式不支持")
        else:
            body = "%s（第 %d-%d 字 / 共 %d 字%s）\n%s" % (
                label, start + 1, start + len(chunk), len(text),
                ("，" + note) if note else "", chunk,
            )
            if start + len(chunk) < len(text):
                body += "\n\n（还没读完，继续读请把 offset 设为 %d）" % (start + len(chunk))
        self._log("read_community_file", args, body[:800], True)
        return body

    def _save_community_bytes(self, kind: str, *, filename: str, raw: bytes, title: str,
                              task_id: str = "", draft_id: str = "") -> str:
        kind = self._file_kind(kind)
        if self.community is None:
            raise ValueError("公共空间服务没有接上")
        if kind == "docs":
            item = self.community.add_doc(
                self.project, self.actor or "", filename=filename, raw=raw, title=title
            )
            return "已存入项目参考资料：%s（%s，编号 %s）。" % (item["title"], item["filename"], item["id"])
        if kind == "deliverables":
            item = self.community.submit_deliverable(
                self.project, self.actor or "", filename=filename, raw=raw, title=title,
                task_id=task_id or "",
            )
            if item["status"] == "approved":
                return "已存入产出成果仓库：%s（%s，直接入库）。" % (item["title"], item["filename"])
            advice = item.get("ai_summary") or ""
            return ("已提交到成果仓库：%s（%s），当前状态「%s」，等组长确认。%s" % (
                item["title"], item["filename"], item.get("status_label") or item["status"],
                ("AI 建议：" + advice) if advice else "",
            ))
        if kind == "drafts":
            draft = self.community.submit_draft(
                self.project, self.actor or "", filename=filename, raw=raw, title=title,
                draft_id=draft_id or "",
            )
            latest = (draft.get("versions") or [{}])[0]
            return "已存入草稿库：%s v%s（%s）。版本说明：%s" % (
                draft["title"], latest.get("version", "?"), filename, latest.get("note", ""),
            )
        raise ValueError("kind 只能是 docs、deliverables 或 drafts")

    def save_text_to_community(self, kind: str, title: str, content: str,
                               task_id: str = "", draft_id: str = "") -> str:
        """把一段文字存进公共空间：kind 取 docs / deliverables / drafts。"""
        args = {"kind": kind, "title": title, "task_id": task_id, "draft_id": draft_id}
        if not self.actor:
            return self._fail("save_text_to_community", args, "当前对话没有绑定成员身份。")
        body = (content or "").strip()
        if not body:
            return self._fail("save_text_to_community", args, "内容是空的，没有可保存的东西。")
        if len(body.encode("utf-8")) > 16 * 1024**2:
            return self._fail("save_text_to_community", args, "内容超过 16 MiB。")
        name = (title or "agent-note").strip() or "agent-note"
        if not name.lower().endswith((".md", ".txt")):
            name += ".md"
        try:
            text = self._save_community_bytes(
                kind, filename=name, raw=body.encode("utf-8"), title=title or name,
                task_id=task_id, draft_id=draft_id,
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("save_text_to_community", args, "存不进去：%s" % exc)
        self._log("save_text_to_community", args, text, True)
        return text

    def attach_upload_to_community(self, upload_id: str, kind: str, title: str = "",
                                   task_id: str = "", draft_id: str = "") -> str:
        """把我在对话里上传的文件原样存进参考资料 / 成果库 / 草稿库。"""
        args = {"upload_id": upload_id, "kind": kind, "title": title, "task_id": task_id, "draft_id": draft_id}
        if not self.actor:
            return self._fail("attach_upload_to_community", args, "当前对话没有绑定成员身份。")
        if self.uploads is None:
            return self._fail("attach_upload_to_community", args, "附件服务没有接上。")
        try:
            row, raw = self.uploads.raw(upload_id, project_id=self.project, owner_id=self.actor)
            text = self._save_community_bytes(
                kind, filename=row["filename"], raw=raw, title=title or row["filename"],
                task_id=task_id, draft_id=draft_id,
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("attach_upload_to_community", args, "转存失败：%s" % exc)
        text = "附件 %s 已转存。%s" % (row["filename"], text)
        self._log("attach_upload_to_community", args, text, True)
        return text

    def update_community_doc(self, doc_id: str, content: str, title: str = "") -> str:
        """改写一份参考资料（只有上传者或组长能改）。"""
        args = {"doc_id": doc_id, "title": title}
        if not self.actor:
            return self._fail("update_community_doc", args, "当前对话没有绑定成员身份。")
        if self.community is None:
            return self._fail("update_community_doc", args, "公共空间服务没有接上。")
        body = (content or "").strip()
        if not body:
            return self._fail("update_community_doc", args, "内容是空的。")
        try:
            item = self.community.update_doc(
                doc_id, self.actor, title=title or None, content=body
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("update_community_doc", args, "改不了这份资料：%s" % exc)
        text = "已改写参考资料：%s（%s，%d 字）。" % (
            item["title"], item["filename"], item["char_count"]
        )
        self._log("update_community_doc", args, text, True)
        return text

    # ------------------------------------------------------- 技能产物与转发
    def list_skill_outputs(self, limit: int = 10) -> str:
        """列出这个项目里技能生成的文件（可下载、可转存、可转发）。"""
        args = {"limit": limit}
        try:
            count = max(1, min(int(limit or 10), 30))
        except (TypeError, ValueError):
            count = 10
        rows = self.repo.list_skill_outputs(self.project, count)
        if not rows:
            result = "这个项目还没有技能产出的文件。"
        else:
            result = "技能产出的文件：\n" + "\n".join(
                "- %s · %s（技能 %s，%d 字节，%s）" % (
                    row["id"], row["filename"], row.get("skill_name") or "",
                    int(row.get("bytes") or 0), (row.get("created_at") or "")[:16],
                )
                for row in rows
            )
        self._log("list_skill_outputs", args, result, True)
        return result

    def attach_skill_output_to_community(self, output_id: str, kind: str, title: str = "",
                                         task_id: str = "", draft_id: str = "") -> str:
        """把一份技能产物原样存进参考资料 / 成果库 / 草稿库。"""
        args = {"output_id": output_id, "kind": kind, "title": title}
        if not self.actor:
            return self._fail("attach_skill_output_to_community", args, "当前对话没有绑定成员身份。")
        try:
            row = self.repo.require_skill_output(output_id)
            if row.get("project_id") != self.project:
                raise KeyError("这个技能产物不属于当前项目")
            path = Path(row.get("path") or "")
            if not path.is_file():
                raise KeyError("这份技能产物的正文已经不在磁盘上")
            text = self._save_community_bytes(
                kind, filename=row["filename"], raw=path.read_bytes(),
                title=title or row["filename"], task_id=task_id, draft_id=draft_id,
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("attach_skill_output_to_community", args, "转存失败：%s" % exc)
        text = "技能产物 %s 已转存。%s" % (row["filename"], text)
        self._log("attach_skill_output_to_community", args, text, True)
        return text

    def list_received_files(self, limit: int = 10) -> str:
        """列出别人转发给我的文件。"""
        args = {"limit": limit}
        if not self.actor:
            return self._fail("list_received_files", args, "当前对话没有绑定成员身份。")
        if self.transfers is None:
            return self._fail("list_received_files", args, "文件转发服务没有接上。")
        rows = self.transfers.list(self.project, self.actor, box="inbox", limit=limit)
        if not rows:
            result = "还没有人给你转发文件。"
        else:
            result = "别人转发给你的文件：\n" + "\n".join(
                "- %s · %s（来自 %s，%s，%d 字节）" % (
                    row["id"], row["filename"], row.get("sender_name") or "",
                    (row.get("created_at") or "")[:16], int(row.get("size_bytes") or 0),
                )
                for row in rows
            )
        self._log("list_received_files", args, result, True)
        return result

    def send_file_to_members(self, recipients: str, source: str = "upload", item_id: str = "",
                             note: str = "", version: int = 0) -> str:
        """把文件转发给组长或组员。source 取 upload / doc / deliverable / draft / receipt / skill。"""
        args = {"recipients": recipients, "source": source, "item_id": item_id, "note": note}
        if not self.actor:
            return self._fail("send_file_to_members", args, "当前对话没有绑定成员身份。")
        if self.transfers is None:
            return self._fail("send_file_to_members", args, "文件转发服务没有接上。")
        source = (source or "upload").strip().lower()
        try:
            if source in {"upload", "attachment", "附件"}:
                rows = self.transfers.from_upload(
                    self.project, self.actor, item_id, recipients, note=note
                )
            elif source in {"skill", "skill_output", "技能", "技能产物"}:
                rows = self.transfers.from_skill_output(
                    self.project, self.actor, item_id, recipients, note=note
                )
            else:
                rows = self.transfers.from_community(
                    self.project, self.actor, source, item_id, recipients,
                    version=version, note=note,
                )
        except Exception as exc:  # noqa: BLE001
            return self._fail("send_file_to_members", args, "转发失败：%s" % exc)
        names = "、".join(row.get("recipient_name") or "" for row in rows)
        text = "已把 %s 转发给 %s（%d 人），对方会在共享对话与收件箱里看到下载入口。" % (
            rows[0]["filename"], names, len(rows)
        )
        self._log("send_file_to_members", args, text, True)
        return text

    # ----------------------------------------------------------- 项目流水
    def _ledger_ready(self, name: str, args: dict[str, Any]) -> str | None:
        if not self.actor:
            return self._fail(name, args, "当前对话没有绑定成员身份。")
        if self.ledger is None:
            return self._fail(name, args, "流水服务没有接上。")
        return None

    def list_ledger(self, limit: int = 20) -> str:
        """列出项目流水的最近记录与收支汇总。"""
        args = {"limit": limit}
        blocked = self._ledger_ready("list_ledger", args)
        if blocked:
            return blocked
        try:
            data = self.ledger.overview(self.project, self.actor)
        except Exception as exc:  # noqa: BLE001
            return self._fail("list_ledger", args, "读流水失败：%s" % exc)
        rows = data["entries"][: max(1, min(int(limit or 20), 50))]
        summary = data["summary"]
        lines = [
            "- %s · %s · %s 元 · %s · %s" % (
                row.get("occurred_on") or "", row.get("kind_label") or row.get("kind") or "",
                row.get("amount"), row.get("category") or "未分类", row.get("title") or "",
            )
            for row in rows
        ]
        text = "流水汇总：收入 %.2f 元，支出 %.2f 元，结余 %.2f 元，票据 %d 张。\n%s" % (
            summary["income"], summary["expense"], summary["balance"], summary["receipts"],
            ("\n".join(lines) if lines else "（还没有流水记录）"),
        )
        self._log("list_ledger", args, text[:800], True)
        return text

    def add_ledger_entry(self, kind: str, title: str, amount: str, category: str = "",
                         occurred_on: str = "", owner: str = "", note: str = "") -> str:
        """新增一笔流水。kind 取 expense（支出）或 income（收入）。"""
        args = {"kind": kind, "title": title, "amount": amount, "category": category, "owner": owner}
        blocked = self._ledger_ready("add_ledger_entry", args)
        if blocked:
            return blocked
        owner_id = None
        if owner and owner.strip() not in {"未指定", "none", "None"}:
            member = self._find_member(owner)
            if member is None:
                return self._fail("add_ledger_entry", args, "没有叫「%s」的成员。" % owner)
            owner_id = member["id"]
        try:
            row = self.ledger.add(self.project, self.actor, {
                "kind": kind, "title": title, "amount": amount, "category": category,
                "occurred_on": occurred_on, "owner_id": owner_id, "note": note,
            })
        except Exception as exc:  # noqa: BLE001
            return self._fail("add_ledger_entry", args, "记不进去：%s" % exc)
        text = "已记一笔%s：%s，%.2f 元（%s，%s）。" % (
            row.get("kind_label") or {"expense": "支出", "income": "收入"}.get(kind, kind),
            row["title"], row["amount_cents"] / 100,
            row.get("category") or "未分类", row.get("occurred_on") or "",
        )
        self._log("add_ledger_entry", args, text, True)
        return text

    def update_ledger_entry(self, entry_id: str, title: str = "", amount: str = "",
                            category: str = "", occurred_on: str = "", owner: str = "",
                            note: str = "") -> str:
        """修改一笔流水；只传要改的字段。"""
        args = {"entry_id": entry_id, "title": title, "amount": amount}
        blocked = self._ledger_ready("update_ledger_entry", args)
        if blocked:
            return blocked
        payload: dict[str, Any] = {}
        if title:
            payload["title"] = title
        if amount:
            payload["amount"] = amount
        if category:
            payload["category"] = category
        if occurred_on:
            payload["occurred_on"] = occurred_on
        if note:
            payload["note"] = note
        if owner:
            member = self._find_member(owner)
            if member is None:
                return self._fail("update_ledger_entry", args, "没有叫「%s」的成员。" % owner)
            payload["owner_id"] = member["id"]
        if not payload:
            return self._fail("update_ledger_entry", args, "没有要改的字段。")
        try:
            row = self.ledger.update(entry_id, self.actor, payload)
        except Exception as exc:  # noqa: BLE001
            return self._fail("update_ledger_entry", args, "改不了：%s" % exc)
        text = "已更新流水 %s：%s，%.2f 元。" % (
            row["id"], row["title"], row["amount_cents"] / 100
        )
        self._log("update_ledger_entry", args, text, True)
        return text

    def delete_ledger_entry(self, entry_id: str) -> str:
        """删除一笔流水（连同票据记录）。"""
        args = {"entry_id": entry_id}
        blocked = self._ledger_ready("delete_ledger_entry", args)
        if blocked:
            return blocked
        try:
            row = self.ledger._row(entry_id)
            self.ledger.delete(entry_id, self.actor)
        except Exception as exc:  # noqa: BLE001
            return self._fail("delete_ledger_entry", args, "删不掉：%s" % exc)
        text = "已删除流水：%s。" % (row.get("title") or entry_id)
        self._log("delete_ledger_entry", args, text, True)
        return text

    def attach_upload_receipt(self, entry_id: str, upload_id: str) -> str:
        """把我在对话里上传的票据挂到某笔流水上。"""
        args = {"entry_id": entry_id, "upload_id": upload_id}
        blocked = self._ledger_ready("attach_upload_receipt", args)
        if blocked:
            return blocked
        if self.uploads is None:
            return self._fail("attach_upload_receipt", args, "附件服务没有接上。")
        try:
            row, raw = self.uploads.raw(upload_id, project_id=self.project, owner_id=self.actor)
            receipt = self.ledger.attach_receipt(entry_id, self.actor, row["filename"], raw)
        except Exception as exc:  # noqa: BLE001
            return self._fail("attach_upload_receipt", args, "挂不上票据：%s" % exc)
        text = "已把 %s 挂到流水 %s 上（票据编号 %s）。" % (
            receipt["filename"], entry_id, receipt["id"]
        )
        self._log("attach_upload_receipt", args, text, True)
        return text

    def parse_ledger_upload(self, upload_id: str) -> str:
        """读一份流水表格或截图，识别成待入账的条目（只预览，不写账）。"""
        args = {"upload_id": upload_id}
        blocked = self._ledger_ready("parse_ledger_upload", args)
        if blocked:
            return blocked
        if self.uploads is None:
            return self._fail("parse_ledger_upload", args, "附件服务没有接上。")
        try:
            data = self.uploads.read(upload_id, project_id=self.project, owner_id=self.actor, limit=12000)
            rows, note = self.ledger.parse_import(
                data["filename"], data.get("text") or "", project_id=self.project
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("parse_ledger_upload", args, "识别失败：%s" % exc)
        if not rows:
            text = "没有从 %s 里识别出流水条目。%s" % (data["filename"], note or "")
        else:
            lines = [
                "%d. %s · %s · %s 元 · %s · %s" % (
                    index + 1, row.get("occurred_on") or "", row.get("kind_label") or "",
                    row.get("amount"), row.get("category") or "未分类", row.get("title") or "",
                )
                for index, row in enumerate(rows)
            ]
            text = "从 %s 识别出 %d 条（尚未入账，请用户逐条确认）：\n%s\n%s" % (
                data["filename"], len(rows), "\n".join(lines), note or "",
            )
        self._log("parse_ledger_upload", args, text[:1200], True)
        return text

    # ----------------------------------------------------------- 单条计划项
    def _plan_editor(self) -> PlanEditor:
        return PlanEditor(self.repo)

    def _plan_actor(self) -> str:
        return "agent:copilot:%s" % (self.role or "member")

    def add_plan_task(self, title: str, due: str = "", hours: float = 4, owner: str = "",
                      checks: str = "", depends_on: str = "", description: str = "", key: str = "") -> str:
        """在现有计划里新增一条任务（组长权限，直接写任务板，不会整份重排）。"""
        args = {"title": title, "due": due, "hours": hours, "owner": owner, "checks": checks, "depends_on": depends_on}
        if self.role != "leader" or not self.actor:
            return self._fail("add_plan_task", args, "只有组长可以改计划。")
        owner_id = None
        if owner and owner.strip() not in {"未分配", "不指定", "none", "None"}:
            member = self._find_member(owner)
            if member is None:
                return self._fail("add_plan_task", args, "没有叫「%s」的成员。" % owner)
            owner_id = member["id"]
        payload = {
            "manifest_key": key or "", "title": title, "description": description,
            "due_at": due or None, "estimated_hours": hours, "owner_id": owner_id,
            "acceptance_checks": checks, "depends_on": depends_on,
        }
        try:
            task = self._plan_editor().add(
                self.project, self.actor, payload, actor=self._plan_actor()
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("add_plan_task", args, "加不进计划：%s" % exc)
        text = "已加进任务板：%s「%s」（负责人 %s，截止 %s，%s 小时）。这是直接改动，不是待审批草稿。" % (
            task.get("manifest_key") or task["id"], task["title"], task.get("owner_id") or "未分配",
            task.get("due_at") or "未设截止", task.get("estimated_hours") or "?",
        )
        self._log("add_plan_task", args, text, True)
        return text

    def update_plan_task(self, task: str, title: str = "", due: str = "", hours: float = 0,
                         owner: str = "", checks: str = "", depends_on: str = "", description: str = "") -> str:
        """修改计划里的一条任务；只传要改的字段。"""
        args = {"task": task, "title": title, "due": due, "hours": hours, "owner": owner, "checks": checks}
        if self.role != "leader" or not self.actor:
            return self._fail("update_plan_task", args, "只有组长可以改计划。")
        found = self._find_task(task)
        if found is None:
            return self._fail("update_plan_task", args, "没有找到任务「%s」；先 list_tasks 看编号。" % task)
        payload: dict[str, Any] = {}
        if title.strip():
            payload["title"] = title.strip()
        if description.strip():
            payload["description"] = description.strip()
        if due.strip():
            payload["due_at"] = due.strip()
        if hours:
            payload["estimated_hours"] = hours
        if checks.strip():
            payload["acceptance_checks"] = checks
        if depends_on.strip():
            payload["depends_on"] = depends_on
        if owner.strip():
            if owner.strip() in {"未分配", "不指定", "none", "None"}:
                payload["owner_id"] = None
            else:
                member = self._find_member(owner)
                if member is None:
                    return self._fail("update_plan_task", args, "没有叫「%s」的成员。" % owner)
                payload["owner_id"] = member["id"]
        if not payload:
            return self._fail("update_plan_task", args, "没有给要改的字段。")
        try:
            updated = self._plan_editor().update(
                found["id"], self.actor, payload, actor=self._plan_actor()
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("update_plan_task", args, "改不了这条任务：%s" % exc)
        text = "已更新任务 %s「%s」：改了 %s。%s" % (
            updated.get("manifest_key") or updated["id"], updated["title"], "、".join(sorted(payload)),
            "改到验收要求时，原先的验收结论会退回重审。" if "acceptance_checks" in payload or "title" in payload else "",
        )
        self._log("update_plan_task", args, text, True)
        return text

    def drop_plan_task(self, task: str) -> str:
        """从计划里删除一条还没交过东西的任务。"""
        args = {"task": task}
        if self.role != "leader" or not self.actor:
            return self._fail("drop_plan_task", args, "只有组长可以改计划。")
        found = self._find_task(task)
        if found is None:
            return self._fail("drop_plan_task", args, "没有找到任务「%s」；先 list_tasks 看编号。" % task)
        try:
            result = self._plan_editor().drop(
                found["id"], self.actor, actor=self._plan_actor()
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("drop_plan_task", args, "删不掉这条任务：%s" % exc)
        text = "已从计划里删除 %s。" % (result.get("key") or found.get("manifest_key") or found["id"])
        self._log("drop_plan_task", args, text, True)
        return text

    def submit_task_artifact(self, task: str = "", upload_id: str = "", skill_output_id: str = "",
                             content: str = "", filename: str = "", note: str = "") -> str:
        """把自己的成果提交到任务提交区，同时进草稿库并通知组长审阅。"""
        args = {"task": task, "upload_id": upload_id, "skill_output_id": skill_output_id,
                "filename": filename, "note": note, "has_content": bool(content.strip())}
        if not self.submissions:
            return self._fail("submit_task_artifact", args, "当前没有作品提交服务。")
        if not self.actor:
            return self._fail("submit_task_artifact", args, "当前无法确定提交人身份，未提交。")
        found = self._find_task(task) if task.strip() else None
        if found is None and not task.strip():
            own = [t for t in self.repo.list_tasks(self.project) if t.get("owner_id") == self.actor]
            active = [t for t in own if t.get("status") in {"assigned", "in_progress", "needs_revision"}]
            if len(active) == 1:
                found = active[0]
        if found is None:
            return self._fail(
                "submit_task_artifact", args,
                "请说明要提交到哪条任务（先 list_tasks 看编号）；只能说清楚一条我才能提交。",
            )
        if found.get("owner_id") != self.actor:
            return self._fail("submit_task_artifact", args, "这条任务的负责人不是你，不能替你提交。")

        raw: bytes | None = None
        name = filename.strip()
        if upload_id.strip():
            if not self.uploads:
                return self._fail("submit_task_artifact", args, "当前没有对话附件服务。")
            try:
                row, raw = self.uploads.raw(upload_id.strip(), project_id=self.project, owner_id=self.actor)
            except Exception as exc:  # noqa: BLE001
                return self._fail("submit_task_artifact", args, "读不到这个附件：%s" % exc)
            name = name or row["filename"]
        elif skill_output_id.strip():
            try:
                row = self.repo.require_skill_output(skill_output_id.strip())
                path = Path(row["path"])
                if row.get("project_id") and row["project_id"] != self.project:
                    raise PermissionError("这个产物不属于当前项目")
                raw = path.read_bytes()
                name = name or row["filename"]
            except Exception as exc:  # noqa: BLE001
                return self._fail("submit_task_artifact", args, "读不到这个技能产物：%s" % exc)
        elif content.strip():
            raw = content.encode("utf-8")
            name = name or f"{(found.get('manifest_key') or found['id'])}-{found['title']}.md"
        else:
            return self._fail(
                "submit_task_artifact", args,
                "没有可提交的内容：请给 upload_id（对话附件）、skill_output_id（技能产物）或 content（文字）。",
            )
        try:
            result = self.submissions.submit_artifact(
                task_id=found["id"], member_id=self.actor, filename=name or "成果.md",
                kind="document", raw=raw, metadata={"note": note, "source": "agent"},
                note=note,
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("submit_task_artifact", args, "提交失败：%s" % exc)
        draft = result.get("draft") or {}
        draft_text = f"草稿库 v{draft.get('current_version')}" if draft else "草稿库（正文为空，仅登记）"
        text = (
            "已提交到 %s「%s」的提交区：%s；同时写进 %s，组长已收到审阅通知。"
            "组长验收通过后，Agent 才会把成果整理进成果库。"
            % (found.get("manifest_key") or found["id"], found["title"], name or "成果", draft_text)
        )
        self._log("submit_task_artifact", args, text, True)
        return text

    def tools(self) -> list:
        """The callables handed to the model."""
        return [
            self.send_shared_message,
            self.list_shared_messages,
            self.list_tasks,
            self.read_task_context,
            self.update_task_progress,
            self.request_assistance,
            self.list_skills,
            self.run_skill,
            self.list_mcp_tools,
            self.call_mcp_tool,
            self.propose_plan,
            self.list_agents,
            self.ask_agent,
            self.list_plugins,
            self.test_plugin,
            self.list_my_uploads,
            self.read_upload,
            self.list_community_files,
            self.read_community_file,
            self.save_text_to_community,
            self.attach_upload_to_community,
            self.add_plan_task,
            self.update_plan_task,
            self.drop_plan_task,
            self.update_community_doc,
            self.list_skill_outputs,
            self.attach_skill_output_to_community,
            self.list_received_files,
            self.send_file_to_members,
            self.list_ledger,
            self.add_ledger_entry,
            self.update_ledger_entry,
            self.delete_ledger_entry,
            self.attach_upload_receipt,
            self.parse_ledger_upload,
            self.submit_task_artifact,
        ]

    def read_tools(self) -> list:
        """Read-only subset: safe for agents that must never write on their own.

        The budget is enforced here rather than only asked for in the prompt:
        past the third call the tool answers with a stop notice so the model has
        to conclude, instead of grinding until the request limit cuts it off.
        """
        allowed = [self.list_tasks, self.read_task_context, self.list_members,
                   self.list_risks, self.list_artifacts]
        used = {"count": 0}
        wrapped = []
        for tool in allowed:
            wrapped.append(self._budgeted(tool, used))
        return wrapped

    def _budgeted(self, tool, used: dict[str, int]):
        # functools.wraps keeps __wrapped__, so inspect.signature still reports
        # the real argument schema to pydantic-ai's tool_plain.
        @functools.wraps(tool)
        def call(*args, **kwargs):
            used["count"] += 1
            if used["count"] > MAX_READ_CALLS:
                message = f"已经查过 {MAX_READ_CALLS} 次，请根据已查到的事实作答。"
                return self._fail(tool.__name__, kwargs, message)
            return tool(*args, **kwargs)

        return call


COPILOT_TOOL_NAMES = (
    "propose_plan",
    "send_shared_message",
    "list_shared_messages",
    "list_tasks",
    "read_task_context",
    "update_task_progress",
    "request_assistance",
    "list_skills",
    "run_skill",
    "list_mcp_tools",
    "call_mcp_tool",
    "list_agents",
    "ask_agent",
    "list_plugins",
    "test_plugin",
    "list_my_uploads",
    "read_upload",
    "list_community_files",
    "read_community_file",
    "save_text_to_community",
    "attach_upload_to_community",
    "add_plan_task",
    "update_plan_task",
    "drop_plan_task",
    "update_community_doc",
    "list_skill_outputs",
    "attach_skill_output_to_community",
    "list_received_files",
    "send_file_to_members",
    "list_ledger",
    "add_ledger_entry",
    "update_ledger_entry",
    "delete_ledger_entry",
    "attach_upload_receipt",
    "parse_ledger_upload",
    "submit_task_artifact",
)

# Agents that only judge or advise get the read-only set. They never write:
# every change to the board still goes through the service that owns it.
READ_TOOL_NAMES = (
    "list_tasks",
    "read_task_context",
    "list_members",
    "list_risks",
    "list_artifacts",
)


def build_read_tools(repo, *, project: str, run_id: str | None = None) -> list:
    """Read-only tools for agents that judge but must not act.

    Same toolbox, no identity: these agents describe the board, they never
    speak as a member or move a task.
    """
    return Toolbox(repo, project=project, actor=None, role="agent", run_id=run_id).read_tools()


def build_copilot_tools(repo, *, project: str, actor: str | None, role: str = "leader",
                        journal: list[dict[str, Any]] | None = None,
                        record: bool = True, run_id: str | None = None, skills=None, mcp=None, plans=None,
                        llm=None, community=None, uploads=None, ledger=None,
                        transfers=None, submissions=None) -> list:
    """Tools for the leader/member copilot, bound to one conversation."""
    return Toolbox(
        repo, project=project, actor=actor, role=role, journal=journal, record=record, run_id=run_id,
        skills=skills, mcp=mcp, plans=plans, llm=llm, community=community, uploads=uploads,
        ledger=ledger, transfers=transfers, submissions=submissions,
    ).tools()
