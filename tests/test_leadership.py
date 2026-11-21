from __future__ import annotations

BRIEF = "做一个能跑的小组作业项目：先编译任务，再分配负责人。"


def _project(client, owner="张三"):
    resp = client.post(
        "/api/projects",
        json={
            "title": "组长变更样例",
            "brief": BRIEF,
            "course": "CS337",
            "deadline": "2030-04-01T00:00:00",
            "owner_name": owner,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_creator_becomes_the_leader(blank_client):
    project = _project(blank_client, owner="李四")
    assert project["leader"]["name"] == "李四"
    assert project["leader"]["role"] == "leader"
    members = blank_client.get("/api/bootstrap", params={"project_id": project["id"]}).json()["members"]
    assert [m["role"] for m in members] == ["leader"]


def test_leader_can_be_changed_and_old_leader_steps_down(blank_client):
    project = _project(blank_client, owner="张三")
    repo = blank_client.app_context.repo
    follower = repo.add_member(project_id=project["id"], name="王五", role="member")

    resp = blank_client.post(
        f"/api/projects/{project['id']}/leader", json={"member_id": follower["id"]}
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["leader"]["name"] == "王五"
    roles = {m["name"]: m["role"] for m in payload["members"]}
    assert roles == {"张三": "member", "王五": "leader"}

    events = [e for e in repo.list_events(project["id"]) if e["type"] == "member.role_changed"]
    assert len(events) == 2


def test_leader_change_is_idempotent_for_the_current_leader(blank_client):
    project = _project(blank_client, owner="张三")
    leader_id = project["leader"]["id"]
    resp = blank_client.post(
        f"/api/projects/{project['id']}/leader", json={"member_id": leader_id}
    )
    assert resp.status_code == 200
    repo = blank_client.app_context.repo
    assert [e for e in repo.list_events(project["id"]) if e["type"] == "member.role_changed"] == []


def test_unknown_member_is_a_404(blank_client):
    project = _project(blank_client)
    resp = blank_client.post(
        f"/api/projects/{project['id']}/leader", json={"member_id": "mbr_missing"}
    )
    assert resp.status_code == 404
