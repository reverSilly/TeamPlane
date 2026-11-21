def participants(client):
    boot = client.get("/api/bootstrap").json()
    return "/api/projects/" + boot["demo_project_id"], {m["name"]:m["id"] for m in boot["members"]}


def test_second_scan_updates_existing_suggestions(stubbed):
    base, _ = participants(stubbed)
    url = base + "/agent/run"
    first = stubbed.post(url).json()["dashboard"]
    risk = next(r for r in first["risks"] if r["kind"] == "contract_mismatch")
    stubbed.stub.survey["risks"][0].update(summary="新版缺少可读取的距离字段。", options=["split_task"])
    result = stubbed.post(url)
    assert result.is_success
    revised = next(r for r in result.json()["dashboard"]["risks"] if r["id"] == risk["id"])
    assert revised["summary"] != risk["summary"] and isinstance(revised["options"], list)


def test_relay_and_project_room(client):
    base, people = participants(client)
    def url(name):
        return f"{base}/members/{people[name]}"
    msg = {"message":"帮我问问王博做完没？","request_id":"repeat-1"}
    for _ in range(2):
        assert "已替你" in client.post(url("陈可")+"/copilot",json=msg).json()["reply"]
    def messages(name):
        return client.get(url(name)+"/messages").json()["messages"]
    assert [m["body"] for m in messages("王博")] == ["做完没？"]
    assert not messages("张三")
    assert client.post(url("王博")+"/messages", json={"recipient":people["陈可"],"body":"样例做好了"}).is_success
    assert messages("陈可")[-1]["body"] == "样例做好了"
    assert client.post(url("王博")+"/messages",json={"body":"全组开会"}).is_success
    assert [m["body"] for m in messages("张三")] == ["全组开会"]
    client.post(base+"/agent/run")
    assert any(client.get(url(n)+"/messages").json()["notices"] for n in people)


def test_upload_share_delete_and_versions(client):
    base, people = participants(client)
    task = next(t for t in client.get(base+"/dashboard").json()["tasks"] if t["owner_id"]==people["王博"])
    url = "/api/tasks/"+task["id"]+"/upload"
    content = b"%PDF-1.4\x00\xff"
    def upload():
        return client.post(url,data={"member_id":people["王博"],"kind":"document"},
                           files={"file":("demo.pdf",content)}).json()["artifact"]
    first = upload()
    route = "/api/files/"+first["id"]
    def download(name):
        return client.get(route+"/download",params={"member_id":people[name]})
    assert download("王博").content == content and download("陈可").status_code == 403
    client.put(route+"/sharing",json={"member_id":people["王博"],"recipients":[people["陈可"]]})
    assert download("陈可").content == content and download("李思").status_code == 403
    assert client.delete(route,params={"member_id":people["陈可"]}).status_code == 403
    assert client.delete(route,params={"member_id":people["王博"]}).is_success
    assert download("陈可").status_code == 404 and upload()["version"] > first["version"]


def test_receipt_can_be_retracted(client):
    base, people = participants(client)
    tasks = {t["manifest_key"]:t["id"] for t in client.get(base+"/dashboard").json()["tasks"]}
    a = client.post("/api/tasks/"+tasks["T2"]+"/artifacts",json={"member_id":people["王博"],"filename":"s.json",
        "kind":"data","content":"{}","metadata":{"share_sample":True}}).json()["artifact"]
    url=f"/api/tasks/{tasks['T3']}/handoffs/{a['id']}/check"
    assert client.post(url,json={"member_id":people["陈可"],"outcome":"passed","note":"读通了"}).is_success
    def receipt():
        return client.get(base+"/dashboard").json()["handoffs"][0]["check"]
    stamp=receipt()["updated_at"]
    assert client.delete(url,params={"member_id":people["陈可"],"updated_at":"old"}).status_code == 400
    assert client.delete(url,params={"member_id":people["陈可"],"updated_at":stamp}).is_success
    assert receipt() is None
