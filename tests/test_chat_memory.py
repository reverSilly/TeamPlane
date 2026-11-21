"""对话记忆：窗口内保留原文、窗口外压成摘要，并如实告诉界面记住了多少。"""

from app.services.copilot import CopilotService


def people(client):
    boot = client.get("/api/bootstrap").json()
    return "/api/projects/" + boot["demo_project_id"], {m["name"]: m["id"] for m in boot["members"]}


class StubModel:
    """Stands in for the model so the test never depends on a live provider."""

    enabled = True

    def __init__(self):
        self.calls = 0
        self.transcript = ""

    def text(self, *, system: str, user: str):
        self.calls += 1
        self.system = system
        self.transcript = user
        return "摘要：T2 字段待对齐；截止 11-23。"


def seed(ctx, project, owner, count):
    """直接写历史轮次：这里要验证的是记忆窗口，不是提问循环。"""
    memory = ctx.copilot.memory
    for index in range(count):
        memory.save(
            memory.turn_key(project, owner, f"seed-{index}"),
            project, owner, f"第 {index} 问：下一步做什么？", f"第 {index} 答：先对齐字段。",
            "llm", [],
        )


def test_memory_window_keeps_recent_turns_and_summarises_the_rest(client):
    base, ids = people(client)
    ctx = client.app.state.ctx
    project = base.rsplit("/", 1)[-1]
    owner = ids["李思"]
    member = f"{base}/members/{owner}"

    empty = client.get(member + "/conversation").json()["memory"]
    assert empty["turns"] == 0 and empty["covered"] == 0 and empty["summarised"] is False

    window = CopilotService.MEMORY_WINDOW
    seed(ctx, project, owner, window + 3)
    model = StubModel()
    ctx.copilot.llm = model

    memory = client.get(member + "/conversation").json()["memory"]
    assert memory["turns"] == window + 3
    assert memory["covered"] == 0, "没有问答之前不该凭空生成摘要"

    recalled = ctx.copilot.recall(project, owner)
    assert recalled["covered"] == 3
    assert recalled["summary"].startswith("摘要")
    assert model.calls == 1
    assert "第 0 问" in model.transcript and "第 2 答" in model.transcript
    assert "第 5 问" not in model.transcript, "窗口内的轮次保持原文，不进摘要"

    # 窗口没推进时复用摘要：一问一答不应该每次多打一次模型。
    again = ctx.copilot.recall(project, owner)
    assert again == recalled and model.calls == 1
    assert client.get(member + "/conversation").json()["memory"]["summarised"] is True


def test_summary_rides_along_in_the_prompt_and_skills_are_reachable(client):
    base, ids = people(client)
    ctx = client.app.state.ctx
    project = base.rsplit("/", 1)[-1]
    owner = ids["王博"]
    member = f"{base}/members/{owner}"
    seed(ctx, project, owner, CopilotService.MEMORY_WINDOW + 1)
    model = StubModel()
    ctx.copilot.llm = model

    class Capture(StubModel):
        def json(self, *, user, **kwargs):
            self.prompt = user
            return {"reply": "先对齐字段。", "sources": []}

    capture = Capture()
    ctx.copilot.llm = capture
    client.post(member + "/copilot", json={"message": "接着说"})
    assert "更早的对话摘要" in capture.prompt

    names = {name for name in __import__("app.services.agent_tools", fromlist=["x"]).COPILOT_TOOL_NAMES}
    assert {"list_skills", "run_skill"} <= names
