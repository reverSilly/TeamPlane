"""SSE endpoints for the long-answer agents.

Every route here returns text/event-stream and never buffers: the browser gets
the first thinking token in well under a second instead of staring at a spinner
for the 15-40 seconds a real model answer takes.

The blocking twins of these routes stay in place. That is deliberate: scripted
clients and the MCP tools cannot consume a stream, and keeping both paths on the
same CopilotService.prepare_answer() means they answer with the same facts.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.schemas import CopilotMessage

router = APIRouter(prefix="/api", tags=["stream"])

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    # Nginx buffers proxied responses by default, which would defeat streaming
    # entirely once this is deployed behind a reverse proxy.
    "X-Accel-Buffering": "no",
}


class WorkspaceAssistRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=6000)
    task_id: str | None = None


class GradeStreamRequest(BaseModel):
    assignment_id: str
    submission_id: str
    member_version: bool = True


def ctx(request: Request):
    return request.app.state.ctx


def _stream(generator) -> StreamingResponse:
    """Wrap a generator so a failed setup still reaches the browser as an event.

    By the time the generator body runs, the 200 and the SSE headers are already
    on the wire, so an exception raised there cannot become a 404 or a 400 --
    FastAPI would just break the connection and the UI would show an empty
    answer. Turning it into an error frame keeps the failure legible.
    """

    async def guarded():
        from app.services.streaming import sse

        try:
            async for frame in generator:
                yield frame
        except (KeyError, ValueError, PermissionError) as exc:
            message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            yield sse({"type": "error", "kind": "request", "message": str(message)})
        except Exception as exc:  # noqa: BLE001 - the stream must always end cleanly
            yield sse({"type": "error", "kind": "unexpected", "message": str(exc)[:400]})

    return StreamingResponse(guarded(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/projects/{project_id}/copilot/stream")
def leader_copilot_stream(project_id: str, body: CopilotMessage, request: Request):
    return _stream(
        ctx(request).streaming.copilot_stream(
            project_id=project_id,
            role="leader",
            message=body.message,
            request_id=body.request_id,
            show_thinking=body.show_thinking,
            deep=body.deep,
            use=body.use,
            uploads=body.uploads,
        )
    )


@router.post("/projects/{project_id}/members/{member_id}/copilot/stream")
def member_copilot_stream(project_id: str, member_id: str, body: CopilotMessage, request: Request):
    return _stream(
        ctx(request).streaming.copilot_stream(
            project_id=project_id,
            role="member",
            message=body.message,
            request_id=body.request_id,
            member_id=member_id,
            show_thinking=body.show_thinking,
            deep=body.deep,
            use=body.use,
            uploads=body.uploads,
        )
    )


@router.post("/projects/{project_id}/members/{member_id}/workspace/assist/stream")
def workspace_assist_stream(
    project_id: str, member_id: str, body: WorkspaceAssistRequest, request: Request
):
    return _stream(
        ctx(request).streaming.workspace_assist_stream(
            project_id=project_id,
            member_id=member_id,
            instruction=body.instruction,
            task_id=body.task_id,
        )
    )


@router.post("/assignments/{assignment_id}/grade/stream")
def grade_stream(assignment_id: str, body: GradeStreamRequest, request: Request):
    """Teacher-side grading draft. Reference only, never a score."""
    return _stream(
        ctx(request).streaming.grade_stream(
            assignment_id=assignment_id,
            submission_id=body.submission_id,
            member_version=body.member_version,
        )
    )


@router.get("/projects/{project_id}/streams")
def list_streams(project_id: str, request: Request, limit: int = 20) -> dict[str, Any]:
    repo = ctx(request).repo
    return {"runs": repo.list_stream_runs(project_id, limit=max(1, min(limit, 50)))}


@router.get("/projects/{project_id}/streams/{run_id}")
def get_stream(project_id: str, run_id: str, request: Request) -> dict[str, Any]:
    repo = ctx(request).repo
    run = repo.require_stream_run(run_id)
    if run["project_id"] != project_id:
        raise PermissionError("这条流式记录不属于当前项目")
    return run