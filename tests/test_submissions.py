"""作品提交链：任务提交区 -> 草稿库 -> 通知组长 -> 验收后自动进成果库。"""
from __future__ import annotations

import json

from app.services.agent_tools import Toolbox
from app.services.plan_editor import PlanEditor


DEADLINE = "2030-02-01T23:59:00+08:00"


def new_project(client) -> dict:
    response = client.post("/api/projects", json={
        "title": "骑行数据分析",
        "brief": "做一份城市骑行数据分析报告：清洗数据、出图表、写结论。",
        "course": "TEST301",
        "deadline": DEADLINE,
    })
    assert response.status_code == 200, response.text
    return response.json()


def setup_task(client):
    project = new_project(client)
    repo = client.app_context.repo
    leader = project["leader"]
    member = repo.add_member(project_id=project["id"], name="李思", available_hours=8)
    task = PlanEditor(repo).add(project["id"], leader["id"], {
        "title": "清洗口径与字段设计",
        "description": "把字段口径写清楚。",
        "owner_id": member["id"],
        "estimated_hours": 3,
        "acceptance_checks": ["字段符合 C1", "留下复现命令"],
        "due_at": None,
    })
    return project, leader, member, task


def upload_artifact(client, task_id: str, member_id: str, name: str, body: bytes):
    return client.post(
        f"/api/tasks/{task_id}/artifacts/upload",
        data={"member_id": member_id, "share_sample": "false"},
        files={"file": (name, body, "text/plain")},
    )


def test_submitting_from_the_task_area_writes_a_draft_and_notifies_the_leader(blank_client):
    project, leader, member, task = setup_task(blank_client)
    repo = blank_client.app_context.repo

    response = upload_artifact(
        blank_client, task["id"], member["id"], "清洗脚本.py",
        "把缺失值按字段说明处理，并附上复现命令。".encode("utf-8"),
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["artifact"]["id"].startswith("art_")
    assert payload["draft"]["current_version"] == 1
    assert payload["submission"]["status"] == "submitted"

    fresh = repo.require_task(task["id"])
    assert fresh["status"] == "evidence_received"

    links = repo.pending_submissions(project["id"])
    assert len(links) == 1
    assert links[0]["task_id"] == task["id"]
    assert links[0]["member_name"] == "李思"
    assert links[0]["filename"] == "清洗脚本.py"

    notices = repo.list_notifications(project["id"], leader["id"], status="unread")
    related = [n for n in notices if n["kind"] == "submission_review"]
    assert related, notices
    assert "李思" in related[0]["title"]
    assert "草稿库" in related[0]["body"]


def test_a_second_upload_appends_a_new_version_to_the_same_draft(blank_client):
    project, leader, member, task = setup_task(blank_client)

    first = upload_artifact(
        blank_client, task["id"], member["id"], "清洗脚本.py", b"v1: missing values dropped."
    )
    second = upload_artifact(
        blank_client, task["id"], member["id"], "清洗脚本.py", b"v2: missing values documented."
    )
    assert first.status_code == 200 and second.status_code == 200
    one = first.json()
    two = second.json()
    assert two["draft"]["id"] == one["draft"]["id"]
    assert two["draft"]["current_version"] == 2
    versions = [v["version"] for v in two["draft"]["versions"]]
    assert versions == [2, 1]


def test_agent_tool_submits_text_upload_and_skill_output(blank_client):
    project, leader, member, task = setup_task(blank_client)
    ctx = blank_client.app_context
    box = Toolbox(
        ctx.repo, project=project["id"], actor=member["id"], role="member", record=False,
        community=ctx.community, uploads=ctx.uploads, submissions=ctx.submissions,
    )

    text = box.submit_task_artifact(
        task=task["id"], content="字段说明：缺失值按字段文档处理。", filename="说明.md",
    )
    assert "已提交到" in text
    assert "草稿库" in text
    assert "审阅" in text

    upload = blank_client.post(
        f"/api/projects/{project['id']}/copilot/uploads",
        data={"member_id": member["id"]},
        files={"file": ("附件说明.md", "附件正文".encode("utf-8"), "text/plain")},
    )
    assert upload.status_code == 200, upload.text
    upload_id = upload.json()["upload"]["id"]
    second = box.submit_task_artifact(task=task["id"], upload_id=upload_id)
    assert "附件说明.md" in second

    # 成员不能替别人的任务提交。
    other_task = PlanEditor(ctx.repo).add(project["id"], leader["id"], {
        "title": "组长的任务", "owner_id": leader["id"], "estimated_hours": 1,
    })
    denied = box.submit_task_artifact(task=other_task["id"], content="x", filename="x.md")
    assert "负责人不是你" in denied


def test_member_cannot_submit_to_someone_elses_task(blank_client):
    project, leader, member, task = setup_task(blank_client)
    response = upload_artifact(
        blank_client, task["id"], leader["id"], "别人的.md", b"not mine"
    )
    assert response.status_code == 403, response.text


def test_accepting_a_submission_promotes_it_into_the_deliverable_library(blank_client):
    project, leader, member, task = setup_task(blank_client)
    repo = blank_client.app_context.repo

    uploaded = upload_artifact(
        blank_client, task["id"], member["id"], "清洗脚本.py",
        "缺失值按字段说明处理；复现命令：python clean.py。".encode("utf-8"),
    ).json()
    draft_id = uploaded["draft"]["id"]
    assert repo._one("SELECT status FROM deliverables WHERE project_id=?", (project["id"],)) is None

    fresh = repo.require_task(task["id"])
    response = blank_client.post(f"/api/tasks/{task['id']}/review", json={
        "decision": "accept",
        "note": "字段口径写清楚了，通过。",
        "expected_updated_at": fresh["updated_at"],
    })
    assert response.status_code == 200, response.text
    summary = response.json()["submission"]
    assert summary is not None
    deliverable = summary["deliverable"]
    assert deliverable["status"] == "approved"
    assert deliverable["task_id"] == task["id"]
    assert deliverable["submitted_by"] == leader["id"]
    assert deliverable["origin_member_id"] == member["id"]
    assert deliverable["author_names"] == "李思"

    stored = repo._one("SELECT * FROM deliverables WHERE id=?", (deliverable["id"],))
    assert stored["ai_state"] == "pass"
    assert stored["ai_summary"]
    assert stored["ai_checks"]

    link = repo.latest_submission(task["id"])
    assert link["status"] == "approved"
    assert link["deliverable_id"] == deliverable["id"]
    assert link["draft_id"] == draft_id

    after = repo.pending_submissions(project["id"])
    assert after == []
    events = [e["type"] for e in repo.list_events(project["id"])]
    assert "submission.promoted" in events


def test_revising_marks_the_submission_revision_requested_and_creates_no_deliverable(blank_client):
    project, leader, member, task = setup_task(blank_client)
    repo = blank_client.app_context.repo
    upload_artifact(blank_client, task["id"], member["id"], "清洗脚本.py", b"only one field")
    fresh = repo.require_task(task["id"])

    response = blank_client.post(f"/api/tasks/{task['id']}/review", json={
        "decision": "revise",
        "note": "字段说明只有一行，补上复现步骤。",
        "expected_updated_at": fresh["updated_at"],
    })
    assert response.status_code == 200, response.text
    link = repo.latest_submission(task["id"])
    assert link["status"] == "revision_requested"
    assert link["deliverable_id"] == ""
    assert repo._one("SELECT id FROM deliverables WHERE project_id=?", (project["id"],)) is None


def test_manual_audit_accepted_also_promotes(blank_client):
    project, leader, member, task = setup_task(blank_client)
    repo = blank_client.app_context.repo
    upload_artifact(blank_client, task["id"], member["id"], "清洗脚本.py", b"field notes and command")
    fresh = repo.require_task(task["id"])

    response = blank_client.post(f"/api/tasks/{task['id']}/manual-audit", json={
        "reviewer_id": leader["id"],
        "expected_updated_at": fresh["updated_at"],
        "new_status": "accepted",
        "progress_summary": "审读台通过",
    })
    assert response.status_code == 200, response.text
    link = repo.latest_submission(task["id"])
    assert link["status"] == "approved"
    assert link["deliverable_id"]


def test_deliverable_keeps_every_draft_author_after_leader_archives_it(blank_client):
    project, leader, member, task = setup_task(blank_client)
    repo = blank_client.app_context.repo
    second = repo.add_member(project_id=project["id"], name="王博", available_hours=6)

    upload_artifact(blank_client, task["id"], member["id"], "清洗脚本.py", b"v1 from Li Si")
    # 任务改派后，第二位成员也能提交；成果归档时不能把作者全算成组长。
    PlanEditor(repo).update(task["id"], leader["id"], {"owner_id": second["id"]})
    upload_artifact(blank_client, task["id"], second["id"], "清洗脚本.py", b"v2 from Wang Bo")
    fresh = repo.require_task(task["id"])
    response = blank_client.post(f"/api/tasks/{task['id']}/review", json={
        "decision": "accept",
        "note": "两版都看了，通过。",
        "expected_updated_at": fresh["updated_at"],
    })
    assert response.status_code == 200, response.text
    deliverable = response.json()["submission"]["deliverable"]
    assert deliverable["submitted_by"] == leader["id"]
    assert deliverable["origin_member_name"] == "王博"
    assert deliverable["author_names"] == "王博、李思"
    assert [author["name"] for author in deliverable["authors"]] == ["王博", "李思"]

    overview = blank_client.get(
        f"/api/projects/{project['id']}/community?member_id={leader['id']}"
    ).json()
    card = next(item for item in overview["deliverables"] if item["id"] == deliverable["id"])
    assert card["author_names"] == "王博、李思"


def test_two_revisions_pending_queue_and_exported_bytes(blank_client, tmp_path):
    import io
    import shutil
    import zipfile
    from app.services.artifact_paths import reconnect
    from app.services.delivery import DeliveryService

    client = blank_client
    project, leader, member, task = setup_task(client)
    ctx = client.app_context
    first, second = [
        upload_artifact(client, task["id"], member["id"], "same.md", content).json()["artifact"]
        for content in (b"first draft", b"verified revision")
    ]
    assert [s["artifact_id"] for s in ctx.repo.pending_submissions(project["id"])] == [second["id"]]
    review = f"/api/tasks/{task['id']}/review"
    stale = client.post(review, json={"decision": "accept", "note": "old", "expected_artifact_id": first["id"]})
    assert stale.status_code == 400
    for _ in range(2):
        response = client.post(review, json={"decision": "accept", "note": "ok", "expected_artifact_id": second["id"]})
        assert response.status_code == 200, response.text
    assert ctx.repo.pending_submissions(project["id"]) == []
    links = ctx.repo._all("SELECT status FROM submission_links WHERE task_id=?", (task["id"],))
    assert sorted(link["status"] for link in links) == ["approved", "superseded"]
    assert len(ctx.repo._all("SELECT id FROM deliverables WHERE task_id=?", (task["id"],))) == 1
    ctx.community.submit_deliverable(project["id"], leader["id"], filename="same.md", raw=b"signed appendix")
    other = PlanEditor(ctx.repo).add(project["id"], leader["id"], {"title": "过程", "owner_id": member["id"]})
    upload_artifact(client, other["id"], member["id"], "same.md", b"pending evidence")

    def verify(archive_bytes):
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            files = json.loads(archive.read("文件清单.json"))
            approved = {archive.read(f["path"]) for f in files if f["path"].startswith("已验收成果/")}
            pending = {archive.read(f["path"]) for f in files if f["path"].startswith("过程证据/")}
            assert approved == {b"verified revision", b"signed appendix"}
            assert pending == {b"pending evidence"}
            assert [f["version"] for f in files if archive.read(f["path"]) == b"verified revision"] == [2]

    response = client.get(f"/api/projects/{project['id']}/delivery.zip")
    assert response.status_code == 200, response.text
    verify(response.content)
    moved = tmp_path / "new-location"
    shutil.move(str(ctx.delivery.artifact_dir), moved)
    reconnect(ctx.repo, moved)
    verify(DeliveryService(ctx.repo, moved).build(project["id"])[0])
