def setup_case(client):
    project = client.get("/api/bootstrap").json()["demo_project_id"]
    base = f"/api/projects/{project}"
    board = client.get(base + "/dashboard").json()
    members = {m["name"]: m["id"] for m in board["members"]}
    leader = next(m["id"] for m in board["members"] if m["role"] == "leader")
    tasks = {t["manifest_key"]: t for t in board["tasks"]}
    return base, members, leader, tasks


def test_followup_and_resolution(client):
    base, people, leader, tasks = setup_case(client)
    t = tasks["T2"]
    url = f"/api/tasks/{t['id']}/blockers"
    form = {"member_id": t["owner_id"], "summary": "原始数据缺单位", "needs_help_with": "请给一条带单位的样例"}
    result = client.post(url, json=form)
    assert result.is_success
    update_url = url + "/" + result.json()["event"]["id"]
    assert client.post(url, json=form).status_code == 400
    note = {"member_id": leader, "action": "progress", "note": "已联系数据提供者"}
    assert client.post(update_url, json={**note, "member_id": people["陈可"]}).status_code == 403
    assert client.post(update_url, json={**note, "action": "resolve"}).status_code == 403
    assert client.post(update_url, json=note).is_success
    scope = f"{base}/members/{t['owner_id']}"
    case = client.get(scope + "/workspace").json()["tasks"][0]["assistance"][0]
    assert case["status"] == "in_progress" and case["needs_help_with"] == form["needs_help_with"]
    assert note["note"] in client.post(scope + "/copilot", json={"message": "请告诉我协助进展"}).json()["reply"]
    other = client.get(f"{base}/members/{people['陈可']}/workspace").json()
    assert all(c["id"] != case["id"] for task in other["tasks"] for c in task["assistance"])
    assert client.post(update_url, json={"member_id": t["owner_id"], "action": "resolve", "note": "单位已确认"}).is_success
    task = client.get(scope + "/workspace").json()["tasks"][0]
    assert task["assistance"][0]["status"] == "resolved" and task["status"] == "evidence_received"
    assert [u["note"] for u in task["assistance"][0]["updates"]] == [note["note"], "单位已确认"]
    assert client.post(url, json=form).is_success
    assert client.post(update_url, json=note).status_code == 400


def test_handoff_closes_only_confirmed_current_case(client):
    base, people, leader, tasks = setup_case(client)
    source, target = tasks["T2"], tasks["T3"]
    owner = target["owner_id"]
    url = "/api/tasks/" + target["id"]
    shared = client.post("/api/tasks/" + source["id"] + "/artifacts", json={
        "member_id": source["owner_id"], "filename": "test.json", "kind": "data",
        "content": '{"distance_km":3.2}', "metadata": {"share_sample": True}}).json()["artifact"]
    check_url = url + "/handoffs/" + shared["id"] + "/check"
    old = target["assistance"][0]
    check = {"member_id": owner, "outcome": "passed", "note": "成功读取距离", "request_id": old["id"]}
    assert client.post(check_url, json=check).is_success
    resolve = {"member_id": owner, "action": "resolve", "note": "字段已确认"}
    assert client.post(url + "/blockers/" + old["id"], json=resolve).is_success
    new = client.post(url + "/blockers", json={"member_id": owner, "summary": "需要确认距离单位"}).json()["event"]
    assert client.post(check_url, json={**check, "unblock": True}).status_code == 400
    assert client.get(url).json()["task"]["status"] == "blocked"
    assert client.post(check_url, json={**check, "unblock": True, "request_id": new["id"]}).is_success
    data = client.get(f"{base}/members/{owner}/workspace").json()["tasks"][0]
    assert all(c["status"] == "resolved" for c in data["assistance"])
    assert "test.json" in data["assistance"][0]["updates"][-1]["note"]
