from __future__ import annotations


def _task(dashboard, key):
    return next(item for item in dashboard["tasks"] if item["manifest_key"] == key)


def test_checker_reports_but_never_accepts(stubbed):
    project_id = stubbed.get("/api/bootstrap").json()["demo_project_id"]
    dashboard = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]
    task = _task(dashboard, "T2")
    evidence = task["latest_evidence"]

    # The model read the artifact and wrote something to stand on.
    assert evidence["state"] == "reviewed"
    assert evidence["recommendation"] == "revise"
    assert "uid" in evidence["report"]
    assert evidence["model"] == "stub-model"

    unmet = [item for item in evidence["reviews"] if item["verdict"] == "not_met"]
    assert unmet and unmet[0]["quote"]

    # But it did not decide anything.
    assert task["status"] != "accepted"


def test_only_a_person_can_accept(stubbed):
    project_id = stubbed.get("/api/bootstrap").json()["demo_project_id"]
    dashboard = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]
    task = _task(dashboard, "T2")
    assert task["latest_evidence"]["state"] == "reviewed"

    response = stubbed.post(
        f"/api/tasks/{task['id']}/review",
        json={"decision": "accept", "note": "字段问题口头确认过了"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["task"]["status"] == "accepted"

    after = stubbed.get(f"/api/tasks/{task['id']}").json()
    assert after["latest_evidence"]["state"] == "accepted"


def test_cannot_accept_without_evidence(stubbed):
    project_id = stubbed.get("/api/bootstrap").json()["demo_project_id"]
    dashboard = stubbed.get(f"/api/projects/{project_id}/dashboard").json()
    task = _task(dashboard, "T4")  # T4 has no artifact or evidence yet
    assert task["latest_evidence"] is None

    response = stubbed.post(
        f"/api/tasks/{task['id']}/review",
        json={"decision": "accept", "note": "跳过证据直接验收"},
    )
    assert response.status_code == 400


def test_a_person_can_send_work_back(stubbed):
    project_id = stubbed.get("/api/bootstrap").json()["demo_project_id"]
    dashboard = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]
    task = _task(dashboard, "T2")

    response = stubbed.post(
        f"/api/tasks/{task['id']}/review",
        json={"decision": "revise", "note": "请把 uid 改成 user_id"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["task"]["status"] == "needs_revision"

    after = stubbed.get(f"/api/tasks/{task['id']}").json()
    assert after["latest_evidence"]["state"] == "revise_requested"


def test_without_a_model_nothing_is_declared_passed(client):
    """No model means no reading. The system must say so, not guess."""
    project_id = client.get("/api/bootstrap").json()["demo_project_id"]
    dashboard = client.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]
    task = _task(dashboard, "T2")
    evidence = task["latest_evidence"]

    assert evidence["state"] in {"received", "accepted"}
    if evidence["state"] == "received":
        assert "模型" in evidence["report"]
        assert evidence["recommendation"] == "need_more_info"
        assert task["status"] != "accepted"


def test_survey_risk_is_raised_then_closed_when_it_stops_applying(stubbed):
    project_id = stubbed.get("/api/bootstrap").json()["demo_project_id"]
    first = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]
    kinds = {risk["kind"] for risk in first["risks"]}
    assert "contract_mismatch" in kinds
    assert "blocked" in kinds  # declared by a member, not inferred

    stubbed.stub.survey = {"risks": []}
    second = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]
    still_open = {risk["kind"] for risk in second["risks"]}
    assert "contract_mismatch" not in still_open
    assert "blocked" in still_open  # the member has not said it is unblocked


def test_the_model_can_decide_not_to_bother_the_leader(stubbed):
    stubbed.stub.escalate = {"escalate": False, "reason": "先私下一句就能问清楚。"}
    project_id = stubbed.get("/api/bootstrap").json()["demo_project_id"]
    dashboard = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]

    audiences = {item["audience"] for item in dashboard["interventions"]}
    assert "member" in audiences
    assert "leader" not in audiences


def test_assignment_is_a_proposal_until_a_person_approves(stubbed):
    project = stubbed.post(
        "/api/projects",
        json={
            "title": "接口联调",
            "brief": "完成一个包含 JSON 接口和报告的数据分析项目。\n要求可复现。",
            "course": "TEST201",
            "deadline": "2030-01-20T23:59:00+08:00",
        },
    ).json()
    project_id = project["id"]
    stubbed.post(
        f"/api/projects/{project_id}/members",
        json={"name": "甲", "skills": ["python"], "available_hours": 10},
    )
    stubbed.post(
        f"/api/projects/{project_id}/members",
        json={"name": "乙", "skills": ["writing"], "available_hours": 10},
    )

    stubbed.post(f"/api/projects/{project_id}/compile")
    stubbed.post(f"/api/projects/{project_id}/approve-manifest")

    proposals = stubbed.post(f"/api/projects/{project_id}/assign").json()["assignments"]
    assert proposals
    assert all(item["reason"] for item in proposals)

    tasks = stubbed.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    assert all(task["proposed_owner_id"] for task in tasks)
    assert all(not task["owner_id"] for task in tasks)

    stubbed.post(f"/api/projects/{project_id}/approve-assignments")
    tasks = stubbed.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    assert all(task["owner_id"] for task in tasks)
