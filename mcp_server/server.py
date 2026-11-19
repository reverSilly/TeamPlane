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
BOUND_MEMBER_ID = os.getenv("TEAMPLANE_MEMBER_ID", "").strip()
BOUND_PROJECT_ID = os.getenv("TEAMPLANE_PROJECT_ID", "").strip()

mcp = FastMCP(
    "TeamPlane Agent Work",
    instructions=(
        "TeamPlane exposes minimum-sufficient context for a member's own tasks. "
        "Use evidence states, never infer effort or attitude. Large files should be "
        "uploaded outside MCP and referenced by URI via submit_artifact_uri."
    ),
)


def _resolve_member(member_id: str = "") -> str:
    if BOUND_MEMBER_ID:
        if member_id and member_id != BOUND_MEMBER_ID:
            raise PermissionError(
                f"MCP session is scoped to member {BOUND_MEMBER_ID}; cannot act as {member_id}"
            )
        return BOUND_MEMBER_ID
    if not member_id:
        raise ValueError("member_id is required when TEAMPLANE_MEMBER_ID is not set")
    return member_id


def _resolve_project(project_id: str = "") -> str:
    if BOUND_PROJECT_ID:
        if project_id and project_id != BOUND_PROJECT_ID:
            raise PermissionError(
                f"MCP session is scoped to project {BOUND_PROJECT_ID}; cannot access {project_id}"
            )
        return BOUND_PROJECT_ID
    if not project_id:
        raise ValueError("project_id is required when TEAMPLANE_PROJECT_ID is not set")
    return project_id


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
    """Return the bound project/member identity for this MCP session."""
    return {
        "api_url": API_URL,
        "member_id": BOUND_MEMBER_ID or None,
        "project_id": BOUND_PROJECT_ID or None,
        "scoped": bool(BOUND_MEMBER_ID),
    }


@mcp.tool()
def get_my_tasks(project_id: str = "", member_id: str = "") -> Any:
    """Get only the tasks and disclosures visible to this member."""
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
    """Pull acceptance criteria, contracts and upstream summaries for one task."""
    return _request("GET", f"/api/tasks/{task_id}/context")


@mcp.tool()
def get_dependency_contract(task_id: str) -> Any:
    """Read the interface contracts relevant to a task."""
    payload = _request("GET", f"/api/tasks/{task_id}/context")
    if isinstance(payload, dict) and "error" not in payload:
        return {
            "task_id": task_id,
            "contracts": payload.get("contracts", []),
            "upstream": payload.get("upstream", []),
        }
    return payload


@mcp.tool()
def submit_artifact_snapshot(
    task_id: str,
    filename: str,
    content: str,
    member_id: str = "",
    kind: str = "document",
    metadata: dict[str, Any] | None = None,
) -> Any:
    """Submit a text snapshot. Use submit_artifact_uri for large or binary files."""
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
def submit_artifact_uri(
    task_id: str,
    filename: str,
    external_uri: str,
    member_id: str = "",
    kind: str = "link",
    metadata: dict[str, Any] | None = None,
) -> Any:
    """Register a large or external artifact by URI without pushing bytes over MCP."""
    resolved_member = _resolve_member(member_id)
    return _request(
        "POST",
        f"/api/tasks/{task_id}/artifacts",
        json={
            "member_id": resolved_member,
            "filename": filename,
            "external_uri": external_uri,
            "kind": kind,
            "metadata": metadata or {},
        },
    )


@mcp.tool()
def declare_blocker(
    task_id: str, summary: str, member_id: str = "", needs_help_with: str = ""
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


@mcp.tool()
def request_assistance(
    task_id: str, member_id: str, summary: str, needs_help_with: str = ""
) -> Any:
    """Deprecated alias for declare_blocker."""
    return declare_blocker(
        task_id=task_id,
        summary=summary,
        member_id=member_id,
        needs_help_with=needs_help_with,
    )


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
