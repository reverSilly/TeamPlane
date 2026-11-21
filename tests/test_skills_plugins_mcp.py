"""v0.8.0 settings side: skills produce files, plugins deliver, MCP connects.

The three tests here are the ones that would have caught real regressions while
this was being built:

* a generative skill must fail loudly without a model instead of writing a
  template that looks like an answer;
* the always-on inbox plugin must not be switchable off, and a webhook plugin
  with no endpoint must report an error instead of pretending success;
* an MCP probe against an unreachable URL must record the failure on the row
  rather than leaving status="unknown" forever.
"""

from __future__ import annotations

import pytest

from app.services.llm_runtime import LLMCallOutcome


def test_builtin_skills_are_seeded_once(client):
    first = client.get("/api/skills").json()["skills"]
    names = {item["name"] for item in first}
    assert {"weekly-report", "meeting-notes", "slide-deck", "data-table"} <= names
    # 2026-11-21: the bench was padded from 8 to 14 so the page and the agent
    # share one catalogue instead of the model inventing skill names.
    assert {
        "project-audit", "test-cases", "risk-matrix",
        "interview-outline", "demo-script", "handoff-note",
    } <= names
    assert len(names) >= 14
    assert all(item["builtin"] for item in first)

    # A second read must not duplicate the catalogue.
    again = client.get("/api/skills").json()["skills"]
    assert len(again) == len(first)


def test_generative_skill_without_model_fails_loudly(client):
    # The default client fixture has no API key, so the model is not configured.
    response = client.post(
        "/api/skills/weekly-report/run",
        json={"instruction": "写本周周报"},
    )
    assert response.status_code == 400
    assert "模型" in response.json()["detail"]

    # Nothing must have been written to the output log.
    assert client.get("/api/skill-outputs").json()["outputs"] == []


def test_skill_creates_a_real_file_when_a_model_answers(blank_client):
    context = blank_client.app_context
    project = context.repo.create_project(
        title="技能测试项目",
        brief="用一个真实项目验证技能落盘。",
        course="CS101",
        deadline="2026-12-01",
    )
    context.llm._runtime = object()  # noqa: SLF001 - pretend a model is configured
    context.llm.text = lambda *, system, user: "本周完成了接口联调，还差一次回归测试。"

    response = blank_client.post(
        "/api/skills/weekly-report/run",
        json={"project_id": project["id"], "instruction": "写本周周报"},
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["filename"].endswith(".docx")
    assert result["bytes"] > 0

    outputs = blank_client.get(
        "/api/skill-outputs", params={"project_id": project["id"]}
    ).json()["outputs"]
    assert len(outputs) == 1
    assert outputs[0]["exists"] is True

    download = blank_client.get(f"/api/skill-outputs/{outputs[0]['id']}/download")
    assert download.status_code == 200
    assert download.content[:2] == b"PK"  # a real docx is a zip container

    events = [e["type"] for e in context.repo.list_events(project["id"])]
    assert "skill.ran" in events


def test_slide_skill_needs_a_structured_answer(blank_client):
    context = blank_client.app_context
    # Pretend a runtime exists so the skill reaches the structured-output branch.
    context.llm._runtime = object()  # noqa: SLF001 - test seam
    context.llm.json = lambda *, system, user, schema_hint=None: {"title": "", "slides": []}
    response = blank_client.post("/api/skills/slide-deck/run", json={"instruction": "做汇报"})
    assert response.status_code == 400
    assert "幻灯片" in response.json()["detail"]


def test_inbox_plugin_cannot_be_disabled(client):
    plugins = client.get("/api/plugins").json()["plugins"]
    inbox = next(item for item in plugins if item["name"] == "web_inbox")
    assert inbox["always_on"] is True

    response = client.patch(f"/api/plugins/{inbox['id']}", json={"enabled": False})
    assert response.status_code == 403


def test_webhook_without_endpoint_reports_failure(client):
    plugins = client.get("/api/plugins").json()["plugins"]
    webhook = next(item for item in plugins if item["name"] == "webhook")

    result = client.post(f"/api/plugins/{webhook['id']}/test").json()
    assert result["ok"] is False
    assert result["error"]

    row = next(
        item for item in client.get("/api/plugins").json()["plugins"] if item["id"] == webhook["id"]
    )
    assert row["status"] == "error"
    assert row["last_error"]


def test_plugin_crud_round_trip(blank_client):
    created = blank_client.post(
        "/api/plugins",
        json={"name": "ntfy", "label": "本地提醒", "config": {"endpoints": {}}},
    )
    assert created.status_code == 200, created.text
    plugin = created.json()["plugin"]
    assert plugin["builtin"] is False
    assert plugin["always_on"] is False

    patched = blank_client.patch(
        f"/api/plugins/{plugin['id']}", json={"label": "本地提醒（改）"}
    )
    assert patched.json()["plugin"]["label"] == "本地提醒（改）"

    assert blank_client.delete(f"/api/plugins/{plugin['id']}").status_code == 200
    names = {item["name"] for item in blank_client.get("/api/plugins").json()["plugins"]}
    assert "ntfy" not in names


def test_mcp_probe_records_failure_on_the_row(client):
    created = client.post(
        "/api/mcp/servers",
        json={"name": "dead", "transport": "http", "url": "http://127.0.0.1:9/mcp"},
    )
    assert created.status_code == 200, created.text
    server = created.json()["server"]

    probed = client.post(f"/api/mcp/servers/{server['id']}/probe").json()
    assert probed["ok"] is False
    assert probed["error"]

    row = next(
        item for item in client.get("/api/mcp/servers").json()["servers"] if item["id"] == server["id"]
    )
    assert row["status"] == "error"
    assert row["last_error"]


def test_mcp_stdio_requires_a_command(client):
    response = client.post(
        "/api/mcp/servers", json={"name": "bad", "transport": "stdio", "url": "http://x"}
    )
    assert response.status_code == 400
    assert "stdio" in response.json()["detail"]


def test_agent_registry_is_exposed_as_data(client):
    agents = client.get("/api/agents").json()["agents"]
    names = {item["name"] for item in agents}
    assert {"compiler", "copilot_leader", "copilot_member", "survey"} <= names
    copilot = next(item for item in agents if item["name"] == "copilot_leader")
    assert copilot["tools"]
    assert copilot["wired"] is True


def test_runtime_endpoint_reports_honest_state(client):
    info = client.get("/api/runtime").json()
    assert info["llm"]["enabled"] is False
    assert info["counts"]["skills"] >= 8
    assert info["counts"]["plugins"] >= 2
