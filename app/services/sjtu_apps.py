"""交大应用专区（SJTU apps zone）。

学校已经把教务、邮箱、场馆、第二课堂这些系统包成了一个 MCP server
（SJTUGeek.MCP.Server，13 个原生工具 + 若干 Python 插件工具）。这里做三件事：

* 把「有哪些工具」讲成人话——中文名、分组、参数表单，而不是让人对着
  mcp_probe 的 JSON 猜；
* 用一条 JAAuthCookie 把内置的 sjtu 服务接上（cookie 只存本地这台机器的
  mcp_servers.headers，不进代码、不进 git）；
* 给 agent 一个稳定的调用入口，让「帮我看下这周课表和空场馆」这类问题
  变成真实的 MCP 调用，而不是模型自己编课表。
"""

from __future__ import annotations

import json
from typing import Any

SJTU_SERVER_NAME = "sjtu"
SJTU_ZONE = "sjtu"
COOKIE_HEADER = "JAAuthCookie"

# 工具清单来自 SJTUGeek.MCP.Server 的 [McpServerTool] 声明。这里写的是中文门面：
# mcp 是真实工具名，label/desc/params 只决定界面怎么问人。
ZONES: list[dict[str, Any]] = [
    {
        "key": "jw",
        "title": "教务",
        "note": "i.sjtu.edu.cn · 课表 / 成绩 / 学积分 / 考试",
        "tools": [
            {
                "mcp": "personal_course_table",
                "label": "个人课表",
                "desc": "按学期查自己的课程表：时间、地点、教师。",
                "params": [{"name": "semester", "label": "学期（留空=当前学期）", "placeholder": "2025-2026-1"}],
            },
            {
                "mcp": "personal_course_score",
                "label": "课程成绩",
                "desc": "按学期查已出成绩的课程列表。",
                "params": [{"name": "semester", "label": "学期（留空=当前学期）", "placeholder": "2025-2026-1"}],
            },
            {
                "mcp": "personal_gpa_and_ranking",
                "label": "学积分与排名",
                "desc": "统计区间内的学积分和排名，type 可选 core（核心课）或 all。",
                "params": [
                    {"name": "start_semester", "label": "起始学期", "placeholder": "2024-2025-1"},
                    {"name": "end_semester", "label": "结束学期", "placeholder": "2025-2026-1"},
                    {"name": "type", "label": "课程范围", "placeholder": "core 或 all"},
                ],
            },
            {
                "mcp": "personal_exam_info",
                "label": "考试安排",
                "desc": "考试时间与地点。",
                "params": [{"name": "semester", "label": "学期（留空=当前学期）", "placeholder": "2025-2026-1"}],
            },
        ],
    },
    {
        "key": "mail",
        "title": "邮箱",
        "note": "mail.sjtu.edu.cn · 收件箱 / 读信 / 标记 / 发信",
        "tools": [
            {
                "mcp": "get_personal_mails",
                "label": "邮件列表",
                "desc": "按邮箱与页码列出邮件。",
                "params": [
                    {"name": "mailbox", "label": "邮箱目录", "placeholder": "inbox"},
                    {"name": "page", "label": "页码", "placeholder": "1"},
                ],
            },
            {
                "mcp": "get_mail",
                "label": "邮件详情",
                "desc": "按邮件 id 读正文（id 来自邮件列表）。",
                "params": [{"name": "mailId", "label": "邮件 id", "placeholder": "123"}],
            },
            {
                "mcp": "mark_mail",
                "label": "标记已读",
                "desc": "把一封邮件标成已读。",
                "params": [{"name": "mailId", "label": "邮件 id", "placeholder": "123"}],
            },
            {
                "mcp": "send_mail",
                "label": "发送邮件",
                "desc": "发一封纯文本邮件，cc 可空。写操作，执行前请确认收件人。",
                "params": [
                    {"name": "receiver", "label": "收件人", "placeholder": "someone@sjtu.edu.cn"},
                    {"name": "title", "label": "标题", "placeholder": "小组作业进度同步"},
                    {"name": "content", "label": "正文", "placeholder": "纯文本正文"},
                    {"name": "cc", "label": "抄送（可空）", "placeholder": ""},
                ],
                "write": True,
            },
        ],
    },
    {
        "key": "venue",
        "title": "场馆",
        "note": "sports.sjtu.edu.cn · 空场 / 预约 / 我的订单 / 取消",
        "tools": [
            {
                "mcp": "get_venue_info",
                "label": "场馆信息",
                "desc": "按场馆名查有哪些运动项目和场地。",
                "params": [{"name": "venue_name", "label": "场馆名", "placeholder": "霍英东体育中心"}],
            },
            {
                "mcp": "get_field_availability_map",
                "label": "空场查询",
                "desc": "查某场馆某项目某天的占用情况。",
                "params": [
                    {"name": "venue_name", "label": "场馆名", "placeholder": "霍英东体育中心"},
                    {"name": "room_or_sports_name", "label": "运动项目", "placeholder": "羽毛球"},
                    {"name": "date", "label": "日期", "placeholder": "YYYY-MM-DD"},
                ],
            },
            {
                "mcp": "book_venue",
                "label": "预约场馆",
                "desc": "真实下单：需要场馆名、项目、日期与起止时间。写操作。",
                "params": [
                    {"name": "venue_name", "label": "场馆名"},
                    {"name": "room_or_sports_name", "label": "运动项目", "placeholder": "羽毛球"},
                    {"name": "field_name", "label": "场地名（可空）", "placeholder": ""},
                    {"name": "date", "label": "日期", "placeholder": "YYYY-MM-DD"},
                    {"name": "beginning_time", "label": "开始", "placeholder": "18:00"},
                    {"name": "ending_time", "label": "结束", "placeholder": "19:00"},
                ],
                "write": True,
            },
            {
                "mcp": "get_venue_orders",
                "label": "我的预约",
                "desc": "列出自己的场馆订单。",
                "params": [],
            },
            {
                "mcp": "cancel_venue_order",
                "label": "取消预约",
                "desc": "按订单 id 取消。写操作。",
                "params": [{"name": "order_id", "label": "订单 id"}],
                "write": True,
            },
        ],
    },
    {
        "key": "news",
        "title": "校园资讯",
        "note": "activity / jwc / news · 第二课堂与校内新闻",
        "tools": [
            {
                "mcp": "sjtu_activity",
                "label": "第二课堂活动",
                "desc": "列出最新第二课堂活动（需要 Python 插件工具）。",
                "params": [],
            },
            {
                "mcp": "sjtu_activity_signup",
                "label": "报名活动",
                "desc": "报名一个第二课堂活动。写操作（需要 Python 插件工具）。",
                "params": [{"name": "activity_id", "label": "活动 id"}],
                "write": True,
            },
            {
                "mcp": "jwc_news",
                "label": "教务处通知",
                "desc": "面向学生的教务通知列表（需要 Python 插件工具）。",
                "params": [],
            },
            {
                "mcp": "sjtu_news",
                "label": "交大新闻",
                "desc": "最新交大新闻（需要 Python 插件工具）。",
                "params": [],
            },
        ],
    },
    {
        "key": "account",
        "title": "账户",
        "note": "my.sjtu.edu.cn · 基本账户信息",
        "tools": [
            {
                "mcp": "account_info",
                "label": "账户信息",
                "desc": "自己的基本账户信息（需要 Python 插件工具）。",
                "params": [],
            },
        ],
    },
]


def catalogue() -> list[dict[str, Any]]:
    """The zone list, deep-copied so callers cannot mutate the module constant."""
    return json.loads(json.dumps(ZONES))


def tool_lookup() -> dict[str, dict[str, Any]]:
    return {tool["mcp"]: tool for zone in ZONES for tool in zone["tools"]}


class SjtuApps:
    """The SJTU zone: one builtin MCP server plus a Chinese-facing catalogue."""

    def __init__(self, repo, settings, mcp):
        self.repo = repo
        self.settings = settings
        self.mcp = mcp

    # ------------------------------------------------------------- connection
    def server(self) -> dict[str, Any] | None:
        return self.repo.mcp_server_by_name(SJTU_SERVER_NAME)

    def _cookie(self, row: dict[str, Any] | None = None) -> str:
        row = row if row is not None else self.server()
        header = ((row or {}).get("headers") or {}).get(COOKIE_HEADER, "")
        return header or (self.settings.sjtu_mcp_cookie or "")

    def ensure(self) -> dict[str, Any]:
        """Create the builtin sjtu server row if it is not there yet."""
        row = self.server()
        if row is not None:
            return row
        return self.repo.add_mcp_server(
            name=SJTU_SERVER_NAME,
            zone=SJTU_ZONE,
            transport="http",
            url=self.settings.sjtu_mcp_url or "https://mcp.sjtu.edu.cn/mcp",
            headers={COOKIE_HEADER: self.settings.sjtu_mcp_cookie} if self.settings.sjtu_mcp_cookie else {},
            enabled=True,
            builtin=True,
        )

    def connect(self, *, cookie: str = "", command: str = "", url: str = "") -> dict[str, Any]:
        """Store the credential / transport and probe once. Never echoes the cookie."""
        row = self.ensure()
        fields: dict[str, Any] = {}
        cookie = (cookie or "").strip()
        if cookie:
            # Only the header name and the cookie itself; nothing else is echoed.
            fields["headers_json"] = {**((row.get("headers") or {})), COOKIE_HEADER: cookie}
        command = (command or "").strip()
        if command:
            fields.update({"transport": "stdio", "command": command, "url": ""})
        elif url.strip():
            fields.update({"transport": "http", "url": url.strip(), "command": ""})
        if fields:
            row = self.repo.update_mcp_server(row["id"], **fields)
            # 换了地址/凭据，上一次探测到的工具清单就作废了。
            self.repo.cache_mcp_tools(row["id"], [])
        return self._probe(row["id"])

    def probe(self) -> dict[str, Any]:
        return self._probe(self.ensure()["id"])

    def _probe(self, server_id: str) -> dict[str, Any]:
        probe = self.mcp.probe(server_id)
        # MCPService.probe 自己会落状态；这里再落一次，是为了让任何 probe 实现
        # （包括测试里的假实现）都能让 overview 读到一致的 status。
        if probe.get("ok"):
            self.repo.update_mcp_server(server_id, status="ok", last_error="")
        else:
            self.repo.update_mcp_server(
                server_id, status="error", last_error=(probe.get("error") or "探测失败")[:400]
            )
        return {"probe": probe, "overview": self.overview()}

    # -------------------------------------------------------------- overview
    def overview(self) -> dict[str, Any]:
        row = self.server()
        # repo 里存的是 tool_name 列；probe 的返回值里叫 name，两种都接住。
        probed = {
            t.get("tool_name") or t.get("name")
            for t in (self.mcp.tools(row["id"]) if row else [])
        }
        probed.discard(None)
        zones = catalogue()
        available = 0
        for zone in zones:
            for tool in zone["tools"]:
                tool["probed"] = tool["mcp"] in probed if probed else None
                if tool["probed"]:
                    available += 1
        return {
            "server": {
                "id": (row or {}).get("id", ""),
                "name": SJTU_SERVER_NAME,
                "transport": (row or {}).get("transport", "http"),
                "url": (row or {}).get("url") or self.settings.sjtu_mcp_url,
                "command": (row or {}).get("command", ""),
                "status": (row or {}).get("status", "unknown"),
                "last_error": (row or {}).get("last_error", ""),
            },
            "cookie_set": bool(self._cookie(row)),
            "cookie_hint": self._cookie_hint(row),
            "connected": bool(row and row.get("status") == "ok"),
            "probed_tools": sorted(probed),
            "available": available,
            "zones": zones,
            "write_tools": sorted(t["mcp"] for z in zones for t in z["tools"] if t.get("write")),
        }

    def _cookie_hint(self, row: dict[str, Any] | None) -> str:
        cookie = self._cookie(row)
        if not cookie:
            return ""
        return f"...{cookie[-6:]}" if len(cookie) > 6 else "(已填写)"

    # ------------------------------------------------------------------ calls
    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        meta = tool_lookup().get(tool)
        if meta is None:
            raise KeyError(f"交大专区里没有这个工具：{tool}")
        self.ensure()
        cleaned = {k: v for k, v in (arguments or {}).items() if v not in (None, "")}
        result = self.mcp.call_by_name(SJTU_SERVER_NAME, tool, cleaned)
        return {"tool": tool, "label": meta["label"], **result}
