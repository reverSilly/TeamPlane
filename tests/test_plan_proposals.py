"""计划草稿 → 审批发布：agent 只能写草稿，人按「发布」才改任务板。

这里锁住四件事：
1. 导入（贴清单 / 贴 JSON）能把任务读进草稿，payload 不能读回来是空对象；
2. 没有模型时分析退化成固定阶段，也必须是 3-7 个带截止时间的任务；
3. 草稿可以被改、被取消，取消不动任务板；
4. 只有「发布」才真正建任务、写 manifest、把提案标成 published。
"""
from __future__ import annotations

from datetime import datetime


DEADLINE = "2030-02-01T23:59:00+08:00"


def new_project(client, **overrides) -> dict:
    payload = {
        "title": "骑行数据分析",
        "brief": "做一份城市骑行数据分析报告：清洗数据、出图表、写结论。",
        "course": "TEST301",
        "deadline": DEADLINE,
    }
    payload.update(overrides)
    response = client.post("/api/projects", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_import_rows_becomes_a_draft_with_tasks(blank_client):
    """回归：曾因 payload_json 被解码两次，草稿读回来 payload 是 {}。"""
    project = new_project(blank_client)
    response = blank_client.post(
        f"/api/projects/{project['id']}/plan/import",
        json={"text": "清洗数据\n做图表\n写结论"},
    )
    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft["status"] == "draft"
    assert draft["source"] == "human"
    titles = [task["title"] for task in draft["payload"]["tasks"]]
    assert titles == ["清洗数据", "做图表", "写结论"]
    # 草稿不改任何东西：任务板还是空的。
    assert blank_client.get(f"/api/projects/{project['id']}/dashboard").json()["tasks"] == []


def test_import_pipe_rows_carries_owner_due_and_checks(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["name"]
    text = f"清洗数据｜{leader}｜2030-01-20｜6｜有字段说明；有清洗脚本"
    draft = blank_client.post(
        f"/api/projects/{project['id']}/plan/import", json={"text": text}
    ).json()
    task = draft["payload"]["tasks"][0]
    assert task["owner_id"] == project["leader"]["id"]
    assert task["estimated_hours"] == 6
    assert task["acceptance_checks"] == ["有字段说明", "有清洗脚本"]
    assert task["due_at"].startswith("2030-01-20")


def test_import_json_payload_is_accepted(blank_client):
    project = new_project(blank_client)
    text = (
        '{"tasks": [{"key": "T1", "title": "收资料", "depends_on": []},'
        ' {"key": "T2", "title": "写报告", "depends_on": ["T1"]}]}'
    )
    draft = blank_client.post(
        f"/api/projects/{project['id']}/plan/import", json={"text": text}
    ).json()
    tasks = draft["payload"]["tasks"]
    assert [task["key"] for task in tasks] == ["T1", "T2"]
    assert tasks[1]["depends_on"] == ["T1"]


def test_import_without_readable_tasks_is_rejected(blank_client):
    project = new_project(blank_client)
    response = blank_client.post(
        f"/api/projects/{project['id']}/plan/import", json={"text": "   \n\n  "}
    )
    assert response.status_code == 400


def test_analyze_without_model_degrades_to_phases(blank_client):
    project = new_project(blank_client)
    response = blank_client.post(
        f"/api/projects/{project['id']}/plan/analyze", json={"instruction": ""}
    )
    assert response.status_code == 200, response.text
    draft = response.json()
    tasks = draft["payload"]["tasks"]
    assert 3 <= len(tasks) <= 7
    assert all(task["estimated_hours"] > 0 for task in tasks)
    deadline = datetime.fromisoformat(DEADLINE)
    for task in tasks:
        assert task["due_at"] and datetime.fromisoformat(task["due_at"]) <= deadline


def test_patch_draft_then_publish_writes_tasks(blank_client):
    project = new_project(blank_client)
    draft = blank_client.post(
        f"/api/projects/{project['id']}/plan/analyze", json={"instruction": ""}
    ).json()
    patched = blank_client.patch(
        f"/api/proposals/{draft['id']}",
        json={
            "tasks": [
                {"key": "T1", "title": "清洗数据与字段字典", "acceptance_checks": ["有字段说明"]},
                {"key": "T2", "title": "出图表", "depends_on": ["T1"]},
            ]
        },
    )
    assert patched.status_code == 200, patched.text
    assert [task["title"] for task in patched.json()["payload"]["tasks"]] == [
        "清洗数据与字段字典",
        "出图表",
    ]

    published = blank_client.post(f"/api/proposals/{draft['id']}/publish")
    assert published.status_code == 200, published.text
    body = published.json()
    assert body["proposal"]["status"] == "published"
    dashboard = blank_client.get(f"/api/projects/{project['id']}/dashboard").json()
    assert [(task["manifest_key"], task["title"]) for task in dashboard["tasks"]] == [
        ("T1", "清洗数据与字段字典"),
        ("T2", "出图表"),
    ]
    assert dashboard["project"]["manifest_approved_at"]
    # 发布前没人认领，任务停在待分配，不能假装已经分工完成。
    assert dashboard["project"]["assignment_approved_at"] is None


def test_publish_is_one_shot(blank_client):
    project = new_project(blank_client)
    draft = blank_client.post(
        f"/api/projects/{project['id']}/plan/import", json={"text": "只有一件事"}
    ).json()
    assert blank_client.post(f"/api/proposals/{draft['id']}/publish").status_code == 200
    assert blank_client.post(f"/api/proposals/{draft['id']}/publish").status_code == 400


def test_cancel_keeps_the_task_board_untouched(blank_client):
    project = new_project(blank_client)
    draft = blank_client.post(
        f"/api/projects/{project['id']}/plan/import", json={"text": "不该落库的任务"}
    ).json()
    cancelled = blank_client.post(f"/api/proposals/{draft['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["proposal"]["status"] == "cancelled"
    assert blank_client.get(f"/api/projects/{project['id']}/dashboard").json()["tasks"] == []
    assert blank_client.post(f"/api/proposals/{draft['id']}/publish").status_code == 400


def test_publish_refuses_to_replace_worked_on_tasks(blank_client):
    """任务已经有产物时，整份计划替换会把证据丢掉，必须拒绝。"""
    project = new_project(blank_client)
    repo = blank_client.app_context.repo
    task = repo.create_task(
        project_id=project["id"],
        manifest_key="T1",
        title="已有产物的任务",
        description="",
        status="assigned",
    )
    repo.add_artifact(
        project_id=project["id"],
        task_id=task["id"],
        member_id=project["leader"]["id"],
        filename="progress.md",
        kind="link",
        content_path=None,
        external_uri="https://example.com/progress.md",
        sha256="deadbeef",
    )
    draft = blank_client.post(
        f"/api/projects/{project['id']}/plan/import", json={"text": "新计划"}
    ).json()
    response = blank_client.post(f"/api/proposals/{draft['id']}/publish")
    assert response.status_code == 409


def test_due_dates_are_clamped_into_the_real_window(blank_client):
    """模型会把任务排到过去（实测出现「11/06 截止」）：必须夹进截止窗口。"""
    project = new_project(blank_client)
    draft = blank_client.post(
        f"/api/projects/{project['id']}/plan/import",
        json={
            "text": '{"tasks": [{"key": "T1", "title": "过去的日子", "due_at": "2001-01-01T00:00:00+00:00"},'
            ' {"key": "T2", "title": "太晚的日子", "due_at": "2099-01-01T00:00:00+00:00"}]}'
        },
    ).json()
    tasks = {task["key"]: task for task in draft["payload"]["tasks"]}
    deadline = datetime.fromisoformat(DEADLINE)
    early = datetime.fromisoformat(tasks["T1"]["due_at"])
    late = datetime.fromisoformat(tasks["T2"]["due_at"])
    assert datetime.now(early.tzinfo) < early <= deadline  # 过去的日子被推到未来
    assert late == deadline  # 太晚的日子被夹回项目截止


def test_new_draft_supersedes_the_previous_one(blank_client):
    """再分析一次不该留下两张卡片：旧草稿作废，只留最新一份待审批。"""
    project = new_project(blank_client)
    first = blank_client.post(
        f"/api/projects/{project['id']}/plan/import", json={"text": "旧计划"}
    ).json()
    second = blank_client.post(
        f"/api/projects/{project['id']}/plan/import", json={"text": "新计划"}
    ).json()
    drafts = blank_client.get(
        f"/api/projects/{project['id']}/proposals?status=draft"
    ).json()
    assert [d["id"] for d in drafts] == [second["id"]]
    assert blank_client.post(f"/api/proposals/{first['id']}/publish").status_code == 400


def test_copilot_propose_plan_tool_only_writes_a_draft(blank_client):
    """对话里让 agent 出计划：它只能写草稿，任务板必须还是空的。"""
    from app.services.agent_tools import Toolbox

    project = new_project(blank_client)
    ctx = blank_client.app_context
    box = Toolbox(
        ctx.repo,
        project=project["id"],
        actor=project["leader"]["id"],
        role="leader",
        skills=ctx.skills,
        mcp=ctx.mcp_servers,
        plans=ctx.proposals,
    )
    text = box.propose_plan("先做数据和图表，最后写结论")
    assert "待审批" in text
    drafts = ctx.proposals.list(project["id"], status="draft")
    assert len(drafts) == 1
    assert 3 <= len(drafts[0]["payload"]["tasks"]) <= 7
    assert blank_client.get(f"/api/projects/{project['id']}/dashboard").json()["tasks"] == []


def test_plan_source_distinguishes_model_and_invalid_model_output(blank_client, monkeypatch):
    project = new_project(blank_client)
    service = blank_client.app_context.proposals
    url = f"/api/projects/{project['id']}/plan/analyze"
    for output, source in [({"tasks": [{"title": "制作科普展板"}]}, "agent"), ({"tasks": []}, "template")]:
        monkeypatch.setattr(service, "_ask_llm", lambda *args: output)
        draft = blank_client.post(url, json={}).json()
        assert draft["source"] == source
        assert draft["payload"]["tasks"]
