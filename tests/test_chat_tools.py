"""对话里点名工具与请其他 agent 出意见。

锁住三件事：
1. 点名清单会被清洗成「类别 -> 名字」，并真的进提示词（不是只在界面上高亮）；
2. 工具箱里确实有 list_agents / ask_agent / list_plugins / test_plugin，
   被请的 agent 只拿系统提示词作答，不拿工具、不改任务板；
3. 未知 agent / 未知插件都会给出可以自纠的中文提示，而不是抛异常。
"""
from __future__ import annotations

from types import SimpleNamespace

from app.services.agent_tools import COPILOT_TOOL_NAMES, Toolbox
from app.services.copilot import requested_tools

DEADLINE = "2030-02-01T23:59:00+08:00"


def new_project(client) -> dict:
    response = client.post(
        "/api/projects",
        json={
            "title": "点名工具测试",
            "brief": "验证对话里点名的技能、agent 与插件都会被真的用上。",
            "course": "TEST501",
            "deadline": DEADLINE,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


class FakeLLM:
    """Enough of LLMClient for ask_agent: enabled, and it records the prompt."""

    enabled = True

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def run_agent(self, *, system, user, temperature=0.1, request_limit=12):
        self.calls.append({"system": system, "user": user, "request_limit": request_limit})
        return SimpleNamespace(output="先冻结字段契约，再让 T3 接图表。")


def test_requested_tools_are_cleaned_into_kinds():
    assert requested_tools(None) == {}
    picked = requested_tools(
        {
            "skills": ["weekly-report", " weekly-report ", ""],
            "agents": "compiler",
            "mcp": [],
            "plugins": None,
            "other": ["ignored"],
        }
    )
    assert picked == {"技能": ["weekly-report", "weekly-report"], "agent": ["compiler"]}


def test_named_tools_reach_the_prompt(blank_client):
    project = new_project(blank_client)
    ctx = blank_client.app_context
    facts, fallback, owner = ctx.copilot.leader_context(project["id"], "帮我把这周进展整理成周报")
    prepared = ctx.copilot.prepare_answer(
        project["id"],
        owner,
        "帮我把这周进展整理成周报",
        facts,
        fallback,
        use={"skills": ["weekly-report"], "agents": ["checker"]},
    )
    body, _report = ctx.copilot.build_prompt(prepared)
    assert "这次点名要用的工具" in body
    assert "weekly-report" in body
    assert "checker" in body

    plain, _ = ctx.copilot.build_prompt(
        ctx.copilot.prepare_answer(project["id"], owner, "现在最该做什么", facts, fallback)
    )
    assert "这次点名要用的工具" not in plain


def test_toolbox_exposes_cross_agent_and_plugin_tools(blank_client):
    project = new_project(blank_client)
    repo = blank_client.app_context.repo
    box = Toolbox(repo, project=project["id"], actor=None, role="leader")
    names = {tool.__name__ for tool in box.tools()}
    assert {"list_agents", "ask_agent", "list_plugins", "test_plugin"} <= names
    assert {"list_agents", "ask_agent", "list_plugins", "test_plugin"} <= set(COPILOT_TOOL_NAMES)


def test_list_agents_skips_agents_that_are_not_wired_yet(blank_client):
    project = new_project(blank_client)
    repo = blank_client.app_context.repo
    text = Toolbox(repo, project=project["id"], actor=None, role="leader").list_agents()
    assert "compiler" in text and "项目编译器" in text
    assert "planner" not in text


def test_ask_agent_answers_as_the_named_agent(blank_client):
    project = new_project(blank_client)
    llm = FakeLLM()
    box = Toolbox(
        blank_client.app_context.repo,
        project=project["id"],
        actor=None,
        role="leader",
        llm=llm,
    )
    text = box.ask_agent("checker", "看一下 T2 的验收能不能过")
    assert text.startswith("产物审计的意见：")
    assert "先冻结字段契约" in text
    call = llm.calls[0]
    assert "你可以调用工具" not in call["system"]
    assert "不要调用任何工具" in call["system"]
    assert "看一下 T2 的验收能不能过" in call["user"]


def test_ask_agent_points_at_list_agents_for_a_typo(blank_client):
    project = new_project(blank_client)
    box = Toolbox(
        blank_client.app_context.repo, project=project["id"], actor=None, role="leader"
    )
    text = box.ask_agent("checker2", "看看")
    assert "没有叫 checker2 的 agent" in text
    assert "list_agents" in text


def test_plugins_are_listed_and_unknown_ones_are_named(blank_client):
    project = new_project(blank_client)
    box = Toolbox(
        blank_client.app_context.repo, project=project["id"], actor=None, role="leader"
    )
    listed = box.list_plugins()
    assert "web_inbox" in listed or "站内收件箱" in listed
    assert "没有叫 nope 的插件" in box.test_plugin("nope")
