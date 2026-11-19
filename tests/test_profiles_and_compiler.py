from __future__ import annotations


def test_independent_profile_module_ingests_survey_and_github_signals(client):
    boot = client.get("/api/bootstrap").json()
    project_id = boot["demo_project_id"]
    member = next(m for m in boot["members"] if m["name"] == "陈可")

    providers = client.get("/api/profiles/providers").json()["providers"]
    assert {"manual", "survey", "github"}.issubset(set(providers))

    # 1. Ingest from survey questionnaire
    r1 = client.post(
        f"/api/projects/{project_id}/profiles/{member['id']}/ingest",
        json={
            "provider": "survey",
            "payload": {
                "survey_id": "srv_fall2026",
                "skills": ["React", "DataViz"],
                "preferred_roles": ["frontend", "visualization"],
                "available_hours_per_week": 12,
                "notes": "擅长前端与可视化图表",
            },
        },
    )
    assert r1.status_code == 200, r1.text

    # 2. Ingest from GitHub public metadata (non-destructive merge)
    r2 = client.post(
        f"/api/projects/{project_id}/profiles/{member['id']}/ingest",
        json={
            "provider": "github",
            "payload": {
                "username": "chenke-dev",
                "profile": {"bio": "CS undergrad"},
                "repos": [
                    {"name": "viz-a", "language": "TypeScript", "topics": ["echarts"]},
                    {"name": "viz-b", "language": "TypeScript", "topics": ["react"]},
                    {"name": "viz-c", "language": "TypeScript", "topics": ["d3"]},
                ],
            },
        },
    )
    assert r2.status_code == 200, r2.text
    prof = r2.json()["profile"]
    skill_names = {s["skill"] for s in prof["skills"]}
    assert {"React", "DataViz", "TypeScript", "echarts"}.issubset(skill_names)
    assert prof["external_links"]["github"] == "https://github.com/chenke-dev"
    assert len(prof["source_snapshots"]) == 2

    # 3. Compiler-facing summary endpoint returns merged profiles
    listed = client.get(f"/api/projects/{project_id}/profiles").json()["profiles"]
    me = next(p for p in listed if p["member_id"] == member["id"])
    assert me["available_hours_per_week"] == 12.0
    assert "frontend" in me["preferred_roles"]


def test_independent_compiler_partial_edit_and_reassignment_requires_leader_approval(client):
    boot = client.get("/api/bootstrap").json()
    project_id = boot["demo_project_id"]
    members = [m for m in boot["members"] if m["role"] != "observer"]
    tasks_before = client.get(f"/api/projects/{project_id}/dashboard").json()["tasks"]
    t2 = next(t for t in tasks_before if t["manifest_key"] == "T2")
    new_owner = next(m for m in members if m["id"] != t2["owner_id"])

    # 1. Create isolated compiler partial_edit session
    sess_resp = client.post(
        f"/api/projects/{project_id}/compiler/sessions",
        json={"mode": "partial_edit"},
    )
    assert sess_resp.status_code == 200, sess_resp.text
    session_id = sess_resp.json()["session"]["id"]

    # 2. Upload and inspect a project source doc inside the session
    up = client.post(
        f"/api/projects/{project_id}/compiler/sessions/{session_id}/sources",
        data={"channel": "canvas"},
        files={"file": ("rubric.md", b"# Rubric\nMust include reproducibility test.", "text/markdown")},
    )
    assert up.status_code == 200, up.text
    doc_id = up.json()["source"]["id"]

    inspected = client.get(
        f"/api/projects/{project_id}/compiler/sessions/{session_id}/sources/{doc_id}"
    ).json()
    assert "reproducibility test" in inspected["content"]

    # 3. Invalid cycle during draft iteration is rejected with 400
    bad = client.post(
        f"/api/projects/{project_id}/compiler/sessions/{session_id}/iterate",
        json={
            "instruction": "引入非法环路",
            "patch_operations": [
                {"op": "update_task", "task_key": "T1", "depends_on": ["T2"]}
            ],
        },
    )
    assert bad.status_code == 400

    # 4. Multi-turn partial edit: reassign T2 owner + update T2 criteria + add T5
    it = client.post(
        f"/api/projects/{project_id}/compiler/sessions/{session_id}/iterate",
        json={
            "instruction": "将 T2 改派给新负责人，补充复现要求，并新增 T5 压测任务",
            "patch_operations": [
                {
                    "op": "reassign_task",
                    "task_key": "T2",
                    "owner_id": new_owner["id"],
                    "reason": "平衡工作量",
                },
                {
                    "op": "update_task",
                    "task_key": "T2",
                    "acceptance_checks": ["字段符合 C1 契约", "附带一键复现脚本"],
                    "release_policy": "leader_gate",
                },
                {
                    "op": "add_task",
                    "task_key": "T5",
                    "title": "端到端集成测试",
                    "description": "在最终演示前跑通全链路",
                    "depends_on": ["T4"],
                    "owner_id": new_owner["id"],
                    "acceptance_checks": ["演示脚本零报错"],
                },
            ],
        },
    )
    assert it.status_code == 200, it.text

    # Before commit & approval, Core Layer 1 tasks are completely untouched
    t2_mid = client.get(f"/api/tasks/{t2['id']}").json()["task"]
    assert t2_mid["owner_id"] == t2["owner_id"]

    # 5. Commit draft -> creates pending Layer 1 dag_previews entry
    committed = client.post(
        f"/api/projects/{project_id}/compiler/sessions/{session_id}/commit",
        json={"reason": "按新评分细则调整分工与新增集成测试"},
    )
    assert committed.status_code == 200, committed.text
    preview = committed.json()["preview"]
    assert preview["status"] == "pending"
    assert preview["action"] == "compiler_patch"

    # Still untouched before leader approval
    t2_before_approve = client.get(f"/api/tasks/{t2['id']}").json()["task"]
    assert t2_before_approve["owner_id"] == t2["owner_id"]

    # 6. Leader approves preview -> Layer 1 Spec DAG + manifest_json updated atomically
    dec = client.post(
        f"/api/projects/{project_id}/dag/previews/{preview['id']}/decide",
        json={"approved": True, "note": "同意改派并新增 T5"},
    )
    assert dec.status_code == 200, dec.text

    dash_after = client.get(f"/api/projects/{project_id}/dashboard").json()
    by_key = {t["manifest_key"]: t for t in dash_after["tasks"]}
    assert by_key["T2"]["owner_id"] == new_owner["id"]
    assert by_key["T2"]["release_policy"] == "leader_gate"
    assert "T5" in by_key
    assert by_key["T5"]["owner_id"] == new_owner["id"]
    manifest_keys = {t["id"] for t in dash_after["project"]["manifest"]["tasks"]}
    assert "T5" in manifest_keys


def test_webui_exposes_compiler_and_profiles_workbenches(client):
    home = client.get("/")
    assert home.status_code == 200
    assert 'data-view="compiler"' in home.text
    assert 'data-view="profiles"' in home.text
    assert "/static/workbench.js" in home.text

    js = client.get("/static/workbench.js")
    assert js.status_code == 200
    assert "/compiler/sessions" in js.text
    assert "/profiles/" in js.text
