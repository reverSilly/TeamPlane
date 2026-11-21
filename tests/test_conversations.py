import json

from app.main import create_app
from fastapi.testclient import TestClient


def people(client):
    boot = client.get("/api/bootstrap").json()
    return "/api/projects/" + boot["demo_project_id"], {m["name"]: m["id"] for m in boot["members"]}


def test_shared_excerpt_reaches_only_intended_threads_and_model(client):
    base, ids = people(client)
    def member(name):
        return f"{base}/members/{ids[name]}"
    text = "先做距离图。私人草稿暗号123。"
    ask = client.post(member("王博") + "/copilot", json={"message": text}).json()
    retry = {"message": "另一个私有想法", "request_id": "test-request"}
    first = client.post(member("王博") + "/copilot", json=retry).json()
    assert first == client.post(member("王博") + "/copilot", json=retry).json()
    assert len(client.get(member("王博") + "/conversation").json()["turns"]) == 2
    own = member("王博") + "/conversation/" + ask["turn_id"]
    excerpt = "建议先做距离图。"
    share = {"body": excerpt, "audience": "selected", "recipients": [ids["陈可"]]}
    assert client.post(own + "/share", json=share).is_success
    assert client.post(own + "/share", json=share).is_success
    assert client.post(member("陈可") + "/conversation/" + ask["turn_id"] + "/share", json=share).status_code == 403
    assert client.post(own + "/share", json={**share, "recipients": []}).status_code == 400
    class Capture:
        enabled = True
        def json(self, *, user, **kwargs):
            self.context = json.loads(user)
            refs = self.context["当前身份可见的共享意见"]
            return {"reply": "王博建议先做距离图。" if refs else "收到。",
                    "sources": ["S1"] if refs else []}
    model = Capture()
    client.app.state.ctx.copilot.llm = model
    for name in ("陈可", "张三", "李思"):
        data = client.get(member(name) + "/conversation").json()
        assert data["turns"] == []
        assert len(data["notes"]) == (1 if name == "陈可" else 0)
        path = base + "/copilot/leader" if name == "张三" else member(name) + "/copilot"
        reply = client.post(path, json={"message": "下一步先做什么？"}).json()
        assert "私人草稿暗号" not in json.dumps(model.context, ensure_ascii=False)
        assert reply["mode"] == "llm"
        assert len(reply["sources"]) == (1 if name == "陈可" else 0)
        if reply["sources"]:
            assert reply["sources"][0]["body"] == excerpt
            assert reply["sources"][0]["author"] == "王博"
    client.post(member("王博") + "/copilot", json={"message":"接着说"})
    assert model.context["本人的近期对话"][0]["问"] == text
    assert client.post(own + "/share", json={**share, "body": "全组讨论", "audience":"project", "recipients":[]}).is_success
    assert client.get(member("张三") + "/conversation").json()["notes"][0]["body"] == "全组讨论"
    settings = client.app.state.ctx.dashboard.settings
    with TestClient(create_app(settings)) as reopened:
        assert reopened.get(member("王博") + "/conversation").json()["turns"][0]["question"] == text
        assert len(reopened.get(member("陈可") + "/conversation").json()["notes"]) == 2


def test_cross_project_recipients_rejected(client):
    from app.models import ProjectStatus
    repo = client.app.state.ctx.repo
    base, ids = people(client)
    project = repo.create_project(title="其他项目", brief="", course="", deadline="2030-01-01", status=ProjectStatus.ACTIVE)
    outsider = repo.add_member(project_id=project["id"], name="外部成员", role="member")
    path = f"{base}/members/{ids['王博']}"
    turn = client.post(path + "/copilot", json={"message":"测试"}).json()["turn_id"]
    assert client.post(f"{path}/conversation/{turn}/share",json={
        "body":"测试","audience":"selected","recipients":[ids["陈可"], outsider["id"]]}).status_code == 403
    assert client.get(f"{base}/members/{ids['陈可']}/conversation").json()["notes"] == []
    assert client.get(f"{base}/members/{outsider['id']}/conversation").status_code == 403
