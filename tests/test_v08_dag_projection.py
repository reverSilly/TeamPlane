from __future__ import annotations


def demo_tasks(client):
    project_id = client.get("/api/bootstrap").json()["demo_project_id"]
    tasks = {t["manifest_key"]: t for t in client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]}
    return project_id, tasks


def test_hook_pushes_snapshot_and_marks_downstream_stale(client):
    """Layer 2 is derived: an upstream move pushes a snapshot and invalidates the downstream report."""
    project_id, tasks = demo_tasks(client)
    ctx = client.app.state.ctx
    t1, t2 = tasks["T1"], tasks["T2"]

    propagated = ctx.reconciler.propagate_node_hook(project_id, t1["id"], "口径已确认")

    # The snapshot describes the *source*; the propagation list is per downstream.
    assert [item["task_id"] for item in propagated] == [t1["id"]]
    assert [item["manifest_key"] for item in propagated] == ["T1"]
    row = ctx.repo.require_task(t2["id"])
    assert [item["task_id"] for item in row["upstream_context"]] == [t1["id"]]
    assert row["upstream_context"][0]["status"] == "accepted"
    assert row["projection_stale"] == 1

    events = {e["type"] for e in client.get(f"/api/projects/{project_id}/events").json()}
    assert "dag.hook.propagated" in events
    # T1 is accepted, so the downstream owner is told to pick the new artifact up.
    assert "dag.downstream_notified" in events

    context = client.get(f"/api/tasks/{t2['id']}/context").json()
    assert context["projection_stale"] is True


def test_repeated_hook_keeps_one_snapshot_per_source(client):
    project_id, tasks = demo_tasks(client)
    ctx = client.app.state.ctx
    t1, t2 = tasks["T1"], tasks["T2"]

    ctx.reconciler.propagate_node_hook(project_id, t1["id"], "第一次")
    ctx.reconciler.propagate_node_hook(project_id, t1["id"], "第二次")

    row = ctx.repo.require_task(t2["id"])
    assert len(row["upstream_context"]) == 1
    assert row["upstream_context"][0]["note"] == "第二次"


def test_stale_audit_clears_the_flag_and_records_the_seq(stubbed):
    _, tasks = demo_tasks(stubbed)
    ctx = stubbed.app.state.ctx
    t1, t2 = tasks["T1"], tasks["T2"]
    ctx.reconciler.propagate_node_hook(t1["project_id"], t1["id"], "上游变了")
    assert ctx.repo.require_task(t2["id"])["projection_stale"] == 1

    stubbed.post(f"/api/tasks/{t2['id']}/audit")

    row = ctx.repo.require_task(t2["id"])
    assert row["projection_stale"] == 0
    assert row["projected_seq"] > 0


def test_new_artifact_version_invalidates_the_projection(client):
    _, tasks = demo_tasks(client)
    ctx = client.app.state.ctx
    t2 = tasks["T2"]
    assert ctx.repo.require_task(t2["id"])["projection_stale"] == 0

    res = client.post(
        f"/api/tasks/{t2['id']}/artifacts",
        json={"member_id": t2["owner_id"], "filename": "metrics_v2.json", "content": "{}"},
    )
    assert res.status_code == 200
    assert ctx.repo.require_task(t2["id"])["projection_stale"] == 1


def test_manual_review_desk_clears_staleness(client):
    project_id, tasks = demo_tasks(client)
    ctx = client.app.state.ctx
    t1, t2 = tasks["T1"], tasks["T2"]
    ctx.reconciler.propagate_node_hook(project_id, t1["id"], "上游变了")

    res = client.post(
        f"/api/tasks/{t2['id']}/manual-audit",
        json={"new_status": "evidence_received", "progress_summary": "人工复核完毕，保持待验收"},
    )
    assert res.status_code == 200
    row = ctx.repo.require_task(t2["id"])
    assert row["projection_stale"] == 0
    assert row["projected_seq"] > 0

def test_human_gate_also_propagates_to_downstream(client):
    """The leader's accept button is a node state change too: Layer 2 must follow it."""
    project_id, tasks = demo_tasks(client)
    ctx = client.app.state.ctx
    t2, t3 = tasks["T2"], tasks["T3"]

    res = client.post(f"/api/tasks/{t2['id']}/accept")
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "accepted"

    downstream = ctx.repo.require_task(t3["id"])
    assert [item["manifest_key"] for item in downstream["upstream_context"]] == ["T2"]
    assert downstream["upstream_context"][0]["status"] == "accepted"
    # T3 has no artifact yet, so nothing to recompute: staleness only marks live
    # projections. The snapshot itself is still pushed so the member can read it.
    assert downstream["projection_stale"] == 0

    events = {e["type"] for e in client.get(f"/api/projects/{project_id}/events").json()}
    assert "dag.hook.propagated" in events
