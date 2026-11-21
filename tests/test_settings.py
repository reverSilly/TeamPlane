from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def make_client(tmp_path, *, api_key="sk-test-abcd1234"):
    settings = Settings(
        db_path=tmp_path / "settings.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=False,
        llm_api_key=api_key,
        llm_base_url="https://models.sjtu.edu.cn/api/v1",
        llm_model="deepseek-chat",
    )
    app = create_app(settings)
    client = TestClient(app)
    client.app_context = app.state.ctx
    return client


def test_read_settings_never_returns_the_full_key(tmp_path):
    client = make_client(tmp_path)
    data = client.get("/api/settings").json()
    assert data["model"]["model"] == "deepseek-chat"
    assert data["model"]["key_set"] is True
    assert data["model"]["key_hint"] == "…1234"
    assert "sk-test-abcd1234" not in str(data)
    assert data["general"]["display_timezone"] == "Asia/Shanghai"


def test_general_settings_survive_a_restart(tmp_path):
    client = make_client(tmp_path)
    saved = client.patch(
        "/api/settings/general",
        json={"display_timezone": "Asia/Tokyo", "llm_show_reasoning": False},
    ).json()["general"]
    assert saved["display_timezone"] == "Asia/Tokyo"
    assert saved["show_reasoning"] is False
    assert "display_timezone" in saved["overridden"]

    # 换一个全新的 Settings 实例（相当于重启进程）再建 app，覆盖值仍然生效。
    again = make_client(tmp_path)
    data = again.get("/api/settings").json()["general"]
    assert data["display_timezone"] == "Asia/Tokyo"
    assert data["show_reasoning"] is False


def test_model_settings_are_written_masked_and_can_be_cleared(tmp_path):
    client = make_client(tmp_path)
    saved = client.patch(
        "/api/settings/model",
        json={"llm_model": "deepseek-reasoner", "llm_api_key": "sk-new-9876"},
    ).json()["model"]
    assert saved["model"] == "deepseek-reasoner"
    assert saved["key_hint"] == "…9876"
    assert "sk-new-9876" not in str(saved)

    cleared = client.patch("/api/settings/model", json={"llm_api_key": None}).json()["model"]
    assert cleared["key_set"] is False
    assert cleared["enabled"] is False
    # 清空 Key 之后模型运行时必须真的关掉，而不是继续用旧 Key 发请求。
    assert client.app_context.llm.enabled is False


def test_empty_key_field_keeps_the_saved_key(tmp_path):
    client = make_client(tmp_path)
    client.patch("/api/settings/model", json={"llm_model": "deepseek-chat"})
    # 只改模型、不带 key 字段时不能把 Key 弄丢。
    assert client.get("/api/settings").json()["model"]["key_set"] is True


def test_bad_gateway_url_is_rejected(tmp_path):
    client = make_client(tmp_path)
    response = client.patch("/api/settings/model", json={"llm_base_url": "ftp://wrong"})
    assert response.status_code == 400
    assert "http" in response.json()["detail"]


def test_model_test_reports_missing_key_instead_of_raising(tmp_path):
    client = make_client(tmp_path, api_key=None)
    data = client.post("/api/settings/model/test").json()
    assert data["ok"] is False
    assert "Key" in data["error"]
