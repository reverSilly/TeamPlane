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
    assert evidence["state"] in {"reviewed", "accepted"}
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


def test_member_workspace_sees_full_project_and_allows_arbitrary_upload(client):
    boot = client.get("/api/bootstrap").json()
    project_id = boot["demo_project_id"]
    member = next(item for item in boot["members"] if item["name"] == "陈可")
    client.post(f"/api/projects/{project_id}/agent/run")

    response = client.get(f"/api/projects/{project_id}/members/{member['id']}/workspace")
    assert response.status_code == 200
    workspace = response.json()
    assert all(task["owner_id"] == member["id"] for task in workspace["tasks"])
    assert {task["title"] for task in workspace["tasks"]} == {"交互图表与验证"}
    # Member can see the entire project's tasks across all stages.
    assert len(workspace["project_tasks"]) == 4

    # Arbitrary binary file upload works without requiring UTF-8 text.
    target_task = workspace["tasks"][0]
    upload = client.post(
        f"/api/tasks/{target_task['id']}/artifacts/upload",
        data={"member_id": member["id"], "kind": "document"},
        files={"file": ("chart_preview.png", b"\x89PNG\r\n\x1a\n\x00\x00", "image/png")},
    )
    assert upload.status_code == 200, upload.text
    assert upload.json()["artifact"]["filename"] == "chart_preview.png"

    messages = client.get(
        f"/api/projects/{project_id}/members/{member['id']}/messages"
    )
    assert messages.status_code == 200
    items = messages.json()["messages"]
    assert items
    ack = client.post(
        f"/api/interventions/{items[0]['id']}/ack",
        json={"member_id": member["id"], "note": "已收到"},
    )
    assert ack.status_code == 200
    assert ack.json()["status"] == "acknowledged"


def test_full_blank_project_lifecycle(blank_client):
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
    assert len(compiled.json()["tasks"]) == 4
    assert blank_client.post(f"/api/projects/{project_id}/approve-manifest").status_code == 200

    proposals = blank_client.post(f"/api/projects/{project_id}/assign")
    assert proposals.status_code == 200, proposals.text
    assert len(proposals.json()["assignments"]) == 4
    assert all(item["reason"] for item in proposals.json()["assignments"])
    assert blank_client.post(f"/api/projects/{project_id}/approve-assignments").status_code == 200

    tasks = blank_client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    first = next(task for task in tasks if task["manifest_key"] == "T1")
    submit = blank_client.post(
        f"/api/tasks/{first['id']}/artifacts",
        json={
            "member_id": member["id"],
            "filename": "design.md",
            "kind": "document",
            "content": (
                "# 方案\n\n本项目明确输入为课程提供的原始数据，输出为清洗后的 JSON 和最终报告。"
                "缺失值采用中位数填充，异常值按三倍标准差剔除。复现命令和随机种子均记录在脚本中。"
            ),
        },
    )
    assert submit.status_code == 200, submit.text

    run = blank_client.post(f"/api/projects/{project_id}/agent/run")
    assert run.status_code == 200, run.text
    task = next(
        item for item in run.json()["dashboard"]["tasks"] if item["manifest_key"] == "T1"
    )
    assert task["latest_evidence"]["state"] == "received"
    assert task["status"] != "accepted"

    accepted = blank_client.post(
        f"/api/tasks/{first['id']}/review", json={"decision": "accept", "note": "人工看过"}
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
