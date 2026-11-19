from __future__ import annotations

import json
from typing import Any

from app.agents.llm import LLMClient
from app.agents.prompts import COPILOT_SYSTEM
from app.services.dashboard import DashboardService


class CopilotService:
    """Project-grounded multi-turn Q&A with append-only chat_turns history."""

    def __init__(self, dashboard: DashboardService, llm: LLMClient):
        self.dashboard = dashboard
        self.llm = llm

    def history(self, project_id: str, scope: str = "leader", limit: int = 20) -> list[dict[str, Any]]:
        self.dashboard.repo.require_project(project_id)
        return self.dashboard.repo.list_chat_turns(project_id, scope, limit=limit)

    @staticmethod
    def _format_history(turns: list[dict[str, Any]]) -> str:
        if not turns:
            return ""
        lines = []
        for t in turns[-8:]:
            lines.append(f"用户：{t['question']}\n助手：{t['reply']}")
        return "最近多轮对话记录：\n" + "\n---\n".join(lines) + "\n\n"

    def leader_reply(self, project_id: str, message: str) -> dict[str, Any]:
        data = self.dashboard.leader(project_id)
        recent = self.dashboard.repo.list_chat_turns(project_id, "leader", limit=8)
        compact = {
            "project": data["project"],
            "counts": data["counts"],
            "tasks": [
                {
                    "title": task["title"],
                    "owner": task["owner_name"],
                    "status": task["status"],
                    "release_policy": task.get("release_policy", "auto_pass"),
                    "due_at": task["due_at"],
                    "latest_artifact": (
                        task["latest_artifact"]["filename"]
                        if task["latest_artifact"]
                        else None
                    ),
                    "latest_evidence": (
                        {
                            "state": task["latest_evidence"]["state"],
                            "summary": task["latest_evidence"]["summary"],
                        }
                        if task["latest_evidence"]
                        else None
                    ),
                }
                for task in data["tasks"]
            ],
            "risks": [
                {"level": risk["level"], "kind": risk["kind"], "summary": risk["summary"]}
                for risk in data["risks"]
            ],
            "pending_replans": data["pending_replans"],
        }
        if not self.llm.enabled:
            reply_text = "当前未配置可用模型，请在项目看板或人工审核台中直接查看任务状态与产物。"
            mode = "manual"
        else:
            reply = self.llm.text(
                system=COPILOT_SYSTEM,
                user=(
                    "以下是从控制平面读取的结构化事实，不能编造额外进度：\n"
                    f"{json.dumps(compact, ensure_ascii=False)}\n\n"
                    f"{self._format_history(recent)}"
                    f"Leader 的问题：{message}\n"
                    "请用 3-5 句话回答，先给事实，再给需要决策的选项。"
                ),
            )
            reply_text = reply or "模型暂未返回有效回复，请在看板中直接查看最新状态。"
            mode = "llm" if reply else "manual"

        turn = self.dashboard.repo.add_chat_turn(
            project_id=project_id,
            scope="leader",
            question=message,
            reply=reply_text,
            mode=mode,
        )
        return {
            "turn_id": turn["id"],
            "reply": reply_text,
            "grounded": True,
            "mode": mode,
        }

    def member_reply(self, project_id: str, member_id: str, message: str) -> dict[str, Any]:
        data = self.dashboard.member(project_id, member_id)
        recent = self.dashboard.repo.list_chat_turns(project_id, member_id, limit=8)
        compact = {
            "member": data["member"],
            "project": data["project"],
            "tasks": [
                {
                    "title": task["title"],
                    "description": task["description"],
                    "status": task["status"],
                    "due_at": task["due_at"],
                    "acceptance_criteria": task["acceptance_criteria"],
                    "upstream_context": task.get("upstream_context", []),
                    "latest_evidence": (
                        {
                            "state": task["latest_evidence"]["state"],
                            "summary": task["latest_evidence"]["summary"],
                        }
                        if task["latest_evidence"]
                        else None
                    ),
                    "upstream": task["upstream"],
                }
                for task in data["tasks"]
            ],
            "project_tasks": [
                {
                    "key": task["manifest_key"],
                    "title": task["title"],
                    "owner": task["owner_name"],
                    "status": task["status"],
                    "latest_artifact": (
                        task["latest_artifact"]["filename"]
                        if task["latest_artifact"]
                        else None
                    ),
                }
                for task in data.get("project_tasks", [])
            ],
            "notices": [item["message"] for item in data["interventions"][:3]],
        }
        if not self.llm.enabled:
            reply_text = "当前未配置可用模型，请直接查看你的任务卡片与全局进展列表。"
            mode = "manual"
        else:
            reply = self.llm.text(
                system=COPILOT_SYSTEM,
                user=(
                    "以下是该成员可见的项目上下文：\n"
                    f"{json.dumps(compact, ensure_ascii=False)}\n\n"
                    f"{self._format_history(recent)}"
                    f"成员的问题：{message}\n"
                    "请用 2-4 句话回答，只给最小下一步，不给压力。"
                ),
            )
            reply_text = reply or "模型暂未返回有效回复，请直接查看任务卡片与全局进展。"
            mode = "llm" if reply else "manual"

        turn = self.dashboard.repo.add_chat_turn(
            project_id=project_id,
            scope=member_id,
            question=message,
            reply=reply_text,
            mode=mode,
        )
        return {
            "turn_id": turn["id"],
            "reply": reply_text,
            "grounded": True,
            "mode": mode,
        }
