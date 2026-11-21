"""Every agent that reasons may read; only the ones that own an action may write.

These tests pin the two halves of that split:

* the read-only toolbox really has no write tool in it, so a patrol agent
  cannot message anybody even if the model asks;
* the agents that were given tools really do call them, and the call is
  journalled, so the dashboard and the audit trail agree on what happened.
"""
from __future__ import annotations

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.agents import registry
from app.config import Settings
from app.main import create_app
from app.services.agent_tools import READ_TOOL_NAMES, Toolbox
from app.services.reconciler import Reconciler
from fastapi.testclient import TestClient


def _output_tool_name(info: AgentInfo) -> str:
    for tool in getattr(info, "output_tools", None) or getattr(info, "result_tools", None) or []:
        return tool.name
    return "final_result"


@pytest.fixture()
def client(tmp_path):
    settings = Settings(
        db_path=tmp_path / "app.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=True,
        llm_api_key=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        test_client.app_context = app.state.ctx
        yield test_client


def test_read_only_toolbox_cannot_write(client):
    ctx = client.app_context
    project = client.get("/api/projects").json()[0]
    box = Toolbox(ctx.repo, project=project["id"], actor=None, role="agent")
    names = [tool.__name__ for tool in box.read_tools()]
    assert set(names) == set(READ_TOOL_NAMES)
    for forbidden in ("send_shared_message", "update_task_progress", "request_assistance"):
        assert forbidden not in names


def test_agents_carrying_tools_are_declared_in_the_registry():
    expected = {
        "compiler",
        "checker",
        "assignment",
        "survey",
        "replan",
        "intervention",
        "escalation",
        "workspace_assistant",
        "copilot_leader",
        "copilot_member",
    }
    carrying = {spec.name for spec in registry.REGISTRY.all() if spec.tools}
    assert carrying == expected
    # Every agent wired in this round reads through the same read-only set: none
    # of them can move a task, message a member, or write an artifact on its own.
    for name in ("assignment", "survey", "replan", "intervention", "escalation", "workspace_assistant"):
        assert set(registry.get_agent(name).tools) == set(READ_TOOL_NAMES)


def test_survey_agent_really_calls_a_read_tool_before_reporting(client):
    ctx = client.app_context
    project = client.get("/api/projects").json()[0]
    seen: list[str] = []

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        available = {tool.name for tool in info.function_tools}
        turns = [message for message in messages if message.kind == "request"]
        if len(turns) <= 1:
            assert "list_tasks" in available
            seen.append("list_tasks")
            return ModelResponse(parts=[ToolCallPart(tool_name="list_tasks", args={})])
        seen.append("report")
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=_output_tool_name(info),
                    args={
                        "risks": [
                            {
                                "task_key": "T3",
                                "kind": "blocked",
                                "level": "high",
                                "summary": "T3 因为字段名不一致读不到上游数据。",
                                "reason": "读了任务列表和 T3 的上下文。",
                                "options": ["offer_help"],
                            }
                        ]
                    },
                )
            ]
        )

    ctx.llm.use_model(FunctionModel(model))
    reconciler = Reconciler(ctx.repo, ctx.llm, ctx.settings)
    facts = reconciler._observe(project["id"])
    observations = reconciler._survey(ctx.repo.require_project(project["id"]), facts)

    assert observations is not None
    assert observations[0]["summary"].startswith("T3")
    assert observations[0]["level"] == "high"
    assert seen == ["list_tasks", "report"]
    invocations = ctx.repo.list_tool_invocations(project["id"])
    assert any(row["tool_name"] == "list_tasks" and row["ok"] for row in invocations)


def test_survey_falls_back_to_prompted_json_when_tools_break(client):
    ctx = client.app_context
    project = client.get("/api/projects").json()[0]

    class Broken:
        enabled = True
        supports_native_tools = True

        def run_agent(self, **kwargs):
            raise RuntimeError("tool loop died")

        def json(self, **kwargs):
            return {
                "risks": [
                    {
                        "task_key": "T2",
                        "kind": "contract_mismatch",
                        "level": "watch",
                        "summary": "字段名还没对齐。",
                        "reason": "契约写的是 user_id。",
                        "options": ["ask_member"],
                    }
                ]
            }

    reconciler = Reconciler(ctx.repo, Broken(), ctx.settings)
    facts = reconciler._observe(project["id"])
    observations = reconciler._survey(ctx.repo.require_project(project["id"]), facts)
    assert observations and observations[0]["kind"] == "contract_mismatch"
