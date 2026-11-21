from io import BytesIO
from zipfile import ZipFile
import json

import pytest
from docx import Document
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject


def demo(client):
    boot = client.get("/api/bootstrap").json()
    base = "/api/projects/" + boot["demo_project_id"]
    tasks = {t["manifest_key"]: t for t in client.get(base + "/dashboard").json()["tasks"]}
    people = {m["name"]: m["id"] for m in boot["members"]}
    return base, tasks, people


def propose(client, task, **fields):
    return client.post(f"/api/tasks/{task['id']}/dag/preview",
                       json={"action": "update_spec", "reason": "演示改动", **fields})


def decide(client, base, preview, approved=True):
    return client.post(f"{base}/dag/previews/{preview['id']}/decide", json={"approved": approved})


def test_preview_validates_and_applies_manifest_atomically(client):
    base, tasks, _ = demo(client)
    target = tasks["T2"]
    for dep in ["T2", "T4", "missing"]:
        assert propose(client, target, updated_dependencies=[dep]).status_code == 400
    preview = propose(client, target, updated_criteria=["核对总里程"]).json()["preview"]
    assert {n["direction"] for n in preview["preview"]["node_changes"]} == {"self","upstream","downstream"}
    url = "/api/tasks/" + target["id"]
    assert client.get(url).json()["task"]["acceptance_criteria"] == target["acceptance_criteria"]
    assert decide(client,base,preview).status_code == 200
    assert decide(client,base,preview).status_code == 200
    assert client.get(url).json()["task"]["acceptance_criteria"] == ["核对总里程"]
    archive = ZipFile(BytesIO(client.get(base + "/delivery.zip").content))
    spec = next(t for t in json.loads(archive.read("manifest.json"))["tasks"] if t["id"]=="T2")
    assert spec["acceptance_checks"] == ["核对总里程"]
    stale = propose(client,target,updated_description="旧要求").json()["preview"]
    assert client.post(url+"/artifacts",json={"member_id":target["owner_id"],"filename":"new.txt","content":"new"}).is_success
    assert decide(client,base,stale).status_code == 400
    assert client.get(url).json()["task"]["description"] == target["description"]
    assert decide(client,base,stale,False).is_success


def test_feedback_delivery_and_blocker_guard(client):
    base, tasks, people = demo(client)
    t = tasks["T2"]
    response = client.post("/api/tasks/"+t["id"]+"/manual-audit",json={"new_status":"in_progress",
        "notify_member_message":"请核实距离单位","report_to_leader_message":"组长专属备忘"})
    assert response.is_success
    def inbox(name, unread=False):
        return client.get(base+"/members/"+people[name]+"/messages",params={"unread_only":unread}).json()["notices"]
    own = next(n for n in inbox("王博") if "请核实" in n["message"])
    assert any("组长专属备忘" in n["message"] for n in inbox("张三"))
    assert all("组长专属备忘" not in n["message"] for n in inbox("王博")+inbox("陈可"))
    assert any("进行中" in n["message"] for n in inbox("陈可"))
    assert client.post("/api/interventions/"+own["id"]+"/ack",json={"member_id":people["陈可"]}).status_code == 403
    assert client.post("/api/interventions/"+own["id"]+"/ack",json={"member_id":people["王博"]}).is_success
    assert not any(n["id"] == own["id"] for n in inbox("王博",True))
    assert client.post("/api/tasks/"+tasks["T3"]["id"]+"/manual-audit",json={"new_status":"accepted"}).status_code == 400
    assert client.post("/api/tasks/"+t["id"]+"/manual-audit",json={"reviewer_id":people["陈可"],"new_status":"accepted"}).status_code == 403


def test_auto_release_requires_verified_current_criteria(stubbed):
    base,tasks,_ = demo(stubbed)
    task = tasks["T2"]
    url = "/api/tasks/"+task["id"]
    preview = propose(stubbed,task,updated_criteria=["文件含距离"],updated_release_policy="auto_pass").json()["preview"]
    assert decide(stubbed,base,preview).is_success
    stubbed.stub.checker = {"report":"找到距离","recommendation":"accept",
        "reviews":[{"criterion":"文件含距离","verdict":"met","quote":"找不到这句","comment":"见文件"}]}
    assert stubbed.post(url+"/audit").json()["task"]["status"] == "evidence_received"
    stubbed.stub.checker["reviews"][0]["quote"] = '"distance": 3.2'
    result = stubbed.post(url+"/audit").json()
    assert result["task"]["status"] == "accepted"
    assert result["audits"][0]["state"] == "accepted"
    assert stubbed.post(url+"/artifacts",json={"member_id":task["owner_id"],"filename":"revision.txt","content":"下一版"}).is_success
    assert stubbed.get(url).json()["latest_evidence"] is None


def test_failed_risk_scan_preserves_open_risks(stubbed):
    base,_,_ = demo(stubbed)
    def scan():
        return {r["kind"] for r in stubbed.post(base+"/agent/run").json()["dashboard"]["risks"]}
    assert "contract_mismatch" in scan()
    for response in [None, {"risks":{}}, {"risks":[None]}]:
        stubbed.stub.survey = response
        assert "contract_mismatch" in scan()
    stubbed.stub.survey = {"risks":[]}
    assert "contract_mismatch" not in scan()


def office_file(extension):
    stream = BytesIO()
    if extension == "docx":
        doc = Document()
        doc.add_paragraph("TeamPlane demo")
        doc.add_table(rows=1,cols=1).cell(0,0).text = "distance 3.2"
        doc.save(stream)
    elif extension == "xlsx":
        book = Workbook()
        book.active.append(["distance",3.2])
        book.save(stream)
    else:
        writer = PdfWriter()
        page = writer.add_blank_page(300,300)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"):NameObject("/Type1"), NameObject("/BaseFont"):NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"):DictionaryObject({NameObject("/F1"):font})})
        contents = DecodedStreamObject()
        contents.set_data(b"BT /F1 12 Tf 10 100 Td (distance 3.2) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(contents)
        writer.write(stream)
    return stream.getvalue()


@pytest.mark.parametrize("suffix",["docx","xlsx","pdf"])
def test_review_documents_with_original_intact(client,suffix):
    _,tasks,people = demo(client)
    task = tasks["T2"]
    raw = office_file(suffix)
    response = client.post(f"/api/tasks/{task['id']}/artifacts/upload",data={"member_id":people["王博"]},
                           files={"file":("report."+suffix,raw)})
    assert response.is_success, response.text
    file = response.json()["artifact"]["id"]
    route = "/api/files/"+file+"/review"
    assert client.get(route,params={"reviewer_id":people["陈可"]}).status_code == 403
    params = {"reviewer_id":people["张三"]}
    assert client.get(route,params=params).content == raw
    excerpt = client.get(route,params={**params,"preview":True}).json()
    assert "distance" in excerpt["text"] and "3.2" in excerpt["text"]
    assert client.get("/api/files/"+file+"/download",params={"member_id":people["陈可"]}).status_code == 403


def test_cross_role_handoff_with_review(client):
    base,tasks,people = demo(client)
    data = b'{"user_id":"1","started_at":"08:00","distance_km":3.2}'
    t2,t3 = tasks["T2"],tasks["T3"]
    artifact = client.post(f"/api/tasks/{t2['id']}/upload",
        data={"member_id":people["王博"],"share_sample":"true","recipients":people["陈可"]},
        files={"file":("revised.json",data)}).json()["artifact"]
    assert client.get(f"/api/files/{artifact['id']}/download",params={"member_id":people["陈可"]}).content == data
    check = client.post(f"/api/tasks/{t3['id']}/handoffs/{artifact['id']}/check",
        json={"member_id":people["陈可"],"outcome":"passed","unblock":True,"note":"读取到 3.2 公里"})
    assert check.is_success,check.text
    assert client.get(f"/api/tasks/{t2['id']}").json()["task"]["status"] == "evidence_received"
    assert client.post(f"/api/tasks/{t2['id']}/manual-audit",json={"reviewer_id":people["张三"],
        "new_status":"accepted","progress_summary":"已核对单位与脚本"}).is_success
    result = client.get(base+"/dashboard").json()
    assert result["handoffs"][0]["check"]["outcome"] == "passed"
    assert next(t for t in result["tasks"] if t["id"] == t2["id"])["latest_evidence"]["state"] == "accepted"


def test_agent_review_routes_feedback_to_correct_recipients(stubbed):
    base, tasks, people = demo(stubbed)
    t = tasks["T2"]
    stubbed.stub.checker["tool_calls"] = [
        {"tool":"notify_member","message":"请核对距离字段的单位"},
        {"tool":"report_to_leader","message":"单位约定影响下游绘图","needs_intervention":True},
        {"tool":"update_task_node_state","new_status":"needs_revision"}]
    result = stubbed.post("/api/tasks/"+t["id"]+"/audit").json()
    # The agent's node-state call is dispatched for real, not just suggested.
    assert result["task"]["status"] == "needs_revision"
    def messages(name):
        return [i["message"] for i in stubbed.get(base+"/members/"+people[name]+"/messages").json()["notices"]]
    assert any("请核对距离字段的单位" in m for m in messages("王博"))
    assert any("已同步给组长" in m for m in messages("王博"))
    assert any("单位约定影响下游绘图" in m for m in messages("张三"))
    assert not messages("李思")


def test_approved_ai_impacts_only_apply_to_previewed_neighbours(stubbed):
    base, tasks, _ = demo(stubbed)
    llm = stubbed.app_context.llm
    llm.json = lambda **kwargs: {"impacts":[
        {"task_key":"T4","new_status":"in_progress","reason":"重新核对报告提纲"},
        {"task_key":"T3","new_status":"in_progress","reason":"尝试解除已有卡点"},
        {"task_key":"unknown","new_status":"accepted","reason":"非项目任务"}]}
    preview = propose(stubbed,tasks["T2"],updated_description="重新核对距离单位").json()["preview"]
    changes = [(n["task_key"],n["new_status"]) for n in preview["preview"]["node_changes"] if n.get("new_status")]
    assert changes == [("T4","in_progress")]
    assert decide(stubbed,base,preview).is_success
    assert stubbed.get("/api/tasks/"+tasks["T4"]["id"]).json()["task"]["status"] == "in_progress"
    assert stubbed.get("/api/tasks/"+tasks["T3"]["id"]).json()["task"]["status"] == "blocked"


@pytest.mark.parametrize("broken", [b"%PDF-1.4 broken", b""])
def test_unreadable_pdf_stays_available_for_manual_review(client, broken):
    _,tasks,people = demo(client)
    url = "/api/tasks/"+tasks["T2"]["id"]
    result = client.post(url+"/upload",data={"member_id":people["王博"]},files={"file":("broken.pdf",broken)})
    file = result.json()["artifact"]["id"]
    reviewed = client.post(url+"/audit").json()
    assert reviewed["audits"][0]["recommendation"] == "need_more_info"
    assert reviewed["task"]["status"] == "evidence_received"
    assert client.get("/api/files/"+file+"/review",params={"reviewer_id":people["张三"]}).content == broken
