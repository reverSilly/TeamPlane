from __future__ import annotations

from app.schemas import DagPreviewRequest, ManualAuditAction


def test_layer1_force_approve_preview_only_propagates_downstream(client, sample_project):
    project_id = sample_project["id"]
    tasks = client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    t1 = next(t for t in tasks if t["manifest_key"] == "T1")

    res = client.post(
        f"/api/tasks/{t1['id']}/dag/preview",
        json=DagPreviewRequest(action="force_approve", reason="带现有框架继续").model_dump(),
    )
    assert res.status_code == 200
    preview = res.json()["preview"]
    assert preview["status"] == "pending"
    directions = {c["direction"] for c in preview["preview"]["node_changes"]}
    assert "upstream" not in directions

    # Before approval, T1 status is unchanged
    t1_before = client.get(f"/api/tasks/{t1['id']}").json()["task"]
    assert t1_before["status"] == t1["status"]

    # Approve preview -> applies Layer 2 status & propagates downstream hook
    dec = client.post(
        f"/api/projects/{project_id}/dag/previews/{preview['id']}/decide",
        json={"approved": True, "note": "同意豁免放行"},
    )
    assert dec.status_code == 200
    assert dec.json()["preview"]["status"] == "approved"
    t1_after = client.get(f"/api/tasks/{t1['id']}").json()["task"]
    assert t1_after["status"] == "accepted"


def test_manual_audit_equal_capabilities(client, sample_project):
    project_id = sample_project["id"]
    tasks = client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    t1 = next(t for t in tasks if t["manifest_key"] == "T1")

    res = client.post(
        f"/api/tasks/{t1['id']}/manual-audit",
        json=ManualAuditAction(
            new_status="in_progress",
            progress_summary="人工确认第一部分已完成",
            notify_member_message="已看到初步进度，继续补充细节即可。",
            report_to_leader_message="T1 正在按计划推进。",
        ).model_dump(),
    )
    assert res.status_code == 200
    body = res.json()
    assert body["task"]["status"] == "in_progress"
    assert len(body["actions_taken"]) == 3
