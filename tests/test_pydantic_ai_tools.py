from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.agents.llm import LLMClient
from app.config import Settings
from app.main import create_app


def _output_tool_name(info: AgentInfo) -> str:
    output_tools = getattr(info, "output_tools", None) or getattr(info, "result_tools", None)
    return output_tools[0].name if output_tools else "final_result"


def _attach_function_model(app, fn) -> None:
    ctx = app.state.ctx
    llm = LLMClient(ctx.settings, model_override=FunctionModel(fn))
    ctx.llm = llm
    ctx.evidence.llm = llm
    ctx.reconciler.llm = llm
    ctx.compiler_module.llm = llm
    ctx.copilot.llm = llm


def test_evidence_checker_native_pydantic_ai_tools_commit_atomically(tmp_path):
    settings = Settings(
        db_path=tmp_path / "pai_audit.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=True,
        llm_api_key=None,
    )
    app = create_app(settings)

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
                        args={"message": "T2 字段名需对齐 C1 契约，已通知成员修订。", "needs_intervention": False},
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
                        "reviews": [
                            {
                                "criterion": "字段符合 C1 契约",
                                "quote": '"uid": "u_001"',
                                "comment": "需改名为 user_id",
                            }
                        ],
                    },
                )
            ]
        )

    _attach_function_model(app, audit_model)
    with TestClient(app) as client:
        boot = client.get("/api/bootstrap").json()
        project_id = boot["demo_project_id"]
        tasks = client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
        t2 = next(t for t in tasks if t["manifest_key"] == "T2")

        res = client.post(
            f"/api/tasks/{t2['id']}/artifacts",
            json={
                "member_id": t2["owner_id"],
                "filename": "metrics_v2.json",
                "kind": "data",
                "content": '{"uid": "u_001", "distance": 3.2}',
            },
        )
        assert res.status_code == 200, res.text

        t2_after = client.get(f"/api/tasks/{t2['id']}").json()["task"]
        assert t2_after["status"] == "needs_revision"
        assert t2_after["projection_stale"] == 0

        events = client.get(f"/api/projects/{project_id}/events", params={"limit": 30}).json()
        types = {e["type"] for e in events}
        assert {"audit.member_notified", "audit.leader_reported", "audit.projected"}.issubset(types)


def test_evidence_checker_mid_loop_failure_discards_staged_tools(tmp_path):
    settings = Settings(
        db_path=tmp_path / "pai_fail.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=True,
        llm_api_key=None,
    )
    app = create_app(settings)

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

    _attach_function_model(app, flaky_model)
    with TestClient(app) as client:
        boot = client.get("/api/bootstrap").json()
        project_id = boot["demo_project_id"]
        tasks = client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
        t2 = next(t for t in tasks if t["manifest_key"] == "T2")

        res = client.post(
            f"/api/tasks/{t2['id']}/artifacts",
            json={
                "member_id": t2["owner_id"],
                "filename": "flaky.md",
                "kind": "document",
                "content": "partial draft",
            },
        )
        assert res.status_code == 200, res.text

        t2_after = client.get(f"/api/tasks/{t2['id']}").json()
        assert t2_after["task"]["projection_stale"] == 1
        assert t2_after["latest_evidence"]["state"] == "manual_review_required"

        events = client.get(f"/api/projects/{project_id}/events", params={"limit": 30}).json()
        assert any(e["type"] == "audit.failed" for e in events)
        assert not any(
            e["type"] == "audit.member_notified"
            and "不应在失败时落库" in str(e.get("payload", {}))
            for e in events
        )


def test_compiler_native_pydantic_ai_readonly_tools_inspect_docs_and_profiles(tmp_path):
    settings = Settings(
        db_path=tmp_path / "pai_compiler.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=True,
        llm_api_key=None,
    )
    app = create_app(settings)

    with TestClient(app) as client:
        boot = client.get("/api/bootstrap").json()
        project_id = boot["demo_project_id"]
        members = [m for m in boot["members"] if m["role"] != "observer"]
        tasks = client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
        t2 = next(t for t in tasks if t["manifest_key"] == "T2")
        target_member = next(m for m in members if m["id"] != t2["owner_id"])

        # Seed profile for target_member
        client.post(
            f"/api/projects/{project_id}/profiles/{target_member['id']}/ingest",
            json={
                "provider": "survey",
                "payload": {"skills": ["Python", "ETL"], "available_hours_per_week": 14},
            },
        )

        # Create compiler session & upload rubric doc
        session_id = client.post(
            f"/api/projects/{project_id}/compiler/sessions",
            json={"mode": "partial_edit"},
        ).json()["session"]["id"]
        doc_id = client.post(
            f"/api/projects/{project_id}/compiler/sessions/{session_id}/sources",
            data={"channel": "upload"},
            files={"file": ("plan.md", b"Require ETL benchmark for T2.", "text/markdown")},
        ).json()["source"]["id"]

        seen_tools: list[str] = []

        def compiler_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if len(messages) == 1:
                seen_tools.extend(["list_source_docs", "inspect_source_doc", "get_member_profiles", "get_current_manifest"])
                return ModelResponse(
                    parts=[
                        ToolCallPart(tool_name="list_source_docs", args={}),
                        ToolCallPart(tool_name="inspect_source_doc", args={"doc_id": doc_id}),
                        ToolCallPart(tool_name="get_member_profiles", args={}),
                        ToolCallPart(tool_name="get_current_manifest", args={}),
                    ]
                )
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name=_output_tool_name(info),
                        args={
                            "summary": "根据资料与成员画像，将 T2 改派并补充 ETL 基准要求。",
                            "operations": [
                                {
                                    "op": "reassign_task",
                                    "task_key": "T2",
                                    "owner_id": target_member["id"],
                                    "reason": "画像显示擅长 Python 与 ETL",
                                },
                                {
                                    "op": "update_task",
                                    "task_key": "T2",
                                    "acceptance_checks": ["字段符合 C1 契约", "附带 ETL 基准测试"],
                                },
                            ],
                        },
                    )
                ]
            )

        _attach_function_model(app, compiler_model)

        it = client.post(
            f"/api/projects/{project_id}/compiler/sessions/{session_id}/iterate",
            json={"instruction": "结合上传的 plan.md 和成员画像重新评估 T2 的分工和验收标准"},
        )
        assert it.status_code == 200, it.text
        sess = it.json()["session"]
        assert sess["owner_overrides"]["T2"] == target_member["id"]
        assert len(sess["turns"]) == 1
        assert len(seen_tools) == 4
