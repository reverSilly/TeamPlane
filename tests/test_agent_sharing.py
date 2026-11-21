"""文件转发、公共空间改写、流水识别的工具与接口。

这些测试锁住一个体验：Agent 不只是「建议一下」，而是真的能把文件送到人手里、
能改公共空间里的资料、能把一份流水文件读成可确认的条目。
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
        community=ctx.community, uploads=ctx.uploads, ledger=ctx.ledger,
        transfers=ctx.transfers,
    )


def upload(client, project_id: str, member_id: str, name: str, body: bytes) -> dict:
    response = client.post(
        f"/api/projects/{project_id}/copilot/uploads",
        data={"member_id": member_id},
        files={"file": (name, body, "text/plain")},
    )
    assert response.status_code == 200, response.text
    return response.json()["upload"]


def test_agent_can_send_an_uploaded_file_to_a_teammate(blank_client):
    project = new_project(blank_client)
    repo = blank_client.app_context.repo
    leader = project["leader"]
    mate = repo.add_member(project_id=project["id"], name="李思")
    item = upload(blank_client, project["id"], leader["id"], "字段说明.txt", "字段必须对齐 C1。".encode("utf-8"))
    box = make_toolbox(blank_client, project["id"], leader["id"])

    message = box.send_file_to_members("李思", source="upload", item_id=item["id"], note="按这个改")
    assert "转发给" in message and "李思" in message

    rows = blank_client.app_context.transfers.list(project["id"], mate["id"], box="inbox")
    assert len(rows) == 1
    assert rows[0]["filename"] == "字段说明.txt"
    inbox = blank_client.get(f"/api/projects/{project['id']}/members/{mate['id']}/messages").json()
    files = [f for row in inbox["messages"] for f in row["files"]]
    assert files and files[0]["filename"] == "字段说明.txt"
    assert files[0]["download_url"].startswith("/api/transfers/")


def test_agent_can_forward_an_older_draft_version(blank_client):
    project = new_project(blank_client)
    repo = blank_client.app_context.repo
    leader = project["leader"]
    mate = repo.add_member(project_id=project["id"], name="王博")
    ctx = blank_client.app_context
    first = ctx.community.submit_draft(
        project["id"], leader["id"], filename="方案.md", raw=b"v1", title="方案",
    )
    ctx.community.submit_draft(
        project["id"], leader["id"], filename="方案.md", raw=b"v2", title="方案", draft_id=first["id"],
    )
    box = make_toolbox(blank_client, project["id"], leader["id"])
    box.send_file_to_members("王博", source="draft", item_id=first["id"], version=1)
    rows = blank_client.app_context.transfers.list(project["id"], mate["id"], box="inbox")
    assert rows[0]["filename"] == "方案.md"
    assert rows[0]["source"] == "draft"
    assert rows[0]["source_id"] == first["id"]


def test_agent_can_rewrite_a_reference_document(blank_client):
    project = new_project(blank_client)
    repo = blank_client.app_context.repo
    leader = project["leader"]
    mate = repo.add_member(project_id=project["id"], name="李思")
    ctx = blank_client.app_context
    doc = ctx.community.add_doc(
        project["id"], leader["id"], filename="大纲.md", raw="# 旧大纲".encode("utf-8"), title="课程大纲",
    )
    box = make_toolbox(blank_client, project["id"], leader["id"])
    message = box.update_community_doc(doc["id"], "# 新大纲\n先对齐字段。", title="课程大纲 v2")
    assert "已改写参考资料" in message
    docs = ctx.community.docs(project["id"])
    assert docs[0]["title"] == "课程大纲 v2"
    assert "先对齐字段" in box.read_community_file("docs", doc["id"])

    intruder = make_toolbox(blank_client, project["id"], mate["id"], "member")
    denied = intruder.update_community_doc(doc["id"], "不该成功")
    assert "组长" in denied or "上传者" in denied


def test_ledger_import_preview_reads_a_csv_and_does_not_write(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]
    csv_text = (
        "日期,收支,分类,明细,金额,负责人\n"
        "2026/11/18,支出,差旅交通,去市区打车,46.00,张三\n"
        "2026/11/19,支出,打印材料,打印答辩材料,128.50,李思\n"
    ).encode("utf-8")
    response = blank_client.post(
        f"/api/projects/{project['id']}/ledger/import/preview",
        data={"member_id": leader["id"]},
        files={"file": ("流水.csv", csv_text, "text/csv")},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["filename"] == "流水.csv"
    assert len(payload["rows"]) == 2
    assert payload["rows"][0]["amount"] == "46.00"
    assert payload["rows"][1]["category"] == "打印材料"
    assert blank_client.app_context.ledger.entries(project["id"]) == []


def test_ledger_parser_understands_a_markdown_table(blank_client):
    project = new_project(blank_client)
    ctx = blank_client.app_context
    rows, note = ctx.ledger.parse_import(
        "流水.md",
        "| 日期 | 收支 | 分类 | 明细 | 金额 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| 2026-11-15 | 收入 | 项目经费 | 课程经费到账 | 300 |\n",
        project_id=project["id"],
    )
    assert len(rows) == 1
    assert rows[0]["kind"] == "income"
    assert rows[0]["amount"] == "300"
    assert rows[0]["title"].strip()
    assert "识别" in note


def test_toolbox_now_exposes_the_new_file_and_ledger_tools(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]
    box = make_toolbox(blank_client, project["id"], leader["id"])
    names = {getattr(tool, "__name__", "") for tool in box.tools()}
    for name in (
        "update_community_doc", "list_skill_outputs", "attach_skill_output_to_community",
        "list_received_files", "send_file_to_members", "list_ledger", "add_ledger_entry",
        "update_ledger_entry", "delete_ledger_entry", "attach_upload_receipt", "parse_ledger_upload",
    ):
        assert name in names
    assert len(names) >= 35


def test_a_member_can_add_a_ledger_entry_through_the_agent(blank_client):
    project = new_project(blank_client)
    repo = blank_client.app_context.repo
    mate = repo.add_member(project_id=project["id"], name="李思")
    box = make_toolbox(blank_client, project["id"], mate["id"], "member")
    message = box.add_ledger_entry("expense", "买打印纸", "25.5", category="打印材料", occurred_on="2026-11-20")
    assert "已记一笔支出" in message
    entries = blank_client.app_context.ledger.entries(project["id"])
    assert entries[0]["amount_cents"] == 2550
    assert entries[0]["owner_name"] == "李思"
