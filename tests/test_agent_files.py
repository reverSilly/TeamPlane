"""Agent 的新工具：读对话附件、读写公共空间、单条增删改计划。

这些测试锁住一个体验：页面上新做的功能，agent 要真的能调用，而不是只会口头建议。
"""
from __future__ import annotations

from app.services.agent_tools import Toolbox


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


def make_toolbox(client, project_id: str, actor: str, role: str = "leader") -> Toolbox:
    ctx = client.app_context
    return Toolbox(
        ctx.repo, project=project_id, actor=actor, role=role, record=False,
        community=ctx.community, uploads=ctx.uploads,
    )


def upload(client, project_id: str, member_id: str, name: str, body: bytes) -> dict:
    response = client.post(
        f"/api/projects/{project_id}/copilot/uploads",
        data={"member_id": member_id},
        files={"file": (name, body, "text/plain")},
    )
    assert response.status_code == 200, response.text
    return response.json()["upload"]


def test_uploaded_file_can_be_read_by_the_agent_and_is_private(blank_client):
    project = new_project(blank_client)
    repo = blank_client.app_context.repo
    leader = project["leader"]
    other = repo.add_member(project_id=project["id"], name="李思")
    item = upload(blank_client, project["id"], leader["id"], "需求.txt", "关键约束：字段必须对齐 C1。".encode("utf-8"))

    box = make_toolbox(blank_client, project["id"], leader["id"])
    text = box.read_upload(item["id"])
    assert "关键约束" in text
    assert "需求.txt" in text

    intruder = make_toolbox(blank_client, project["id"], other["id"], "member")
    denied = intruder.read_upload(item["id"])
    assert "不是这个身份" in denied


def test_prompt_carries_the_attachment_list(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]
    item = upload(blank_client, project["id"], leader["id"], "brief.txt", "把结论写成两页。".encode("utf-8"))
    copilot = blank_client.app_context.copilot
    prepared = copilot.prepare_answer(
        project["id"], leader["id"], "看一下附件再改", {}, "fallback",
        uploads=[item["id"]],
    )
    body, _report = copilot.build_prompt(prepared)
    assert "我这次附带的文件" in body
    assert "brief.txt" in body
    assert "read_upload" in body


def test_agent_can_copy_an_uploaded_file_into_the_reference_library(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]
    item = upload(blank_client, project["id"], leader["id"], "课程要求.md", "评分细则：证据优先。".encode("utf-8"))
    box = make_toolbox(blank_client, project["id"], leader["id"])

    message = box.attach_upload_to_community(item["id"], "docs", title="课程要求")
    assert "已存入项目参考资料" in message
    docs = blank_client.app_context.community.docs(project["id"])
    assert [doc["title"] for doc in docs] == ["课程要求"]
    assert "证据优先" in box.read_community_file("docs", docs[0]["id"])


def test_agent_can_save_text_and_open_a_new_draft_version(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]
    box = make_toolbox(blank_client, project["id"], leader["id"])

    first = box.save_text_to_community("drafts", "方案草稿", "第一版：先清洗。")
    assert "已存入草稿库" in first
    draft = blank_client.app_context.community.drafts(project["id"])[0]
    second = box.save_text_to_community(
        "drafts", "方案草稿", "第二版：先清洗再对齐字段。", draft_id=draft["id"],
    )
    assert "v2" in second
    updated = blank_client.app_context.community.draft(draft["id"])
    assert updated["current_version"] == 2
    latest = updated["versions"][0]
    assert "第二版" in box.read_community_file("drafts", draft["id"])
    assert latest["note"]


def test_agent_can_add_update_and_drop_one_plan_task(blank_client):
    project = new_project(blank_client)
    repo = blank_client.app_context.repo
    leader = project["leader"]
    repo.add_member(project_id=project["id"], name="李思")
    box = make_toolbox(blank_client, project["id"], leader["id"])

    added = box.add_plan_task(
        "补充一场需求复盘会", due="2030-01-20", hours=3, owner="李思",
        checks="有会议纪要；有下一版需求清单",
    )
    assert "已加进任务板" in added
    tasks = repo.list_tasks(project["id"])
    assert len(tasks) == 1
    task = tasks[0]
    assert task["manifest_key"] == "T1"
    assert task["title"] == "补充一场需求复盘会"

    changed = box.update_plan_task("T1", hours=5, checks="有会议纪要；有负责人")
    assert "已更新任务 T1" in changed
    task = repo.require_task(task["id"])
    assert task["estimated_hours"] == 5

    dropped = box.drop_plan_task("T1")
    assert "已从计划里删除 T1" in dropped
    assert repo.list_tasks(project["id"]) == []


def test_members_cannot_use_the_plan_edit_tools(blank_client):
    project = new_project(blank_client)
    member = blank_client.app_context.repo.add_member(project_id=project["id"], name="李思")
    box = make_toolbox(blank_client, project["id"], member["id"], "member")
    assert "只有组长" in box.add_plan_task("不该成功")
    assert "只有组长" in box.update_plan_task("T1", hours=2)
    assert "只有组长" in box.drop_plan_task("T1")


def test_community_listing_shows_titles_and_ids(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]
    ctx = blank_client.app_context
    doc = ctx.community.add_doc(
        project["id"], leader["id"], filename="大纲.md", raw="# 大纲\n先做清洗".encode("utf-8"), title="课程大纲",
    )
    box = make_toolbox(blank_client, project["id"], leader["id"])
    listing = box.list_community_files("docs")
    assert "课程大纲" in listing
    assert doc["id"] in listing
    body = box.read_community_file("docs", doc["id"])
    assert "先做清洗" in body