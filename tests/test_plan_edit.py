"""组长手工逐条调整计划：加一条、改一条、删一条。

publish 是整份替换，且一旦有产物就会被 PlanLocked 拦住（提示「请逐条调整任务」）。
这组测试锁住那个提示终于有实现：单条任务能加、能改、能删，改动立即落库，
manifest 跟着重建，并且留下可追溯的事件与 spec_revision。
"""
from __future__ import annotations

DEADLINE = "2030-02-01T23:59:00+08:00"


def new_project(client, **overrides) -> dict:
    payload = {
        "title": "骑行数据分析",
        "brief": "清洗数据、出图表、写结论。",
        "course": "TEST301",
        "deadline": DEADLINE,
    }
    payload.update(overrides)
    response = client.post("/api/projects", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def add(client, project, member_id, **fields):
    body = {"member_id": member_id, "title": fields.pop("title", "补一条任务")}
    body.update(fields)
    return client.post(f"/api/projects/{project['id']}/tasks", json=body)


def test_leader_can_add_one_task_to_an_empty_board(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    response = add(
        blank_client,
        project,
        leader,
        title="访谈 5 位同学",
        acceptance_checks="有访谈纪要；有结论",
        estimated_hours=3,
        due_at="2030-01-20",
    )
    assert response.status_code == 200, response.text
    task = response.json()["task"]
    assert task["manifest_key"] == "T1"
    assert task["status"] == "proposed"
    assert task["acceptance_criteria"] == ["有访谈纪要", "有结论"]
    dashboard = blank_client.get(f"/api/projects/{project['id']}/dashboard").json()
    assert [row["title"] for row in dashboard["tasks"]] == ["访谈 5 位同学"]
    manifest = blank_client.app_context.repo.require_project(project["id"])["manifest"]
    assert [spec["id"] for spec in manifest["tasks"]] == ["T1"]


def test_only_the_leader_can_edit_the_plan(blank_client):
    project = new_project(blank_client)
    member = blank_client.post(
        f"/api/projects/{project['id']}/members", json={"name": "李思", "role": "member"}
    ).json()
    response = add(blank_client, project, member["id"], title="偷偷加一条")
    assert response.status_code == 403


def test_leader_can_patch_title_due_hours_and_owner(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    member = blank_client.post(
        f"/api/projects/{project['id']}/members", json={"name": "李思", "role": "member"}
    ).json()
    task = add(blank_client, project, leader, title="旧标题").json()["task"]
    response = blank_client.patch(
        f"/api/tasks/{task['id']}/plan",
        json={
            "member_id": leader,
            "title": "新标题",
            "due_at": "2030-01-25",
            "estimated_hours": 6,
            "owner_id": member["id"],
            "acceptance_checks": "有数据字典；有复现命令",
        },
    )
    assert response.status_code == 200, response.text
    updated = response.json()["task"]
    assert updated["title"] == "新标题"
    assert updated["estimated_hours"] == 6
    assert updated["owner_id"] == member["id"]
    assert updated["status"] == "assigned"
    assert updated["due_at"].startswith("2030-01-25")
    assert updated["spec_revision"] == 1
    manifest = blank_client.app_context.repo.require_project(project["id"])["manifest"]
    assert manifest["tasks"][0]["title"] == "新标题"


def test_due_after_the_project_deadline_is_rejected(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    response = add(blank_client, project, leader, due_at="2031-01-01")
    assert response.status_code == 400
    assert "截止时间" in response.json()["detail"]


def test_dropping_a_task_cleans_up_dependents(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    first = add(blank_client, project, leader, title="先清洗").json()["task"]
    second = add(
        blank_client, project, leader, title="再画图", depends_on=[first["manifest_key"]]
    ).json()["task"]
    assert second["dependencies"] == [first["manifest_key"]]
    response = blank_client.delete(
        f"/api/tasks/{first['id']}/plan", params={"member_id": leader}
    )
    assert response.status_code == 200, response.text
    left = blank_client.get(f"/api/projects/{project['id']}/dashboard").json()["tasks"]
    assert [row["title"] for row in left] == ["再画图"]
    assert left[0]["dependencies"] == []
    manifest = blank_client.app_context.repo.require_project(project["id"])["manifest"]
    assert [spec["id"] for spec in manifest["tasks"]] == ["T2"]


def test_a_task_with_an_artifact_cannot_be_dropped(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    # 产物只能由负责人提交：先把这条任务派给自己，再交一份东西。
    task = add(
        blank_client, project, leader, title="交过东西的任务", owner_id=leader
    ).json()["task"]
    submitted = blank_client.post(
        f"/api/tasks/{task['id']}/artifacts",
        json={"member_id": leader, "filename": "a.md", "kind": "document", "content": "# 交付"},
    )
    assert submitted.status_code == 200, submitted.text
    response = blank_client.delete(
        f"/api/tasks/{task['id']}/plan", params={"member_id": leader}
    )
    assert response.status_code == 400
    assert "作品" in response.json()["detail"]


def test_dependency_cycle_is_rejected(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    first = add(blank_client, project, leader, title="A").json()["task"]
    second = add(blank_client, project, leader, title="B", depends_on=["T1"]).json()["task"]
    response = blank_client.patch(
        f"/api/tasks/{first['id']}/plan",
        json={"member_id": leader, "depends_on": [second["manifest_key"]]},
    )
    assert response.status_code == 400
    assert "环" in response.json()["detail"]


def test_adding_a_task_keeps_the_contracts_that_already_existed(client):
    """真实项目的规约里有 contracts；加一条任务不能把它们丢掉。

    回归：以前 _manifest 从任务板重建时把 contracts 过滤空了，
    于是任何 output_contract_id 指向 C1 的任务都会在校验时报
    「task T2 references unknown contract C1」。
    """
    project = client.get("/api/bootstrap").json()["projects"][0]
    leader = next(item for item in client.get("/api/bootstrap").json()["members"] if item["role"] == "leader")
    before = client.app.state.ctx.repo.require_project(project["id"])["manifest"]
    contracts = [item["id"] for item in before["contracts"]]
    response = add(client, project, leader["id"], title="补一条带契约的项目也要能加")
    assert response.status_code == 200, response.text
    after = client.app.state.ctx.repo.require_project(project["id"])["manifest"]
    assert [item["id"] for item in after["contracts"]] == contracts
    assert any(item.get("output_contract_id") == "C1" for item in after["tasks"])



def test_a_task_due_on_the_deadline_day_is_allowed(blank_client):
    """回归：HTML 日期框给的是裸日期，曾被当成 UTC 午夜，
    于是「就排在截止那一天」被误判成晚于项目截止时间。"""
    project = new_project(blank_client, deadline="2030-02-01T23:59:00+08:00")
    leader = project["leader"]["id"]
    response = add(blank_client, project, leader, title="截止当天交付", due_at="2030-02-01")
    assert response.status_code == 200, response.text
    assert response.json()["task"]["due_at"].startswith("2030-02-01")



def test_parallel_agent_edits_on_seed_project(client):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.services.agent_tools import Toolbox

    repo = client.app.state.ctx.repo
    project = repo.list_projects()[0]["id"]
    leader = next(m for m in repo.list_members(project) if m["role"] == "leader")
    barrier = Barrier(5)

    def run(action):
        box = Toolbox(repo, project=project, actor=leader["id"], role="leader")
        barrier.wait(timeout=10)
        if action == "改派":
            return box.update_plan_task("T2", owner="李思")
        return box.add_plan_task(action)

    titles = ["新增计划", "整合报告", "制作演示文稿", "彩排验收"]
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(run, ["改派", *titles]))
    assert results[0].startswith("已更新任务")
    assert all(result.startswith("已加进任务板") for result in results[1:])
    board = repo.list_tasks(project)
    assert len({t["manifest_key"] for t in board}) == len(board) == 8
    assert {t["manifest_key"] for t in board} == {t["id"] for t in repo.require_project(project)["manifest"]["tasks"]}
    t2 = next(t for t in board if t["manifest_key"] == "T2")
    assert repo.require_member(t2["owner_id"])["name"] == "李思"
    assert repo.latest_artifact(t2["id"])


def test_plan_edit_failure_rolls_back_task_manifest_and_event(blank_client, monkeypatch):
    from app.services.plan_editor import PlanEditor

    client = blank_client
    project = new_project(client)
    repo = client.app_context.repo
    leader = project["leader"]["id"]
    url = f"/api/projects/{project['id']}/tasks"
    task = add(client, project, leader, title="调查问卷").json()["task"]
    original = repo.require_project(project["id"])["manifest"]
    seq = repo.latest_event_seq(project["id"])

    def fail(*args, **kwargs):
        raise ValueError("验证失败")

    monkeypatch.setattr(PlanEditor, "_manifest", fail)
    assert client.post(url, json={"member_id": leader, "title": "新任务"}).status_code == 400
    assert client.patch(f"/api/tasks/{task['id']}/plan", json={"member_id": leader, "title": "已改"}).status_code == 400
    assert client.delete(f"/api/tasks/{task['id']}/plan", params={"member_id": leader}).status_code == 400
    assert repo.list_tasks(project["id"]) == [task]
    assert repo.require_project(project["id"])["manifest"] == original
    assert repo.latest_event_seq(project["id"]) == seq


def test_upgrade_repairs_duplicates_and_clears_empty_task_review_flag(blank_client):
    from app.services.plan_editor import PlanEditor, upgrade_task_keys

    project = new_project(blank_client)
    pid, lead = project["id"], project["leader"]["id"]
    repo = blank_client.app_context.repo
    editor = PlanEditor(repo)
    a = editor.add(pid, lead, {"title": "调查问卷"})
    changed = editor.update(a["id"], lead, {"acceptance_checks": ["覆盖所有变量"]})
    assert not changed["projection_stale"]
    repo._write("DROP INDEX idx_tasks_project_key")
    extra = repo.create_task(project_id=pid, manifest_key=a["manifest_key"], title="重复编号的任务")
    repo.update_task(extra["id"], projection_stale=1)
    for _ in range(2):
        upgrade_task_keys(repo)
    assert repo.require_task(a["id"])["manifest_key"] == a["manifest_key"]
    assert repo.require_task(extra["id"])["manifest_key"] != a["manifest_key"]
    assert not repo.require_task(extra["id"])["projection_stale"]
    assert len(repo.require_project(pid)["manifest"]["tasks"]) == 2
    assert len([e for e in repo.list_events(pid) if e["type"] == "plan.task_renumbered"]) == 1
