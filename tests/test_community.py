"""公共空间：参考资料库 / 成果仓库 / 草稿库。

锁住的是准入规则：
1. 参考资料任何成员都能传，目录里看得见；
2. 组长提交成果直接入库，成员提交先落到「待组长确认」；
3. 组长点通过才进仓库，非组长不能批；
4. 草稿第二版自动升版本，并留下一句「这一版改了什么」；
5. 成员在仓库里只看得到已入库的，以及自己那份待确认的。
"""
from __future__ import annotations

import io

DEADLINE = "2030-02-01T23:59:00+08:00"


def new_project(client) -> dict:
    response = client.post(
        "/api/projects",
        json={
            "title": "校园二手书交易",
            "brief": "做一个校园二手书交易小程序：需求、原型、核心流程、测试、上线说明。",
            "course": "TEST301",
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


def leader_of(client, project_id: str) -> dict:
    members = client.get(f"/api/projects/{project_id}/members").json()
    items = members["members"] if isinstance(members, dict) else members
    return next(item for item in items if item["role"] == "leader")


def upload(client, url: str, member_id: str, filename: str, text: str, **fields):
    data = {"member_id": member_id, **fields}
    return client.post(
        url,
        data=data,
        files={"file": (filename, io.BytesIO(text.encode("utf-8")), "text/markdown")},
    )


def test_any_member_can_add_reference_material(blank_client):
    project = new_project(blank_client)
    member = add_member(blank_client, project["id"])
    response = upload(
        blank_client,
        f"/api/projects/{project['id']}/community/docs",
        member["id"],
        "评分细则.md",
        "# 评分细则\n\n交付物 60 分，答辩 40 分。",
    )
    assert response.status_code == 200, response.text
    doc = response.json()["doc"]
    assert doc["title"] == "评分细则"
    assert doc["uploaded_by_name"] == "李思"
    assert doc["char_count"] > 0

    overview = blank_client.get(f"/api/projects/{project['id']}/community").json()
    assert [item["filename"] for item in overview["docs"]] == ["评分细则.md"]
    assert overview["stats"]["docs"] == 1

    downloaded = blank_client.get(f"/api/community/docs/{doc['id']}/download")
    assert downloaded.status_code == 200
    assert "交付物 60 分" in downloaded.content.decode("utf-8")


def test_leader_deliverable_is_approved_member_deliverable_waits(blank_client):
    project = new_project(blank_client)
    leader = leader_of(blank_client, project["id"])
    member = add_member(blank_client, project["id"])

    led = upload(
        blank_client,
        f"/api/projects/{project['id']}/community/deliverables",
        leader["id"],
        "课程大纲.md",
        "课程大纲：三周交付一个能跑的小程序。",
    )
    assert led.status_code == 200, led.text
    assert led.json()["deliverable"]["status"] == "approved"

    got = upload(
        blank_client,
        f"/api/projects/{project['id']}/community/deliverables",
        member["id"],
        "需求文档.md",
        "需求文档：买家可以搜索、下单；卖家可以发布、确认订单。",
    )
    assert got.status_code == 200, got.text
    deliverable = got.json()["deliverable"]
    assert deliverable["status"] == "pending"
    assert deliverable["ai_state"] in {"pass", "revise"}
    assert deliverable["ai_summary"]

    # 成员视角：自己 pending 的看得见，别人的 pending 看不见。
    mine = blank_client.get(
        f"/api/projects/{project['id']}/community", params={"member_id": member["id"]}
    ).json()
    statuses = {(item["filename"], item["status"]) for item in mine["deliverables"]}
    assert ("需求文档.md", "pending") in statuses
    assert mine["stats"]["pending"] == 1

    # 组长批了才进仓库。
    decided = blank_client.post(
        f"/api/community/deliverables/{deliverable['id']}/decide",
        json={"member_id": leader["id"], "approved": True, "note": "内容够用，入库。"},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["deliverable"]["status"] == "approved"
    assert decided.json()["deliverable"]["review_note"] == "内容够用，入库。"

    after = blank_client.get(
        f"/api/projects/{project['id']}/community", params={"member_id": member["id"]}
    ).json()
    assert after["stats"]["approved"] == 2
    assert after["stats"]["pending"] == 0


def test_only_leader_can_confirm_a_deliverable(blank_client):
    project = new_project(blank_client)
    member = add_member(blank_client, project["id"])
    created = upload(
        blank_client,
        f"/api/projects/{project['id']}/community/deliverables",
        member["id"],
        "原型说明.md",
        "原型：首页、搜索、详情、订单四个页面。",
    ).json()["deliverable"]
    response = blank_client.post(
        f"/api/community/deliverables/{created['id']}/decide",
        json={"member_id": member["id"], "approved": True},
    )
    assert response.status_code == 403, response.text


def test_draft_second_version_bumps_and_gets_a_change_note(blank_client):
    project = new_project(blank_client)
    member = add_member(blank_client, project["id"])
    first = upload(
        blank_client,
        f"/api/projects/{project['id']}/community/drafts",
        member["id"],
        "需求文档.md",
        "一、目标\n写一份需求文档。\n\n二、范围\n只做校内交易。",
    )
    assert first.status_code == 200, first.text
    draft = first.json()["draft"]
    assert draft["current_version"] == 1
    assert "初版" in draft["latest"]["note"]

    second = upload(
        blank_client,
        f"/api/projects/{project['id']}/community/drafts",
        member["id"],
        "需求文档.md",
        "一、目标\n写一份需求文档，覆盖买卖双方。\n\n二、范围\n只做校内交易。\n\n三、验收\n买家能下单，卖家能确认。",
        draft_id=draft["id"],
    )
    assert second.status_code == 200, second.text
    updated = second.json()["draft"]
    assert updated["current_version"] == 2
    assert [item["version"] for item in updated["versions"]] == [2, 1]
    note = updated["latest"]["note"]
    assert note and ("新增" in note or "改动" in note or "版本" in note)

    listed = blank_client.get(f"/api/projects/{project['id']}/community/drafts").json()["drafts"]
    assert len(listed) == 1
    assert listed[0]["current_version"] == 2

    download = blank_client.get(
        f"/api/community/drafts/{draft['id']}/versions/1/download"
    )
    assert download.status_code == 200
    assert "只做校内交易" in download.content.decode("utf-8")


def test_sample_content_fills_an_empty_project_only_once(blank_client):
    project = new_project(blank_client)
    leader = leader_of(blank_client, project["id"])
    url = f"/api/projects/{project['id']}/community/sample"

    first = blank_client.post(url, json={"member_id": leader["id"]})
    assert first.status_code == 200, first.text
    stats = first.json()["community"]["stats"]
    assert stats == {"docs": 1, "approved": 1, "pending": 0, "drafts": 1, "versions": 2}
    drafts = first.json()["community"]["drafts"]
    assert [item["version"] for item in drafts[0]["versions"]] == [2, 1]
    assert drafts[0]["latest"]["note"]

    # 已经有内容就不重复灌。
    again = blank_client.post(url, json={"member_id": leader["id"]})
    assert again.status_code == 200, again.text
    assert again.json()["community"]["stats"] == stats


def test_sample_content_does_not_touch_a_project_that_already_has_files(blank_client):
    project = new_project(blank_client)
    leader = leader_of(blank_client, project["id"])
    upload(
        blank_client,
        f"/api/projects/{project['id']}/community/docs",
        leader["id"],
        "课程大纲.md",
        "# 课程大纲\n\n第 5 周讲需求。",
    )
    response = blank_client.post(
        f"/api/projects/{project['id']}/community/sample", json={"member_id": leader["id"]}
    )
    assert response.status_code == 200, response.text
    stats = response.json()["community"]["stats"]
    assert stats == {"docs": 1, "approved": 0, "pending": 0, "drafts": 0, "versions": 0}


def test_community_rejects_a_member_from_another_project(blank_client):
    first = new_project(blank_client)
    second = new_project(blank_client)
    outsider = add_member(blank_client, second["id"], name="王博")
    response = upload(
        blank_client,
        f"/api/projects/{first['id']}/community/docs",
        outsider["id"],
        "资料.md",
        "这份资料不该进别的项目。",
    )
    assert response.status_code == 403, response.text
