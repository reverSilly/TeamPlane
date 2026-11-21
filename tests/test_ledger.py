"""项目流水清单：记账、汇总、票据与权限。

锁住四件事：
1. 金额按分存整数：界面写 128.50，库里是 12850，汇总不出现浮点尾巴；
2. 汇总口径清楚：收入、支出、结余、分类合计都对得上；
3. 权限：记账人本人与组长能改/删，别人只能看；跨项目一律 403；
4. 票据落盘可下载，正文不在登记目录下就拒绝发送。
"""
from __future__ import annotations

import io

DEADLINE = "2030-02-01T23:59:00+08:00"


def new_project(client, title: str = "流水测试项目") -> dict:
    response = client.post(
        "/api/projects",
        json={
            "title": title,
            "brief": "记录项目花销与经费，票据要能对上。",
            "course": "TEST601",
            "deadline": DEADLINE,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def add_member(client, project_id: str, name: str = "李思") -> dict:
    response = client.post(
        f"/api/projects/{project_id}/members",
        json={"name": name, "role": "member", "skills": ["python"], "available_hours": 10},
    )
    assert response.status_code == 200, response.text
    return response.json()


def add_entry(client, project_id: str, member_id: str, **payload):
    body = {"member_id": member_id, "title": "打印材料", "amount": "128.50"}
    body.update(payload)
    return client.post(f"/api/projects/{project_id}/ledger", json=body)


def test_amount_is_stored_in_cents(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    response = add_entry(blank_client, project["id"], leader)
    assert response.status_code == 200, response.text
    entry = response.json()["entry"]
    assert entry["amount_cents"] == 12850
    assert entry["kind"] == "expense"
    assert entry["owner_id"] == leader
    assert entry["occurred_on"]  # 默认今天


def test_summary_and_categories(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    add_entry(blank_client, project["id"], leader, amount="100", category="打印材料")
    add_entry(blank_client, project["id"], leader, amount="50.25", category="打印材料")
    add_entry(
        blank_client, project["id"], leader,
        kind="income", title="学院报销", amount="200", category="报销",
    )
    data = blank_client.get(f"/api/projects/{project['id']}/ledger").json()
    summary = data["summary"]
    assert summary["expense_cents"] == 15025
    assert summary["income_cents"] == 20000
    assert summary["balance_cents"] == 4975
    assert summary["expense"] == 150.25
    assert summary["by_category"][0]["category"] == "报销"
    categories = {bucket["category"]: bucket["amount_cents"] for bucket in summary["by_category"]}
    assert categories["打印材料"] == 15025


def test_only_the_author_or_leader_can_edit(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    author = add_member(blank_client, project["id"], "李思")
    other = add_member(blank_client, project["id"], "王博")
    entry = add_entry(blank_client, project["id"], author["id"], title="打车去调研").json()["entry"]

    denied = blank_client.patch(
        f"/api/ledger/{entry['id']}",
        json={"member_id": other["id"], "title": "改成别人的" },
    )
    assert denied.status_code == 403

    allowed = blank_client.patch(
        f"/api/ledger/{entry['id']}",
        json={"member_id": leader, "title": "打车去调研（组长代改）"},
    )
    assert allowed.status_code == 200
    assert allowed.json()["entry"]["title"].endswith("（组长代改）")

    own = blank_client.patch(
        f"/api/ledger/{entry['id']}",
        json={"member_id": author["id"], "amount": "9.9"},
    )
    assert own.status_code == 200 and own.json()["entry"]["amount_cents"] == 990


def test_amount_guards(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    assert add_entry(blank_client, project["id"], leader, amount="0").status_code == 400
    assert add_entry(blank_client, project["id"], leader, amount="-1").status_code == 400
    assert add_entry(blank_client, project["id"], leader, amount="abc").status_code == 400
    too_much = add_entry(blank_client, project["id"], leader, amount="2000000")
    assert too_much.status_code == 400
    assert "金额太大" in too_much.json()["detail"]


def test_unknown_entry_and_foreign_member(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    other_project = new_project(blank_client, title="另一个项目")
    outsider = other_project["leader"]["id"]
    assert blank_client.get("/api/projects/prj_missing/ledger").status_code == 404
    denied = add_entry(blank_client, project["id"], outsider)
    assert denied.status_code == 403
    missing = blank_client.patch("/api/ledger/led_missing", json={"member_id": leader})
    assert missing.status_code == 404


def test_receipts_upload_download_and_delete(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    entry = add_entry(blank_client, project["id"], leader).json()["entry"]
    upload = blank_client.post(
        f"/api/ledger/{entry['id']}/receipts",
        data={"member_id": leader},
        files={"file": ("发票.pdf", io.BytesIO(b"%PDF-1.4 test"), "application/pdf")},
    )
    assert upload.status_code == 200, upload.text
    receipt = upload.json()["receipt"]
    assert receipt["filename"] == "发票.pdf"

    listed = blank_client.get(f"/api/projects/{project['id']}/ledger").json()
    assert len(listed["entries"][0]["receipts"]) == 1
    downloaded = blank_client.get(f"/api/ledger/receipts/{receipt['id']}/download")
    assert downloaded.status_code == 200 and downloaded.content.startswith(b"%PDF")

    blank_client.delete(f"/api/ledger/receipts/{receipt['id']}?member_id={leader}")
    assert blank_client.get(f"/api/projects/{project['id']}/ledger").json()["summary"]["receipts"] == 0


def test_deleting_an_entry_removes_its_receipts(blank_client):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    entry = add_entry(blank_client, project["id"], leader).json()["entry"]
    upload = blank_client.post(
        f"/api/ledger/{entry['id']}/receipts",
        data={"member_id": leader},
        files={"file": ("票据.png", io.BytesIO(b"PNG test"), "image/png")},
    )
    receipt = upload.json()["receipt"]
    deleted = blank_client.delete(f"/api/ledger/{entry['id']}?member_id={leader}")
    assert deleted.status_code == 200
    assert blank_client.get(f"/api/ledger/receipts/{receipt['id']}/download").status_code == 404


def test_receipt_outside_the_ledger_directory_is_refused(blank_client, tmp_path):
    project = new_project(blank_client)
    leader = project["leader"]["id"]
    entry = add_entry(blank_client, project["id"], leader).json()["entry"]
    upload = blank_client.post(
        f"/api/ledger/{entry['id']}/receipts",
        data={"member_id": leader},
        files={"file": ("票据.txt", io.BytesIO(b"hello"), "text/plain")},
    )
    receipt = upload.json()["receipt"]
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    repo = blank_client.app_context.repo
    repo._write(
        "UPDATE ledger_receipts SET content_path=? WHERE id=?", (str(outside), receipt["id"])
    )
    assert blank_client.get(f"/api/ledger/receipts/{receipt['id']}/download").status_code == 404
