from __future__ import annotations

"""交大专区：目录完整、内置服务幂等、cookie 不回显、未知工具 404。

这里不碰网络：probe 被替换成一个假实现，测的是「接线是否接对」，
真实连通性由 /api/sjtu/probe 在浏览器里点出来。
"""

from app.services.sjtu_apps import SjtuApps, catalogue, tool_lookup

EXPECTED_TOOLS = {
    "personal_course_table",
    "personal_course_score",
    "personal_gpa_and_ranking",
    "personal_exam_info",
    "get_personal_mails",
    "get_mail",
    "mark_mail",
    "send_mail",
    "get_venue_info",
    "get_field_availability_map",
    "book_venue",
    "get_venue_orders",
    "cancel_venue_order",
    "sjtu_activity",
    "sjtu_activity_signup",
    "jwc_news",
    "sjtu_news",
    "account_info",
}


class FakeMCP:
    """Stands in for MCPService so the zone can be exercised offline."""

    def __init__(self, tools=None, ok=True):
        self.probed: list[str] = []
        self.tools_list = tools or []
        self.ok = ok
        self.calls: list[tuple[str, str, dict]] = []

    def probe(self, server_id):
        self.probed.append(server_id)
        return {"ok": self.ok, "error": "" if self.ok else "连不上", "tools": self.tools_list}

    def tools(self, server_id):
        return self.tools_list if self.ok else []

    def call_by_name(self, name, tool, arguments=None):
        self.calls.append((name, tool, arguments or {}))
        return {"is_error": False, "text": f"{tool} 的结果", "structured": None}


def _apps(app_context, mcp):
    return SjtuApps(app_context.repo, app_context.settings, mcp)


def test_catalogue_covers_all_school_tools_and_is_deep_copied():
    tools = tool_lookup()
    assert set(tools) == EXPECTED_TOOLS
    assert len(tools) == 18
    zones = {zone["key"] for zone in catalogue()}
    assert zones == {"jw", "mail", "venue", "news", "account"}
    # 中文门面必须带 label，界面才有东西可显示
    assert all(tool["label"] for tool in tools.values())
    # 写操作要标出来，界面据此弹确认
    assert {name for name, tool in tools.items() if tool.get("write")} == {
        "send_mail",
        "book_venue",
        "cancel_venue_order",
        "sjtu_activity_signup",
    }

    copy = catalogue()
    copy[0]["tools"].clear()
    assert catalogue()[0]["tools"], "catalogue() 必须返回深拷贝"


def test_ensure_creates_one_builtin_server_and_is_idempotent(blank_client):
    apps = _apps(blank_client.app_context, FakeMCP())
    first = apps.ensure()
    second = apps.ensure()
    assert first["id"] == second["id"]
    assert first["name"] == "sjtu" and first["zone"] == "sjtu" and first["builtin"] == 1
    rows = [row for row in blank_client.app_context.repo.list_mcp_servers() if row["zone"] == "sjtu"]
    assert len(rows) == 1


def test_connect_stores_the_cookie_but_never_echoes_it(blank_client):
    mcp = FakeMCP(tools=[{"name": "personal_course_table", "description": "课表"}])
    apps = _apps(blank_client.app_context, mcp)
    cookie = "abcdef-123456-very-secret"

    result = apps.connect(cookie=cookie)

    assert result["probe"]["ok"] is True
    overview = result["overview"]
    assert overview["cookie_set"] is True
    # 只回显末 6 位，完整 cookie 不能出现在任何返回里
    assert overview["cookie_hint"] == "...secret"
    assert cookie not in str(overview)
    assert overview["connected"] is True
    assert overview["probed_tools"] == ["personal_course_table"]
    # 已探测到的工具标 True，其余标 False
    probed = {
        tool["mcp"]: tool["probed"] for zone in overview["zones"] for tool in zone["tools"]
    }
    assert probed["personal_course_table"] is True
    assert probed["get_mail"] is False


def test_call_forwards_trimmed_arguments_and_rejects_unknown_tools(blank_client):
    mcp = FakeMCP()
    apps = _apps(blank_client.app_context, mcp)

    out = apps.call("personal_course_table", {"semester": "2025-2026-1", "extra": ""})
    assert out["label"] == "个人课表"
    assert out["text"] == "personal_course_table 的结果"
    # 空字符串参数不发给学校接口
    assert mcp.calls == [("sjtu", "personal_course_table", {"semester": "2025-2026-1"})]

    try:
        apps.call("drop_database", {})
    except KeyError as exc:
        assert "drop_database" in str(exc)
    else:
        raise AssertionError("未知工具必须抛 KeyError")


def test_api_reports_offline_zone_without_network(blank_client):
    # 不探测时也应给出完整目录与「未填写凭据」状态
    data = blank_client.get("/api/sjtu").json()
    assert data["connected"] is False
    assert data["cookie_set"] is False
    assert data["available"] == 0
    assert len(data["zones"]) == 5
    assert blank_client.post("/api/sjtu/call", json={"tool": "nope", "arguments": {}}).status_code == 404

def test_changing_endpoint_drops_the_stale_tool_cache(blank_client):
    """换了地址以后不能还显示上一次探测到的工具（曾经真的显示过 echo/ping）。"""
    from app.services.mcp_servers import MCPService
    from app.services.sjtu_apps import SjtuApps

    repo = blank_client.app_context.repo
    settings = blank_client.app_context.settings
    mcp = MCPService(repo)
    server = repo.add_mcp_server(
        name="cache_probe", zone="custom", transport="http", url="http://127.0.0.1:8799/mcp"
    )
    repo.cache_mcp_tools(server["id"], [{"name": "echo"}, {"name": "ping"}])
    assert len(repo.list_mcp_tools(server["id"])) == 2

    mcp.update(server["id"], {"url": "http://127.0.0.1:9999/mcp"})
    assert repo.list_mcp_tools(server["id"]) == []

    # 只改名字（不是连接方式）不该丢掉工具清单
    repo.cache_mcp_tools(server["id"], [{"name": "echo"}])
    mcp.update(server["id"], {"name": "cache_probe_renamed"})
    assert len(repo.list_mcp_tools(server["id"])) == 1

    # 交大专区换 cookie / 地址同样要清
    apps = SjtuApps(repo, settings, mcp)
    row = apps.ensure()
    repo.cache_mcp_tools(row["id"], [{"name": "personal_course_table"}])
    apps.connect(url="http://127.0.0.1:9998/mcp")
    assert repo.list_mcp_tools(row["id"]) == []
