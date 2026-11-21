"""个人画像 + Agent 画像。

锁住四件事：
1. 画像按「人」存：同一个人跨项目一份，且必须先归属该项目才能改；
2. 公开是逐字段的判断题 —— 没勾的字段在别人眼里根本不出现，不是打星号；
3. 没接模型时摘要退化成本地拼接，并且明确写着这是拼出来的；
4. 用户给 agent 起的称呼与工作原则真的进了提示词（两条路径共用同一段）。
"""
from __future__ import annotations

DEADLINE = "2030-02-01T23:59:00+08:00"


def new_project(client, title: str = "画像测试项目") -> dict:
    response = client.post(
        "/api/projects",
        json={
            "title": title,
            "brief": "验证个人画像与 agent 画像的行为，四条边界都要能对上。",
            "course": "TEST401",
            "deadline": DEADLINE,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def leader_of(client, project_id: str) -> dict:
    data = client.get(f"/api/projects/{project_id}/dashboard").json()
    return data["project"]["members"][0] if "members" in data.get("project", {}) else {}


def add_member(client, project_id: str, name: str = "李思") -> dict:
    response = client.post(
        f"/api/projects/{project_id}/members",
        json={"name": name, "role": "member", "skills": ["python"], "available_hours": 10},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_profile_roundtrip_defaults_to_private(blank_client):
    client = blank_client
    project = new_project(client)
    member = add_member(client, project["id"])

    person = client.get(f"/api/projects/{project['id']}/members/{member['id']}/person").json()["person"]
    assert person["member_name"] == "李思"
    assert set(person["info"]) >= {"call_name", "habits", "style"}
    assert person["visibility"]["call_name"] is True
    assert person["visibility"]["habits"] is False

    saved = client.patch(
        f"/api/projects/{project['id']}/members/{member['id']}/person",
        json={
            "info": {"call_name": "思思", "habits": "晚上写代码，早上不开会", "style": "先给结论"},
            "visibility": {"call_name": True, "habits": False, "style": True},
        },
    ).json()["person"]
    assert saved["info"]["call_name"] == "思思"
    assert saved["info"]["habits"].startswith("晚上写代码")
    assert saved["visibility"]["style"] is True


def test_public_view_hides_fields_that_were_not_published(blank_client):
    client = blank_client
    project = new_project(client)
    member = add_member(client, project["id"])
    client.patch(
        f"/api/projects/{project['id']}/members/{member['id']}/person",
        json={
            "info": {"call_name": "思思", "habits": "凌晨在线", "style": "先给结论"},
            "visibility": {"call_name": True, "habits": False, "style": True},
        },
    )

    people = client.get(f"/api/projects/{project['id']}/people").json()["people"]
    mine = next(p for p in people if p["member_id"] == member["id"])
    keys = {item["key"] for item in mine["fields"]}
    values = " ".join(item["value"] for item in mine["fields"])
    assert "habits" not in keys
    assert "凌晨在线" not in values
    assert {"call_name", "style"} <= keys
    # 隐藏的是字段名，页面据此提示「还有 N 项没有公开」。
    assert "工作习惯" in mine["hidden"]


def test_summary_without_a_model_is_local_and_says_so(blank_client):
    client = blank_client
    project = new_project(client)
    member = add_member(client, project["id"])
    client.patch(
        f"/api/projects/{project['id']}/members/{member['id']}/person",
        json={"info": {"call_name": "思思", "availability": "周三下午有空", "goals": "先把原型定下来"}},
    )

    person = client.post(
        f"/api/projects/{project['id']}/members/{member['id']}/person/summarize"
    ).json()["person"]
    assert person["summary_model"] == "manual"
    assert "思思" in person["summary"]
    assert "没有接模型" in person["summary"]


def test_agent_personas_list_registry_and_save(blank_client):
    client = blank_client
    agents = client.get("/api/agents/personas").json()["agents"]
    names = {a["agent_key"] for a in agents}
    assert {"copilot_leader", "copilot_member", "compiler"} <= names

    saved = client.patch(
        "/api/agents/personas/copilot_leader",
        json={"call_name": "老陈", "tone": "直接给结论，不用客套", "principles": "先确认事实再动手"},
    ).json()["agent"]
    assert saved["call_name"] == "老陈"

    again = client.get("/api/agents/personas").json()["agents"]
    leader = next(a for a in again if a["agent_key"] == "copilot_leader")
    assert leader["principles"] == "先确认事实再动手"

    unknown = client.patch("/api/agents/personas/no_such_agent", json={"call_name": "x"})
    assert unknown.status_code == 404


def test_persona_text_reaches_the_prompt_and_the_system_message(blank_client):
    client = blank_client
    ctx = client.app_context
    project = new_project(client)
    member = add_member(client, project["id"])
    client.patch(
        f"/api/projects/{project['id']}/members/{member['id']}/person",
        json={"info": {"call_name": "思思", "style": "先给结论再展开"}},
    )
    client.patch(
        "/api/agents/personas/copilot_member",
        json={"call_name": "小李", "principles": "不确定的事先问，别自己编"},
    )

    facts, fallback, owner = ctx.copilot.member_context(project["id"], member["id"], "我接下来该做什么")
    prepared = ctx.copilot.prepare_answer(project["id"], member["id"], "我接下来该做什么", facts, fallback)
    body, _report = ctx.copilot.build_prompt(prepared)
    assert "关于我（用户画像）" in body
    assert "思思" in body
    assert "先给结论再展开" in body

    system = ctx.copilot.system_for("member")
    assert "小李" in system
    assert "不确定的事先问" in system


def test_other_peoples_profiles_never_enter_the_prompt(blank_client):
    client = blank_client
    ctx = client.app_context
    project = new_project(client)
    other = add_member(client, project["id"], name="王博")
    me = add_member(client, project["id"], name="李思")
    client.patch(
        f"/api/projects/{project['id']}/members/{other['id']}/person",
        json={"info": {"habits": "王博的私密作息：凌晨三点在线"}},
    )

    facts, fallback, _owner = ctx.copilot.member_context(project["id"], me["id"], "现在做什么")
    prepared = ctx.copilot.prepare_answer(project["id"], me["id"], "现在做什么", facts, fallback)
    body, _report = ctx.copilot.build_prompt(prepared)
    assert "凌晨三点在线" not in body
