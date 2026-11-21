"""The audit agent must act through tools, and act atomically.

These tests fake a model that can really call tools, because that is the one
behaviour a JSON stub cannot prove: the agent may notify a member, report to the
leader and move a node, but none of those calls may survive a run that did not
finish cleanly.
"""
from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.config import Settings
from app.main import create_app
from app.services.llm_runtime import LLMCallOutcome


def _output_tool_name(info: AgentInfo) -> str:
    output_tools = getattr(info, "output_tools", None) or getattr(info, "result_tools", None)
    return output_tools[0].name if output_tools else "final_result"


def _use_function_model(app, fn) -> None:
    """Every service shares one LLMClient, so one swap wires the whole app."""
    app.state.ctx.llm.use_model(FunctionModel(fn))


def _demo(tmp_path, name):
    settings = Settings(
        db_path=tmp_path / f"{name}.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=True,
        llm_api_key=None,
    )
    return create_app(settings)


def _t2(client, project_id):
    tasks = client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    return next(item for item in tasks if item["manifest_key"] == "T2")


def test_audit_agent_tools_are_dispatched_only_after_a_clean_run(tmp_path):
    app = _demo(tmp_path, "pai_audit")

    def audit_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="notify_member",
                        args={"message": "数据字典已清晰，请把 uid 对齐为 user_id。"},
                    ),
                    ToolCallPart(
                        tool_name="report_to_leader",
                        args={
                            "message": "T2 字段名需对齐 C1 契约，已通知成员修订。",
                            "needs_intervention": True,
                        },
                    ),
                    ToolCallPart(
                        tool_name="update_task_node_state",
                        args={"new_status": "needs_revision", "progress_summary": "待对齐 C1 字段名"},
                    ),
                ]
            )
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=_output_tool_name(info),
                    args={
                        "report": "### 审计结果\n\n已核对指标说明，需将 uid 对齐为 user_id。",
                        "recommendation": "revise",
                        "reviews": [
                            {
                                "criterion": "字段符合 C1 契约",
                                "verdict": "not_met",
                                "quote": '"uid": "u-001"',
                                "comment": "需改名为 user_id",
                            }
                        ],
                    },
                )
            ]
        )

    with TestClient(app) as client:
        _use_function_model(app, audit_model)
        project_id = client.get("/api/bootstrap").json()["demo_project_id"]
        task = _t2(client, project_id)
        submitted = client.post(
            f"/api/tasks/{task['id']}/artifacts",
            json={
                "member_id": task["owner_id"],
                "filename": "metrics_v2.json",
                "kind": "data",
                "content": '{"uid": "u-001", "distance": 3.2}',
            },
        )
        assert submitted.status_code == 200, submitted.text

        result = client.post(f"/api/tasks/{task['id']}/audit").json()
        after = client.get(f"/api/tasks/{task['id']}").json()["task"]
        assert after["status"] == "needs_revision"
        assert result["audits"][0]["state"] == "revise_requested"
        assert result["audits"][0]["actions_taken"]
        assert {item["tool"] for item in result["audits"][0]["actions_taken"]} == {
            "notify_member",
            "report_to_leader",
            "update_task_node_state",
        }

        events = client.get(f"/api/projects/{project_id}/events", params={"limit": 40}).json()
        kinds = {event["type"] for event in events}
        assert {"audit.member_notified", "audit.leader_reported", "dag.node_state_updated"}.issubset(kinds)


def test_mid_loop_failure_discards_staged_tool_calls(tmp_path):
    app = _demo(tmp_path, "pai_fail")

    def flaky_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="notify_member",
                        args={"message": "这条半成品通知不应在失败时落库"},
                    )
                ]
            )
        raise RuntimeError("simulated unstable endpoint disconnect on turn 2")

    with TestClient(app) as client:
        _use_function_model(app, flaky_model)
        project_id = client.get("/api/bootstrap").json()["demo_project_id"]
        task = _t2(client, project_id)
        submitted = client.post(
            f"/api/tasks/{task['id']}/artifacts",
            json={
                "member_id": task["owner_id"],
                "filename": "flaky.md",
                "kind": "document",
                "content": "partial draft",
            },
        )
        assert submitted.status_code == 200, submitted.text

        client.post(f"/api/tasks/{task['id']}/audit")
        detail = client.get(f"/api/tasks/{task['id']}").json()
        assert detail["latest_evidence"]["state"] == "manual_review_required"
        assert detail["task"]["status"] == "evidence_received"

        events = client.get(f"/api/projects/{project_id}/events", params={"limit": 40}).json()
        failed = [event for event in events if event["type"] == "audit.failed"]
        assert failed, "a failed run must be recorded"
        assert failed[0]["payload"]["discarded_staged_calls"] == 1
        assert not any(
            event["type"] == "audit.member_notified" for event in events
        ), "staged calls must not leak into the board"


def test_prompted_json_path_dispatches_the_same_actions(tmp_path):
    """Endpoints without native tool support must reach the same end state."""
    app = _demo(tmp_path, "pai_prompted")

    with TestClient(app) as client:
        llm = app.state.ctx.llm
        llm.force_prompted_mode()
        llm.use_model(object())  # prompted mode never reaches the model object
        payload = {
            "report": "### 审计结果\n\n字段需对齐。",
            "recommendation": "revise",
            "reviews": [
                {
                    "criterion": "字段符合 C1 契约",
                    "verdict": "not_met",
                    "quote": '"uid": "u-001"',
                    "comment": "需改名为 user_id",
                }
            ],
            "tool_calls": [
                {"tool": "notify_member", "message": "请把 uid 改成 user_id"},
                {
                    "tool": "report_to_leader",
                    "message": "接口字段影响下游",
                    "needs_intervention": True,
                },
                {"tool": "update_task_node_state", "new_status": "needs_revision"},
            ],
        }
        llm.json_result = lambda **kwargs: LLMCallOutcome(ok=True, value=payload)

        project_id = client.get("/api/bootstrap").json()["demo_project_id"]
        task = _t2(client, project_id)
        client.post(
            f"/api/tasks/{task['id']}/artifacts",
            json={
                "member_id": task["owner_id"],
                "filename": "metrics.json",
                "kind": "data",
                "content": '{"uid": "u-001"}',
            },
        )
        result = client.post(f"/api/tasks/{task['id']}/audit").json()
        assert client.get(f"/api/tasks/{task['id']}").json()["task"]["status"] == "needs_revision"
        assert len(result["audits"][0]["actions_taken"]) == 3
