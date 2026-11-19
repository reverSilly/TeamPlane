from __future__ import annotations

import json
from typing import Any

from app.agents.llm import LLMClient
from app.agents.prompts import COPILOT_SYSTEM
from app.services.dashboard import DashboardService


class CopilotService:
    """Built-in role copilots. External agents can use the same data boundaries."""

    def __init__(self, dashboard: DashboardService, llm: LLMClient):
        self.dashboard = dashboard
        self.llm = llm

    def leader_reply(self, project_id: str, message: str) -> dict[str, Any]:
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
        fallback = self._leader_fallback(compact)
        if not self.llm.enabled:
            return {"reply": fallback, "grounded": True, "mode": "rules"}
        reply = self.llm.text(
            system=COPILOT_SYSTEM,
            user=(
                "以下是从控制平面读取的结构化事实，不能编造额外进度：\n"
                f"{json.dumps(compact, ensure_ascii=False)}\n\n"
                f"Leader 的问题：{message}\n"
                "请用 3-5 句话回答，先给事实，再给一个需要决策的选项。"
            ),
        )
        return {
            "reply": reply or fallback,
            "grounded": True,
            "mode": "llm" if reply else "rules",
        }

    def member_reply(self, project_id: str, member_id: str, message: str) -> dict[str, Any]:
        data = self.dashboard.member(project_id, member_id)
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
                    "latest_evidence": {
                        "state": task["latest_evidence"]["state"],
                        "summary": task["latest_evidence"]["summary"],
                    }
                    if task["latest_evidence"]
                    else None,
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
                    "latest_artifact": task["latest_artifact"]["filename"]
                    if task["latest_artifact"]
                    else None,
                }
                for task in data.get("project_tasks", [])
            ],
            "notices": [item["message"] for item in data["interventions"][:3]],
        }
        fallback = self._member_fallback(compact)
        if not self.llm.enabled:
            return {"reply": fallback, "grounded": True, "mode": "rules"}
        reply = self.llm.text(
            system=COPILOT_SYSTEM,
            user=(
                "以下是该成员可见的项目上下文：\n"
                f"{json.dumps(compact, ensure_ascii=False)}\n\n"
                f"成员的问题：{message}\n"
                "请用 2-4 句话回答，只给最小下一步，不给压力。"
            ),
        )
        return {
            "reply": reply or fallback,
            "grounded": True,
            "mode": "llm" if reply else "rules",
        }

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
        if not data["tasks"]:
            return "当前没有分配给你的任务。如果这与预期不符，请让 Leader 检查分工。"
        task = data["tasks"][0]
        evidence = task.get("latest_evidence")
        if evidence and evidence["state"] == "revise_requested":
            return (
                f"你最需要处理的是「{task['title']}」的审读反馈：{evidence['summary']} "
                "先补一个可验证的最小版本即可，不需要一次做完。"
            )
        return (
            f"你的当前任务是「{task['title']}」，截止 {task['due_at'] or '未设置'}。"
            "建议先上传一个最小可检查产物（任意文件或文本草稿），系统会更新审读意见。"
        )
