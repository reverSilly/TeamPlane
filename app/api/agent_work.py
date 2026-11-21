from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from app.agents.registry import list_agents
from app.services.agent_tools import COPILOT_TOOL_NAMES

router = APIRouter(prefix="/api/agent-work", tags=["agent-work"])

AGENT_TOOLS = [
    {"name":"list_my_messages", "method":"GET", "path":"/api/projects/{project_id}/members/{member_id}/messages",
     "purpose":"读取当前身份的协作消息和提醒。"},
    {"name":"ack_message", "method":"POST", "path":"/api/interventions/{notice_id}/ack",
     "purpose":"将本人收到的提醒设为已读。"},
    {
        "name": "get_my_tasks",
        "method": "GET",
        "path": "/api/projects/{project_id}/members/{member_id}/workspace",
        "purpose": "返回本人任务、全组任务状态概览以及与本人相关的披露。",
    },
    {
        "name": "pull_task_context",
        "method": "GET",
        "path": "/api/tasks/{task_id}/context",
        "purpose": "返回最小充分上下文：验收项、契约与上游摘要。",
    },
    {
        "name": "get_dependency_contract",
        "method": "GET",
        "path": "/api/tasks/{task_id}/context",
        "purpose": "从 task context 的 contracts 字段读取接口字段。",
    },
    {
        "name": "submit_artifact",
        "method": "POST",
        "path": "/api/tasks/{task_id}/artifacts",
        "purpose": "提交 URI 或文本快照；大文件应上传对象存储后只传 URI。",
    },
    {
        "name": "request_assistance",
        "method": "POST",
        "path": "/api/tasks/{task_id}/blockers",
        "purpose": "由成员确认阻塞，不由 Agent 推断态度。",
    },
    {
        "name": "send_shared_message",
        "method": "POST",
        "path": "/api/projects/{project_id}/members/{member_id}/messages",
        "purpose": "向某位成员或全组发一条共享消息；内容需通过沟通规则校验。",
    },
    {
        "name": "list_shared_messages",
        "method": "GET",
        "path": "/api/projects/{project_id}/members/{member_id}/messages",
        "purpose": "读取本人可见的共享对话。",
    },
    {
        "name": "update_task_progress",
        "method": "POST",
        "path": "/api/tasks/{task_id}/progress",
        "purpose": "写一句进展说明，进度条与看板随之更新。",
    },
]

# The native toolset the copilot agents can call themselves, through Pydantic AI.
# It overlaps AGENT_TOOLS but is not identical: a couple of these (progress notes,
# task lookup) are deliberately agent-only conveniences with no public route.
COPILOT_AGENT_TOOLS = [
    {"name": name, "surface": "native tool call (copilot_leader / copilot_member)"}
    for name in COPILOT_TOOL_NAMES
]


@router.get("/tools")
def tools(request: Request) -> dict[str, Any]:
    return {
        "protocol": "TeamPlane Agent Work v0.1",
        "transport": "HTTP now; MCP adapter in mcp_server/server.py",
        "tools": AGENT_TOOLS,
        "copilot_tools": COPILOT_AGENT_TOOLS,
        "boundaries": {
            "context": "minimum sufficient, not maximum available",
            "artifacts": "URI + hash + version; avoid moving large files through MCP",
            "webhooks": "event notification only; agents still pull with authorization",
            "human_review": "agent conclusions are evidence, not automatic personnel decisions",
        },
    }

@router.get("/agents")
def agents() -> dict[str, Any]:
    """What every model-backed agent is allowed to do, straight from the registry.

    This exists because "the agent did something odd" is otherwise unanswerable:
    the UI and the design doc read the same declaration the services execute.
    """

    specs = list_agents()
    return {
        "agents": specs,
        "count": len(specs),
        "wired": sum(1 for spec in specs if spec["wired"]),
        "note": "wired=false 的条目是尚未接线的规划项，注册表不把它当作可用能力。",
    }
