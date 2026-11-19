from __future__ import annotations

from pathlib import Path

from app.schemas import DagPreviewRequest, ManualAuditAction
from app.services.extractors import ExtractorRegistry, resolve_artifact_path


def test_layer1_force_approve_preview_only_propagates_downstream(client):
    project_id = client.get("/api/bootstrap").json()["demo_project_id"]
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

    t1_before = client.get(f"/api/tasks/{t1['id']}").json()["task"]
    assert t1_before["status"] == t1["status"]

    dec = client.post(
        f"/api/projects/{project_id}/dag/previews/{preview['id']}/decide",
        json={"approved": True, "note": "同意豁免放行"},
    )
    assert dec.status_code == 200
    assert dec.json()["preview"]["status"] == "approved"
    t1_after = client.get(f"/api/tasks/{t1['id']}").json()["task"]
    assert t1_after["status"] == "accepted"


def test_manual_audit_equal_capabilities(client):
    project_id = client.get("/api/bootstrap").json()["demo_project_id"]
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
    assert body["task"]["projection_stale"] == 0
    assert len(body["actions_taken"]) == 3


def test_artifact_full_team_download_and_relative_storage(client):
    boot = client.get("/api/bootstrap").json()
    project_id = boot["demo_project_id"]
    member = next(m for m in boot["members"] if m["name"] == "陈可")
    ws = client.get(f"/api/projects/{project_id}/members/{member['id']}/workspace").json()
    task_id = ws["tasks"][0]["id"]

    payload = b"\x89PNG\r\n\x1a\n\x00\x00hello-binary"
    up = client.post(
        f"/api/tasks/{task_id}/artifacts/upload",
        data={"member_id": member["id"], "kind": "image"},
        files={"file": ("demo.png", payload, "image/png")},
    )
    assert up.status_code == 200, up.text
    art = up.json()["artifact"]
    assert not Path(art["content_path"]).is_absolute()
    assert art["content_path"].startswith(f"{project_id}/artifacts/{task_id}/")

    dl = client.get(f"/api/artifacts/{art['id']}/download")
    assert dl.status_code == 200
    assert dl.content == payload


def test_copilot_multi_turn_history_persists(client):
    boot = client.get("/api/bootstrap").json()
    project_id = boot["demo_project_id"]
    member = next(m for m in boot["members"] if m["name"] == "陈可")

    r1 = client.post(
        f"/api/projects/{project_id}/copilot/leader",
        json={"message": "第一轮问题"},
    )
    r2 = client.post(
        f"/api/projects/{project_id}/copilot/leader",
        json={"message": "第二轮追问"},
    )
    assert r1.status_code == 200 and r2.status_code == 200

    hist = client.get(f"/api/projects/{project_id}/copilot/history").json()
    assert [t["question"] for t in hist["turns"]] == ["第一轮问题", "第二轮追问"]

    m1 = client.post(
        f"/api/projects/{project_id}/members/{member['id']}/copilot",
        json={"message": "我的下一步是什么？"},
    )
    assert m1.status_code == 200
    mhist = client.get(
        f"/api/projects/{project_id}/copilot/history",
        params={"member_id": member["id"]},
    ).json()
    assert [t["question"] for t in mhist["turns"]] == ["我的下一步是什么？"]


def test_event_sourcing_monotonic_seq_and_write_time_projection(stubbed):
    boot = stubbed.get("/api/bootstrap").json()
    project_id = boot["demo_project_id"]
    tasks = stubbed.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    t2 = next(t for t in tasks if t["manifest_key"] == "T2")

    sub = stubbed.post(
        f"/api/tasks/{t2['id']}/artifacts",
        json={
            "member_id": t2["owner_id"],
            "filename": "metrics_v2.json",
            "kind": "data",
            "content": '{"user_id": "u_001", "distance_km": 3.2}',
        },
    )
    assert sub.status_code == 200, sub.text

    t2_after = stubbed.get(f"/api/tasks/{t2['id']}").json()["task"]
    assert t2_after["projection_stale"] == 0
    assert t2_after["projected_seq"] > 0

    events = stubbed.get(f"/api/projects/{project_id}/events", params={"limit": 50}).json()
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs, reverse=True)
    assert len(seqs) == len(set(seqs))
    assert any(e["type"] == "audit.projected" for e in events)


def test_dag_preview_rejects_cycles_and_syncs_manifest_with_optimistic_lock(client):
    project_id = client.get("/api/bootstrap").json()["demo_project_id"]
    tasks = client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    t1 = next(t for t in tasks if t["manifest_key"] == "T1")
    t2 = next(t for t in tasks if t["manifest_key"] == "T2")

    # Self-loop or cycle (T2 already depends on T1, so T1 -> T2 creates a cycle)
    bad_cycle = client.post(
        f"/api/tasks/{t1['id']}/dag/preview",
        json=DagPreviewRequest(
            action="update_spec",
            reason="引入环路测试",
            updated_dependencies=["T2"],
        ).model_dump(),
    )
    assert bad_cycle.status_code == 400

    # Unknown dependency key
    bad_dep = client.post(
        f"/api/tasks/{t1['id']}/dag/preview",
        json=DagPreviewRequest(
            action="update_spec",
            reason="未知依赖测试",
            updated_dependencies=["T_NON_EXISTENT"],
        ).model_dump(),
    )
    assert bad_dep.status_code == 400

    # Valid Spec update preview -> approve -> syncs to projects.manifest_json
    good = client.post(
        f"/api/tasks/{t2['id']}/dag/preview",
        json=DagPreviewRequest(
            action="update_spec",
            reason="收紧验收标准并切换组长终审",
            updated_criteria=["字段完全符合 C1 契约", "附带可复现脚本"],
            updated_release_policy="leader_gate",
        ).model_dump(),
    )
    assert good.status_code == 200, good.text
    preview_id = good.json()["preview"]["id"]

    # Second preview created at the same seq will become stale once the first is approved
    stale_preview = client.post(
        f"/api/tasks/{t1['id']}/dag/preview",
        json=DagPreviewRequest(action="force_approve", reason="并发测试").model_dump(),
    ).json()["preview"]["id"]

    dec = client.post(
        f"/api/projects/{project_id}/dag/previews/{preview_id}/decide",
        json={"approved": True, "note": "确认更新 Spec"},
    )
    assert dec.status_code == 200, dec.text

    dash = client.get(f"/api/projects/{project_id}/dashboard").json()
    manifest_t2 = next(t for t in dash["project"]["manifest"]["tasks"] if t["id"] == "T2")
    assert manifest_t2["acceptance_checks"] == ["字段完全符合 C1 契约", "附带可复现脚本"]
    assert manifest_t2["release_policy"] == "leader_gate"

    # Approving stale preview fails with 400 due to base_seq optimistic lock
    stale_dec = client.post(
        f"/api/projects/{project_id}/dag/previews/{stale_preview}/decide",
        json={"approved": True, "note": "应被乐观锁拦截"},
    )
    assert stale_dec.status_code == 400


def test_reconciler_failure_never_closes_open_risks(stubbed):
    project_id = stubbed.get("/api/bootstrap").json()["demo_project_id"]
    first = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]
    assert any(r["kind"] == "contract_mismatch" for r in first["risks"])

    # Simulate model/endpoint failure (None instead of valid {"risks": []})
    stubbed.stub.survey = None
    second = stubbed.post(f"/api/projects/{project_id}/agent/run").json()["dashboard"]
    assert any(r["kind"] == "contract_mismatch" for r in second["risks"])

    events = stubbed.get(f"/api/projects/{project_id}/events", params={"limit": 30}).json()
    assert any(e["type"] == "reconciler.scan_failed" for e in events)


def test_extractor_registry_extensibility_and_path_safety(tmp_path):
    class CustomJsonSummaryExtractor:
        name = "custom_foo"

        def supports(self, path: Path, suffix: str) -> bool:
            return suffix == ".foo"

        def extract(self, path: Path) -> tuple[str | None, str]:
            return f"CUSTOM:{path.read_text(encoding='utf-8')}", ""

    reg = ExtractorRegistry.default()
    reg.register(CustomJsonSummaryExtractor(), prepend=True)

    f = tmp_path / "proj_1" / "artifacts" / "tsk_1" / "art_1_demo.foo"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("hello", encoding="utf-8")

    resolved = resolve_artifact_path(tmp_path, "proj_1/artifacts/tsk_1/art_1_demo.foo")
    assert resolved == f.resolve()
    assert resolve_artifact_path(tmp_path, "../../etc/passwd") is None

    text, _ = reg.extract(resolved)
    assert text == "CUSTOM:hello"
