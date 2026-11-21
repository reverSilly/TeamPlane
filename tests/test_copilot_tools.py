"""The chat copilot must be able to act, not only advise.

The one behaviour a JSON stub cannot prove is that the agent really writes: when
the leader says "send 王博 a shared message", the model calls a tool, and the
row lands in team_messages attributed to the leader with via="agent". These
tests fake a tool-calling model and then read the database, because a reply that
merely claims it sent something would be indistinguishable from a real one at
the API surface.
"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.config import Settings
from app.main import create_app


def _demo(tmp_path, name):
    settings = Settings(
        db_path=tmp_path / f"{name}.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=True,
        llm_api_key=None,
    )
    return create_app(settings)


def _people(client):
    boot = client.get("/api/bootstrap").json()
    return boot["demo_project_id"], {m["name"]: m["id"] for m in boot["members"]}


def _tool_model(tool_name: str, tool_args: dict, final_text: str):
    """Fake model: call the tool on turn 1, answer in prose on turn 2."""

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=tool_args)])
        return ModelResponse(parts=[TextPart(final_text)])

    return FunctionModel(model)


def _streaming_tool_model(tool_name: str, tool_args: dict, final_text: str):
    """Same two-turn behaviour, but through the streaming interface.

    The stream must emit a tool-call delta on turn 1; a stream function that
    yields nothing raises "Stream function must return at least one item".
    """
    import json as _json

    from pydantic_ai.models.function import DeltaToolCall

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=tool_args)])
        return ModelResponse(parts=[TextPart(final_text)])

    async def stream_model(messages, info):
        if len(messages) == 1:
            yield {
                0: DeltaToolCall(
                    name=tool_name,
                    json_args=_json.dumps(tool_args, ensure_ascii=False),
                    tool_call_id="call-1",
                )
            }
            return
        for chunk in (final_text[: max(1, len(final_text) // 2)], final_text[max(1, len(final_text) // 2) :]):
            if chunk:
                yield chunk

    return FunctionModel(model, stream_function=stream_model)


def _messages(client, project_id, member_id):
    return client.get(
        f"/api/projects/{project_id}/members/{member_id}/messages"
    ).json()["messages"]


def _invocations(app, project_id, tool_name):
    return [
        item
        for item in app.state.ctx.repo.list_tool_invocations(project_id, limit=50)
        if item["tool_name"] == tool_name
    ]


def _ok(record) -> bool:
    """The ok column is stored as 0/1 in SQLite; compare by truthiness."""
    return bool(record["ok"])


def test_leader_copilot_really_sends_a_shared_message(tmp_path):
    app = _demo(tmp_path, "copilot_tool_send")
    with TestClient(app) as client:
        project_id, people = _people(client)
        app.state.ctx.llm.use_model(
            _tool_model(
                "send_shared_message",
                {"recipient": "王博", "message": "请先把 metrics_sample.json 的字段名对齐 C1 契约。"},
                "已把字段对齐的请求发给王博，你可以在共享对话里看到。",
            )
        )
        reply = client.post(
            f"/api/projects/{project_id}/copilot/leader",
            json={"message": "给王博发条共享消息，请他先对齐字段名", "request_id": "tool-1"},
        ).json()
        assert reply["mode"] == "llm"
        assert "王博" in reply["reply"]

        sent = _messages(client, project_id, people["王博"])
        agent_rows = [m for m in sent if m["via"] == "agent"]
        assert len(agent_rows) == 1
        assert agent_rows[0]["body"] == "请先把 metrics_sample.json 的字段名对齐 C1 契约。"
        # The message must be attributed to the leader, not to the member.
        assert agent_rows[0]["author"] == "张三"

        logged = _invocations(app, project_id, "send_shared_message")
        assert logged and _ok(logged[0])


def test_unsafe_wording_is_refused_and_nothing_is_written(tmp_path):
    app = _demo(tmp_path, "copilot_tool_refuse")
    with TestClient(app) as client:
        project_id, people = _people(client)
        app.state.ctx.llm.use_model(
            _tool_model(
                "send_shared_message",
                {"recipient": "王博", "message": "大家都等你，别再拖延了。"},
                "这条消息没有发出去：内容不符合沟通规则，请你改写后再发。",
            )
        )
        client.post(
            f"/api/projects/{project_id}/copilot/leader",
            json={"message": "催一下王博", "request_id": "tool-2"},
        )
        assert not [m for m in _messages(client, project_id, people["王博"]) if m["via"] == "agent"]
        logged = _invocations(app, project_id, "send_shared_message")
        assert logged and not _ok(logged[0])
        assert "规则" in json.dumps(logged[0]["result"], ensure_ascii=False)


def test_member_cannot_move_someone_elses_task(tmp_path):
    app = _demo(tmp_path, "copilot_tool_scope")
    with TestClient(app) as client:
        project_id, people = _people(client)
        dashboard = client.get(f"/api/projects/{project_id}/dashboard").json()
        others = next(t for t in dashboard["tasks"] if t["owner_id"] != people["陈可"])
        app.state.ctx.llm.use_model(
            _tool_model(
                "update_task_progress",
                {"task": others["manifest_key"], "note": "我来替他更新一下。"},
                "更新没有成功：只能更新自己负责的任务。",
            )
        )
        client.post(
            f"/api/projects/{project_id}/members/{people['陈可']}/copilot",
            json={"message": "帮我把那个任务标记成有进展", "request_id": "tool-3"},
        )
        refreshed = client.get(f"/api/tasks/{others['id']}").json()["task"]
        assert refreshed["progress_note"] in (None, "", others.get("progress_note"))
        logged = _invocations(app, project_id, "update_task_progress")
        assert logged and not _ok(logged[0])


def test_streamed_answer_also_uses_tools(tmp_path):
    """The SSE path must expose the same tools as the blocking endpoint."""
    app = _demo(tmp_path, "copilot_tool_stream")
    with TestClient(app) as client:
        project_id, people = _people(client)
        app.state.ctx.llm.use_model(
            _streaming_tool_model(
                "send_shared_message",
                {"recipient": "陈可", "message": "先拿 Mock 数据把图表跑通。"},
                "已提醒陈可先用 Mock 数据。",
            )
        )
        frames = []
        with client.stream(
            "POST",
            f"/api/projects/{project_id}/copilot/stream",
            json={"message": "给陈可发条提示", "request_id": "tool-4"},
        ) as response:
            for line in response.iter_lines():
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload:
                        frames.append(json.loads(payload))

        kinds = [f["type"] for f in frames]
        assert "tool_call" in kinds, kinds
        assert kinds[-1] == "done"
        sent = [m for m in _messages(client, project_id, people["陈可"]) if m["via"] == "agent"]
        assert [m["body"] for m in sent] == ["先拿 Mock 数据把图表跑通。"]
        # Recording happens once: the stream journals the result frame itself
        # and the toolbox must not double-count it.
        assert len(_invocations(app, project_id, "send_shared_message")) == 1
