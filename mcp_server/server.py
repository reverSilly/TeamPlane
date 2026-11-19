from __future__ import annotations

import os
from typing import Any

import httpx

try:  # MCP 1.x
    from mcp.server.fastmcp import FastMCP
except ImportError:  # MCP 2.x renamed FastMCP to MCPServer
    from mcp.server import MCPServer as FastMCP

API_URL = os.getenv("TEAMPLANE_API_URL", "http://127.0.0.1:8000").rstrip("/")
TIMEOUT = float(os.getenv("TEAMPLANE_MCP_TIMEOUT", "20"))
BOUND_PROJECT_ID = os.getenv("TEAMPLANE_PROJECT_ID", "").strip()
BOUND_MEMBER_ID = os.getenv("TEAMPLANE_MEMBER_ID", "").strip()

mcp = FastMCP(
    "TeamPlane Agent Work",
    instructions=(
        "TeamPlane exposes full-project visibility and real-time Layer 2 execution "
        "state synchronized via DAG hooks. Large or binary files can be uploaded "
        "via the Web UI multipart endpoint."
    ),
)


def _resolve_project(project_id: str) -> str:
    return project_id.strip() or BOUND_PROJECT_ID


def _resolve_member(member_id: str) -> str:
    if BOUND_MEMBER_ID and member_id.strip() and member_id.strip() != BOUND_MEMBER_ID:
        raise PermissionError("session is bound to a different member")
    return member_id.strip() or BOUND_MEMBER_ID


def _request(method: str, path: str, **kwargs: Any) -> Any:
    with httpx.Client(timeout=TIMEOUT) as client:
        response = client.request(method, f"{API_URL}{path}", **kwargs)
        if response.status_code >= 400:
            return {
                "error": response.status_code,
                "detail": response.text[:1000],
            }
        return response.json()


@mcp.tool()
def whoami() -> dict[str, Any]:
    """Return the bound member/project identity for this MCP session."""
    return {
        "project_id": BOUND_PROJECT_ID or None,
        "member_id": BOUND_MEMBER_ID or None,
        "scoped": bool(BOUND_MEMBER_ID),
    }


@mcp.tool()
def get_my_tasks(project_id: str = "", member_id: str = "") -> Any:
    """Get member tasks along with full-project tasks, statuses, and upstream hook snapshots."""
    resolved_project = _resolve_project(project_id)
    resolved_member = _resolve_member(member_id)
    return _request(
        "GET", f"/api/projects/{resolved_project}/members/{resolved_member}/workspace"
    )


@mcp.tool()
def list_my_messages(
    project_id: str = "", member_id: str = "", unread_only: bool = True
) -> Any:
    """Read private interventions and member-visible notices for this member."""
    resolved_project = _resolve_project(project_id)
    resolved_member = _resolve_member(member_id)
    return _request(
        "GET",
        f"/api/projects/{resolved_project}/members/{resolved_member}/messages",
        params={"unread_only": unread_only},
    )


@mcp.tool()
def ack_message(intervention_id: str, member_id: str = "", note: str = "") -> Any:
    """Acknowledge a message after relaying or handling it with the member."""
    resolved_member = _resolve_member(member_id)
    return _request(
        "POST",
        f"/api/interventions/{intervention_id}/ack",
        json={"member_id": resolved_member, "note": note},
    )


@mcp.tool()
def pull_task_context(task_id: str) -> Any:
    """Pull Layer 1 criteria/contracts and Layer 2 upstream hook context for one task."""
    return _request("GET", f"/api/tasks/{task_id}/context")


@mcp.tool()
def get_dependency_contract(task_id: str) -> Any:
    """Read the interface contracts, release policy, and upstream hook snapshots for a task."""
    payload = _request("GET", f"/api/tasks/{task_id}/context")
    if isinstance(payload, dict) and "error" not in payload:
        return {
            "task_id": task_id,
            "release_policy": payload.get("release_policy", "auto_pass"),
            "contracts": payload.get("contracts", []),
            "upstream": payload.get("upstream", []),
            "upstream_context": payload.get("upstream_context", []),
        }
    return payload


@mcp.tool()
def submit_artifact_snapshot(
    task_id: str,
    member_id: str,
    filename: str,
    content: str,
    kind: str = "document",
    metadata: dict[str, Any] | None = None,
) -> Any:
    """Submit a text snapshot. Use Web UI multipart upload for arbitrary binary files."""
    resolved_member = _resolve_member(member_id)
    return _request(
        "POST",
        f"/api/tasks/{task_id}/artifacts",
        json={
            "member_id": resolved_member,
            "filename": filename,
            "content": content,
            "kind": kind,
            "metadata": metadata or {},
        },
    )


@mcp.tool()
def request_assistance(
    task_id: str, member_id: str, summary: str, needs_help_with: str = ""
) -> Any:
    """Record a member-confirmed blocker; never use this to infer attitude."""
    resolved_member = _resolve_member(member_id)
    return _request(
        "POST",
        f"/api/tasks/{task_id}/blockers",
        json={
            "member_id": resolved_member,
            "summary": summary,
            "needs_help_with": needs_help_with,
        },
    )


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
