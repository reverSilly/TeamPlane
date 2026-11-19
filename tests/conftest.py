from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        db_path=tmp_path / "test.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=True,
        llm_api_key=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def blank_client(tmp_path):
    settings = Settings(
        db_path=tmp_path / "blank.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=False,
        llm_api_key=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        test_client.app_context = app.state.ctx
        yield test_client


class StubModel:
    """A stand-in for the model so tests can drive the gates deterministically."""

    def __init__(self) -> None:
        self.checker = {
            "report": (
                "### 这份产物现在能支撑什么\n\n"
                "数据字典写了清洗规则和复现命令，这部分可以直接用。\n\n"
                "### 还没看到的部分\n\n"
                "T2 交上来的 JSON 里字段叫 uid / distance，"
                "而契约 C1 要求 user_id / distance_km，下游按契约取值会拿到空。\n"
                "建议在下游动手之前先把字段对齐。"
            ),
            "reviews": [
                {
                    "criterion": "字段符合 C1 契约",
                    "quote": '"uid": "u_001", "distance": 3.2',
                    "comment": "契约要求 user_id 与 distance_km，这里用的是 uid 与 distance。",
                },
                {
                    "criterion": "指标有计算说明",
                    "quote": "距离按单次骑行累计，异常值以三倍标准差剔除。",
                    "comment": "口径写清楚了，可以核对。",
                },
            ],
            "tool_calls": [
                {
                    "tool": "notify_member",
                    "message": "数据字典很清晰，只需把 uid/distance 对齐为 user_id/distance_km 即可。",
                },
                {
                    "tool": "report_to_leader",
                    "message": "T2 字段名与 C1 契约不一致，已提醒成员修订。",
                    "needs_intervention": False,
                },
                {
                    "tool": "update_task_node_state",
                    "new_status": "needs_revision",
                    "progress_summary": "数据字典已就绪，待对齐 C1 字段名。",
                },
            ],
        }
        self.assignments: dict = {"assignments": []}
        self.survey: dict = {
            "risks": [
                {
                    "task_key": "T2",
                    "kind": "contract_mismatch",
                    "level": "high",
                    "summary": "T2 的字段名与契约 C1 不一致，下游按契约取值会拿到空。",
                    "reason": "审读意见指出 uid/distance 与 user_id/distance_km 不符，且 T3 依赖 T2。",
                    "suggested_action": "联系成员对齐字段名",
                }
            ]
        }
        self.escalate = {"escalate": True, "reason": "该任务有下游依赖，再不动会影响集成。"}
        self.replan = {
            "changes": [
                {
                    "action": "add_support",
                    "detail": "先由 Agent 生成一份字段映射表，把 uid/distance 对到 user_id/distance_km。",
                    "target_member_name": "",
                },
                {
                    "action": "do_nothing_yet",
                    "detail": "若成员今晚就能改完，则不改计划，只把检查点提前到明早。",
                    "target_member_name": "",
                },
            ],
            "summary": "先补映射表，暂不动人和范围。",
        }
        self.calls: list[str] = []

    def json(self, *, system: str, user: str, schema_hint=None):
        self.calls.append(system[:20])
        if "CI/CD 审计" in system or "产物审读" in system:
            return self.checker
        if "审核一条即将发给小组成员的私信" in system:
            return {"pass": True, "reason": "语气友善"}
        if "分工 Agent" in system:
            return self.assignments
        if "打扰 Leader" in system:
            return self.escalate
        if "学生小组的当前状态" in system:
            return self.survey
        if "已经出现问题" in system:
            return self.replan
        return None

    def text(self, *, system: str, user: str):
        self.calls.append("text")
        if "沟通 Agent" in system:
            return "这一版里字段名和契约还对不上，我可以先帮你把映射写出来，方便时一起看下。"
        if "Leader 写风险简报" in system:
            return "王博的 T2 字段与 C1 契约不一致，已阻塞陈可的 T3，建议立即拍板先补映射表。"
        return None


@pytest.fixture
def stubbed(tmp_path):
    """A client whose model calls are served by ``StubModel``."""
    settings = Settings(
        db_path=tmp_path / "stub.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=True,
        llm_api_key="test-key",
        llm_model="stub-model",
    )
    app = create_app(settings)
    stub = StubModel()

    llm = app.state.ctx.llm
    llm._client = object()
    llm.json = stub.json
    llm.text = stub.text

    repo = app.state.ctx.repo
    project = repo.list_projects()[0]
    tasks = repo.list_tasks(project["id"])
    members = [item for item in repo.list_members(project["id"]) if item["role"] != "observer"]
    stub.assignments = {
        "assignments": [
            {
                "task_key": task["manifest_key"],
                "member_name": members[index % len(members)]["name"],
                "reason": f"{task['title']} 需要的能力和这位成员的记录对得上。",
                "uncertainty": "没有同类任务的完整记录，需要第一个检查点验证。",
                "alternative": members[(index + 1) % len(members)]["name"],
            }
            for index, task in enumerate(tasks)
        ]
    }

    with TestClient(app) as test_client:
        test_client.app_context = app.state.ctx
        test_client.stub = stub
        yield test_client
