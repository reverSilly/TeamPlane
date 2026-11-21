"""The registry is a declaration, so it can be checked like one.

Two failure modes matter and neither shows up in a normal run: an agent that
silently advertises tools it cannot call, and a prompt that drifts away from the
registry because one call site kept its own copy. The API route is the contract
the UI and the design doc both read.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.agents import registry
from app.config import Settings
from app.main import create_app


def _app(tmp_path, name="registry"):
    return create_app(
        Settings(
            db_path=tmp_path / f"{name}.db",
            artifact_dir=tmp_path / "artifacts",
            demo_seed=True,
            llm_api_key=None,
        )
    )


def test_every_agent_declares_an_honest_fallback():
    for spec in registry.REGISTRY.all():
        assert spec.fallback in {"manual", "structured", "text"}, spec.name
        assert spec.request_limit >= 1
        assert 0.0 <= spec.temperature <= 1.0
        assert spec.system.strip(), spec.name


def test_declared_tools_are_the_ones_the_auditor_really_offers():
    """A tool in the registry that the service never builds is a lie."""

    checker = registry.get_agent("checker")
    assert checker.tools == registry.AUDIT_TOOLS
    assert set(checker.tools) == {"notify_member", "report_to_leader", "update_task_node_state"}

    compiler = registry.get_agent("compiler")
    assert compiler.tools == registry.COMPILER_TOOLS


def test_unwired_agents_are_marked_instead_of_pretending(tmp_path):
    unwired = {spec.name for spec in registry.REGISTRY.all() if not spec.wired}
    assert unwired == {"planner", "grader"}

    with TestClient(_app(tmp_path)) as client:
        data = client.get("/api/agent-work/agents").json()
    assert data["count"] == 12
    assert data["wired"] == data["count"] - 2
    names = {item["name"] for item in data["agents"]}
    assert {"checker", "compiler", "copilot_leader", "survey"} <= names


def test_unknown_agent_raises_instead_of_returning_a_default():
    try:
        registry.get_agent("does-not-exist")
    except KeyError as exc:
        assert "does-not-exist" in str(exc)
    else:  # pragma: no cover - the assert below carries the message
        raise AssertionError("未知 Agent 不应静默返回默认值")
