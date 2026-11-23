"""A streamed answer must arrive incrementally and must not half-commit.

Two properties are worth a test and nothing else is: the frames come out in the
order a user can follow (thinking before text, done last), and a generation that
breaks midway leaves no chat turn behind. A stream that quietly saves a broken
answer is worse than one that fails, because the member sees a truncated reply
in their history and cannot tell it apart from a real one.
"""
from __future__ import annotations

import json
import logging

from fastapi.testclient import TestClient
from pydantic_ai.models.function import FunctionModel

from app.config import Settings
from app.main import create_app
from app.services.llm_runtime import StreamEvent


def _demo(tmp_path, name):
    settings = Settings(
        db_path=tmp_path / f"{name}.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=True,
        llm_api_key=None,
        llm_show_reasoning=True,
    )
    return create_app(settings)


def _frames(response) -> list[dict]:
    events = []
    for line in response.text.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload:
            events.append(json.loads(payload))
    return events


def _leader_id(app) -> str:
    members = app.state.ctx.repo.list_members(app.state.ctx.repo.list_projects()[0]["id"])
    return next(m["id"] for m in members if m["role"] == "leader")


def _project_id(app) -> str:
    return app.state.ctx.repo.list_projects()[0]["id"]


def test_stream_sends_thinking_then_text_then_done(tmp_path, monkeypatch):
    app = _demo(tmp_path, "stream_ok")
    calls: list[str] = []

    class FakeRuntime:
        async def stream(self, **kwargs):
            calls.append(kwargs["user"])
            yield StreamEvent("thinking", text="先看 T2 的契约。")
            yield StreamEvent("text", text="陈可的")
            yield StreamEvent("text", text="图表脚本读不到字段，")
            yield StreamEvent("text", text="建议先要对齐的字段映射。")
            yield StreamEvent("final", data="陈可的图表脚本读不到字段，建议先要对齐的字段映射。")

    app.state.ctx.llm._runtime = FakeRuntime()  # noqa: SLF001 - deliberate test seam

    lead = _leader_id(app)
    project = _project_id(app)
    with TestClient(app) as client:
        response = client.post(
            f"/api/projects/{project}/copilot/stream",
            json={"message": "现在最该处理什么？"},
        )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _frames(response)
    kinds = [e["type"] for e in events]
    assert kinds[0] == "start"
    assert kinds[-1] == "done"
    assert kinds.index("thinking") < kinds.index("text")
    text = "".join(e.get("delta") or e.get("text") or "" for e in events if e["type"] == "text")
    assert text == "陈可的图表脚本读不到字段，建议先要对齐的字段映射。"
    assert calls, "模型必须真的被调用"

    runs = app.state.ctx.repo.list_stream_runs(project)
    assert runs and runs[0]["status"] == "done"
    turns = app.state.ctx.repo.list_members and client.get(
        f"/api/projects/{project}/members/{lead}/conversation"
    ).json()["turns"]
    assert turns and "字段映射" in turns[-1]["reply"]
    assert turns[-1]["mode"] == "llm"


def test_stream_failure_emits_error_and_saves_nothing(tmp_path):
    app = _demo(tmp_path, "stream_fail")

    class BrokenRuntime:
        async def stream(self, **kwargs):
            yield StreamEvent("thinking", text="开始分析…")
            yield StreamEvent("text", text="这份产物的字段名")
            raise RuntimeError("simulated endpoint disconnect mid-stream")

    app.state.ctx.llm._runtime = BrokenRuntime()  # noqa: SLF001 - deliberate test seam

    lead = _leader_id(app)
    project = _project_id(app)
    with TestClient(app) as client:
        response = client.post(
            f"/api/projects/{project}/copilot/stream",
            json={"message": "现在最该处理什么？"},
        )
        assert response.status_code == 200
        events = _frames(response)
        kinds = [e["type"] for e in events]
        assert kinds.count("error") == 1
        assert "done" not in kinds
        # Text deltas do reach the browser as they arrive -- that is the whole
        # point of streaming -- so the guarantee is not "nothing was displayed".
        # It is that the error frame replaces the partial answer and that
        # nothing about it is persisted.
        assert events[-1]["type"] == "error"

        turns = client.get(f"/api/projects/{project}/members/{lead}/conversation").json()["turns"]
    assert turns == [], "中断的生成不能落成一条对话记录"
    runs = app.state.ctx.repo.list_stream_runs(project)
    assert runs[0]["status"] == "error"


def test_stream_without_a_model_falls_back_to_manual_mode(tmp_path):
    app = _demo(tmp_path, "stream_manual")
    lead = _leader_id(app)
    project = _project_id(app)
    with TestClient(app) as client:
        response = client.post(
            f"/api/projects/{project}/copilot/stream",
            json={"message": "现在最该处理什么？"},
        )
    events = _frames(response)
    assert events[0]["mode"] == "manual"
    assert events[-1]["type"] == "done"
    assert events[-1]["mode"] == "manual"
    assert any(e["type"] == "text" for e in events)


def test_streamed_copilot_replays_a_repeated_request_id(tmp_path):
    app = _demo(tmp_path, "stream_replay")

    class SlowRuntime:
        async def stream(self, **kwargs):
            yield StreamEvent("text", text="这件事的下一步是先对齐字段名。")

    app.state.ctx.llm._runtime = SlowRuntime()  # noqa: SLF001 - deliberate test seam

    project = _project_id(app)
    with TestClient(app) as client:
        first = _frames(client.post(
            f"/api/projects/{project}/copilot/stream",
            json={"message": "下一步做什么？", "request_id": "req-fixed-1"},
        ))
        second = _frames(client.post(
            f"/api/projects/{project}/copilot/stream",
            json={"message": "下一步做什么？", "request_id": "req-fixed-1"},
        ))
    assert first[-1]["type"] == "done"
    assert second[-1]["type"] == "done"
    assert second[-1].get("replayed") is True


def test_thinking_can_be_turned_off_and_deep_selects_the_reasoning_model(tmp_path):
    """Both toggles are per-question choices, so they must reach the runtime.

    Hiding the reasoning pane is what a demo wants; using the reasoning model
    is what a hard question wants. Neither should require editing .env.
    """
    app = _demo(tmp_path, "stream_toggles")
    seen: list[dict] = []

    class CapturingRuntime:
        async def stream(self, **kwargs):
            seen.append(kwargs)
            yield StreamEvent("thinking", text="这段思考不该出现。")
            yield StreamEvent("text", text="这是回答。")

    app.state.ctx.llm._runtime = CapturingRuntime()  # noqa: SLF001 - deliberate test seam
    project = _project_id(app)
    with TestClient(app) as client:
        events = _frames(client.post(
            f"/api/projects/{project}/copilot/stream",
            json={"message": "下一步做什么？", "show_thinking": False, "deep": True},
        ))
    assert seen, "模型必须真的被调用"
    assert seen[0]["show_thinking"] is False
    assert seen[0]["model_name"] == app.state.ctx.settings.reasoning_model
    assert not [e for e in events if e["type"] == "thinking"]


def test_abandoned_stream_is_closed_as_an_error(tmp_path):
    """A browser that walks away mid-answer must not leave a live-looking run.

    stream_runs.status stays "running" unless something closes it. A reload
    would then show a run that looks like it is still generating, and the
    audit trail would claim an answer that never finished. GeneratorExit is
    the only signal we get, so it has to do the closing.
    """
    app = _demo(tmp_path, "stream_abandon")

    class HangingRuntime:
        async def stream(self, **kwargs):
            yield StreamEvent("text", text="这件事")
            yield StreamEvent("text", text="还没说完")
            raise AssertionError("the generator should be closed before this point")

    app.state.ctx.llm._runtime = HangingRuntime()  # noqa: SLF001 - deliberate test seam
    project = _project_id(app)
    streaming = app.state.ctx.streaming

    async def _abandon() -> list[str]:
        agen = streaming._run(  # noqa: SLF001 - targeted at the disconnect guard
            project_id=project,
            owner=None,
            kind="leader_copilot",
            system="测试",
            prompt="{}",
            prepared=None,
            context_report={},
            request={"message": "现在最该处理什么？"},
            persist=False,
        )
        first = await agen.__anext__()
        assert json.loads(first[5:].strip())["type"] == "start"
        await agen.aclose()
        return []

    import asyncio

    asyncio.run(_abandon())
    runs = app.state.ctx.repo.list_stream_runs(project)
    assert runs, "run 记录必须存在"
    assert runs[0]["status"] == "error"
    assert runs[0]["error"] == "client_disconnected"
    assert runs[0]["reply"] == ""

def test_real_failed_tool_is_logged_once_with_its_stream(tmp_path):
    app = _demo(tmp_path, "stream_tool_failure")
    project = _project_id(app)

    class Runtime:
        async def stream(self, **kwargs):
            tool = next(tool for tool in kwargs["tools"] if tool.__name__ == "read_task_context")
            result = tool("缺席的任务")
            assert "没有找到" in result
            yield StreamEvent("tool_result", name="read_task_context", text=result)
            yield StreamEvent("text", text="请核对任务名称。")

    app.state.ctx.llm._runtime = Runtime()
    with TestClient(app) as client:
        frames = _frames(client.post(f"/api/projects/{project}/copilot/stream", json={"message": "查一下任务。"}))
    assert frames[-1]["type"] == "done"
    records = app.state.ctx.repo.list_tool_invocations(project)
    calls = [row for row in records if row["run_id"] == frames[0]["run_id"]]
    assert len(calls) == 1
    assert calls[0]["tool_name"] == "read_task_context" and not calls[0]["ok"]
    assert calls[0]["args"]["task"] == "缺席的任务"
