from __future__ import annotations

import io
import zipfile

from app.agents.policy import assert_allowed_route


def test_demo_cycle_produces_reports_risks_and_drafts(stubbed):
    project_id = stubbed.get("/api/bootstrap").json()["demo_project_id"]
    response = stubbed.post(f"/api/projects/{project_id}/agent/run")
    assert response.status_code == 200, response.text
    dashboard = response.json()["dashboard"]

    task_by_key = {task["manifest_key"]: task for task in dashboard["tasks"]}
    evidence = task_by_key["T2"]["latest_evidence"]
    assert evidence["state"] in {"reviewed", "revise_requested", "accepted"}
    assert evidence["report"]

    kinds = {risk["kind"] for risk in dashboard["risks"]}
    assert "contract_mismatch" in kinds
    assert "blocked" in kinds

    audiences = {item["audience"] for item in dashboard["interventions"]}
    assert "member" in audiences
    assert "leader" in audiences
    for item in dashboard["interventions"]:
        assert_allowed_route(item["audience"], item["channel"])

    assert dashboard["replans"]
    assert all(item["status"] == "proposed" for item in dashboard["replans"])


def test_workflow_is_idempotent_on_second_run(stubbed):
    project_id = stubbed.get("/api/bootstrap").json()["demo_project_id"]
    first = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]
    second = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]

    assert len(second["risks"]) == len(first["risks"])
    assert len(second["replans"]) == len(first["replans"])
    assert len(second["interventions"]) == len(first["interventions"])


def test_member_workspace_sees_full_project_and_allows_arbitrary_upload(stubbed):
    boot = stubbed.get("/api/bootstrap").json()
    project_id = boot["demo_project_id"]
    member = next(item for item in boot["members"] if item["name"] == "陈可")
    stubbed.post(f"/api/projects/{project_id}/agent/run")

    response = stubbed.get(f"/api/projects/{project_id}/members/{member['id']}/workspace")
    assert response.status_code == 200
    workspace = response.json()
    assert all(task["owner_id"] == member["id"] for task in workspace["tasks"])
    assert {task["title"] for task in workspace["tasks"]} == {"交互图表与验证"}
    assert len(workspace["project_tasks"]) == 4

    target_task = workspace["tasks"][0]
    upload = stubbed.post(
        f"/api/tasks/{target_task['id']}/artifacts/upload",
        data={"member_id": member["id"], "kind": "document"},
        files={"file": ("chart_preview.png", b"\x89PNG\r\n\x1a\n\x00\x00", "image/png")},
    )
    assert upload.status_code == 200, upload.text
    assert upload.json()["artifact"]["filename"] == "chart_preview.png"

    messages = stubbed.get(
        f"/api/projects/{project_id}/members/{member['id']}/messages"
    )
    assert messages.status_code == 200
    items = messages.json()["messages"]
    assert items
    ack = stubbed.post(
        f"/api/interventions/{items[0]['id']}/ack",
        json={"member_id": member["id"], "note": "已收到"},
    )
    assert ack.status_code == 200
    assert ack.json()["status"] == "acknowledged"


def test_full_blank_project_lifecycle_without_llm_falls_back_to_manual(blank_client):
    deadline = "2030-01-20T23:59:00+08:00"
    project = blank_client.post(
        "/api/projects",
        json={
            "title": "课程设计",
            "brief": "完成一个包含 JSON 接口和报告的数据分析项目。\n要求可复现。",
            "course": "TEST101",
            "deadline": deadline,
        },
    ).json()
    project_id = project["id"]

    member = blank_client.post(
        f"/api/projects/{project_id}/members",
        json={
            "name": "测试成员",
            "skills": ["python", "writing", "data analysis"],
            "available_hours": 20,
            "preferences": ["数据清洗"],
        },
    ).json()

    compiled = blank_client.post(f"/api/projects/{project_id}/compile")
    assert compiled.status_code == 200, compiled.text
    assert len(compiled.json()["tasks"]) == 1
    assert blank_client.post(f"/api/projects/{project_id}/approve-manifest").status_code == 200

    tasks = blank_client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    first = tasks[0]
    edit = blank_client.patch(
        f"/api/projects/{project_id}/assignments/{first['id']}",
        json={"owner_id": member["id"], "note": "人工指定负责人"},
    )
    assert edit.status_code == 200, edit.text
    approve = blank_client.post(f"/api/projects/{project_id}/approve-assignments")
    assert approve.status_code == 200, approve.text

    submit = blank_client.post(
        f"/api/tasks/{first['id']}/artifacts",
        json={
            "member_id": member["id"],
            "filename": "design.md",
            "kind": "document",
            "content": "# 方案\n\n手工提交设计稿。",
        },
    )
    assert submit.status_code == 200, submit.text

    run = blank_client.post(f"/api/projects/{project_id}/agent/run")
    assert run.status_code == 200, run.text
    task = run.json()["dashboard"]["tasks"][0]
    assert task["latest_evidence"]["state"] == "manual_review_required"
    assert task["status"] != "accepted"

    accepted = blank_client.post(
        f"/api/tasks/{first['id']}/manual-audit",
        json={"new_status": "accepted", "progress_summary": "人工审核通过"},
    )
    assert accepted.status_code == 200
    assert accepted.json()["task"]["status"] == "accepted"

    package = blank_client.get(f"/api/projects/{project_id}/delivery.zip")
    assert package.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(package.content))
    assert "manifest.json" in archive.namelist()
    assert "report.md" in archive.namelist()
    assert any(name.endswith("design.md") for name in archive.namelist())


def test_replan_decision_does_not_auto_reassign(stubbed):
    project_id = stubbed.get("/api/bootstrap").json()["demo_project_id"]
    dashboard = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]
    proposal = dashboard["replans"][0]
    before = {task["id"]: task["owner_id"] for task in dashboard["tasks"]}

    response = stubbed.post(f"/api/replans/{proposal['id']}/decision", json={"accepted": True})
    assert response.status_code == 200
    after = {
        task["id"]: task["owner_id"]
        for task in stubbed.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    }
    assert before == after
