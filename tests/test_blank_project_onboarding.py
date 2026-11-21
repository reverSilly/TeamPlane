"""空项目必须从第一天就能用：有组长、能对话、能拆任务。

用户报过 bug：新建空项目里，每一次和 Agent 的对话都把前面的清空，任务也拆不出来。
根因有两个，都在这条链路上：
1. POST /api/projects 只建项目、不建组长成员，而组长对话的 owner 就是 leader 的 id，
   没有它则提问无处落库，看起来就是「对话被清空」。
2. 前端没有 /compile 入口，空项目永远停在「还没有编译 Manifest」。
这两个用例把第一条锁在接口层，第二条由静态资源检查覆盖。
"""

from __future__ import annotations

BRIEF = "完成一个包含 JSON 接口和报告的数据分析项目。\n要求可复现。"


def create(client, **overrides) -> dict:
    payload = {
        "title": "空项目",
        "brief": BRIEF,
        "course": "TEST301",
        "deadline": "2030-02-01T23:59:00+08:00",
    }
    payload.update(overrides)
    response = client.post("/api/projects", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_new_project_starts_with_a_leader(blank_client):
    project = create(blank_client)
    assert project["leader"]["role"] == "leader"
    assert project["leader"]["name"] == "组长"

    members = blank_client.get(f"/api/projects/{project['id']}/members").json()
    assert [item["id"] for item in members] == [project["leader"]["id"]]

    bootstrap = blank_client.get(
        "/api/bootstrap", params={"project_id": project["id"]}
    ).json()
    assert bootstrap["project_id"] == project["id"]
    assert bootstrap["members"][0]["role"] == "leader"


def test_leader_chat_is_kept_across_questions(blank_client):
    project = create(blank_client, owner_name="张三")
    project_id = project["id"]
    leader = project["leader"]
    assert leader["name"] == "张三"

    for message in ("先把任务拆出来", "再按画像分工"):
        reply = blank_client.post(
            f"/api/projects/{project_id}/copilot/leader", json={"message": message}
        )
        assert reply.status_code == 200, reply.text

    history = blank_client.get(
        f"/api/projects/{project_id}/members/{leader['id']}/conversation"
    ).json()
    assert [turn["question"] for turn in history["turns"]] == ["先把任务拆出来", "再按画像分工"]
    assert history["memory"]["turns"] == 2


def test_blank_project_can_compile_and_assign(blank_client):
    project = create(blank_client)
    project_id = project["id"]

    compiled = blank_client.post(f"/api/projects/{project_id}/compile")
    assert compiled.status_code == 200, compiled.text
    assert len(compiled.json()["tasks"]) >= 3
    assert blank_client.post(f"/api/projects/{project_id}/approve-manifest").status_code == 200

    proposals = blank_client.post(f"/api/projects/{project_id}/assign").json()["assignments"]
    assert proposals
    assert blank_client.post(f"/api/projects/{project_id}/approve-assignments").status_code == 200
    tasks = blank_client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    assert all(task["owner_id"] for task in tasks)


def test_startup_backfills_a_leader_for_legacy_projects(blank_client):
    """历史项目（修复前建的空草稿）也要能对话：启动自检补组长，且幂等。"""
    from app.config import Settings
    from app.main import create_app
    from app.models import ProjectStatus
    from app.services.onboarding import ensure_project_leaders
    from fastapi.testclient import TestClient

    context = blank_client.app_context
    legacy = context.repo.create_project(
        title="历史空项目", brief=BRIEF, course="", deadline="2030-04-01", status=ProjectStatus.DRAFT
    )
    assert context.repo.list_members(legacy["id"]) == []

    assert ensure_project_leaders(context.repo) == [legacy["id"]]
    assert ensure_project_leaders(context.repo) == []

    members = context.repo.list_members(legacy["id"])
    assert len(members) == 1 and members[0]["role"] == "leader"

    settings = context.dashboard.settings
    with TestClient(create_app(settings)) as reopened:
        boot = reopened.get("/api/bootstrap", params={"project_id": legacy["id"]}).json()
        assert boot["members"][0]["role"] == "leader"


def test_frontend_exposes_the_plan_pipeline(blank_client):
    """空项目的计划入口必须真的在页面里，且一律走「草稿 → 发布」审批。"""
    page = blank_client.get("/").text
    assert 'id="plan-toolbar"' in page
    assert 'id="plan-proposal"' in page and 'id="plan-import-form"' in page
    assert "/static/plan.js" in page
    script = blank_client.get("/static/app.js").text
    assert "runPlanStep" in script
    assert "approve-manifest" in script and "approve-assignments" in script
    # 编译步骤已经移进对话框（分析项目 · 出计划），不再由工具条直接触发，
    # 因为「直接编译」会绕过审批直接改任务板。
    assert "/compile" not in script
    planner = blank_client.get("/static/plan.js").text
    assert "planPublish" in planner and "/publish" in planner


def test_runtime_names_the_gateway(blank_client):
    info = blank_client.get("/api/runtime").json()
    assert info["llm"]["gateway"] in {"sjtu", "custom"}
    fallback = info["llm"]["fallback"]
    assert fallback is None or {"model", "base_url"} <= set(fallback)
