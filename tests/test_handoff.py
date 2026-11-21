from datetime import datetime
from zoneinfo import ZoneInfo


def test_versioned_member_handoff(client):
    boot = client.get("/api/bootstrap").json()
    base = "/api/projects/" + boot["demo_project_id"]
    def board():
        return client.get(base + "/dashboard").json()
    tasks = {t["manifest_key"]: t for t in board()["tasks"]}
    producer, receiver = tasks["T2"], tasks["T3"]
    target_url = "/api/tasks/" + receiver["id"]
    member = receiver["owner_id"]
    def submit(shared, content):
        response = client.post("/api/tasks/" + producer["id"] + "/artifacts", json={
            "member_id": producer["owner_id"], "filename": "revised.json", "kind": "data",
            "content": content, "metadata": {"share_sample": shared}})
        assert response.status_code == 200
        return response.json()["artifact"]
    def check(artifact, who, passed, unblock=False):
        return client.post(target_url + "/handoffs/" + artifact["id"] + "/check", json={
            "member_id": who, "outcome": "passed" if passed else "failed",
            "note": "验证记录", "unblock": unblock})
    def workspace(who):
        return client.get(base + "/members/" + who + "/workspace").json()
    initial = submit(False, '{"message":"private draft"}')
    assert not board()["handoffs"] and not workspace(member)["handoffs"]
    assert check(initial, member, True).status_code == 400
    wrong = submit(True, '{"uid":"101"}')
    handoff = workspace(member)["handoffs"][0]
    assert "user_id" in handoff["fields"] and handoff["sample"] == '{"uid":"101"}'
    assert not workspace(tasks["T1"]["owner_id"])["handoffs"]
    assert check(wrong, producer["owner_id"], False).status_code == 403
    assert check(wrong, member, False).status_code == 200
    assert board()["handoffs"][0]["check"]["outcome"] == "failed"
    correct = submit(True, '{"user_id":"101","started_at":"08:00","distance_km":3.2}')
    assert check(wrong, member, True, True).status_code == 400
    assert "全部约定字段" in board()["handoffs"][0]["fields"]
    assert board()["handoffs"][0]["check"] is None
    assert check(correct, member, True).status_code == 200
    assert client.get(target_url).json()["task"]["status"] == "blocked"
    assert check(correct, member, True, True).status_code == 200
    assert check(correct, member, True, True).status_code == 200
    assert client.get(target_url).json()["task"]["status"] == "assigned"
    assert board()["handoffs"][0]["check"]["outcome"] == "passed"
    due = datetime.fromisoformat(board()["project"]["deadline"]).astimezone(ZoneInfo("Asia/Shanghai"))
    assert board()["phase"]["milestone"] == due.strftime("%Y-%m-%d %H:%M")
