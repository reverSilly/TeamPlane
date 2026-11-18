from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/agent-work", tags=["agent-work"])

AGENT_TOOLS = [
    {
        "name": "get_my_tasks",
        "method": "GET",
        "path": "/api/projects/{project_id}/members/{member_id}/workspace",
        "purpose": "只返回该成员的任务、必要上下文和可见披露。",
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
]


@router.get("/tools")
def tools(request: Request) -> dict[str, Any]:
    return {
        "protocol": "TeamPlane Agent Work v0.1",
        "transport": "HTTP now; MCP adapter in mcp_server/server.py",
        "tools": AGENT_TOOLS,
        "boundaries": {
            "context": "minimum sufficient, not maximum available",
            "artifacts": "URI + hash + version; avoid moving large files through MCP",
            "webhooks": "event notification only; agents still pull with authorization",
            "human_review": "agent conclusions are evidence, not automatic personnel decisions",
        },
    }
