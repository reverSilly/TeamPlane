# MCP 与交大专区

这份文档回答三个问题：出站 MCP 怎么配、它怎么进 agent 的工具箱、交大专区为什么长这样。

## 1. 出站 MCP：右侧工作台 → MCP

TeamPlane 现在既是 MCP 的 **服务端**（`mcp_server/server.py` 暴露 11 个入站工具），
也是 MCP 的 **客户端**（`app/services/mcp_servers.py`）。

登记一个服务只需要三样东西：标识（英文）、地址或 stdio 命令、传输方式。

| 传输 | 配置 | 说明 |
|---|---|---|
| http（streamable） | url = https://… | 远程服务首选；交大专区走这条 |
| sse | url = https://… | 老式 MCP 服务 |
| stdio | command = 可执行文件 + 参数 | 本机子进程；需要本机装好运行时 |

点「连接探测」会真的连一次、把工具清单缓存进 `mcp_tools` 表，并把结果写回
`mcp_servers.status / last_error`。失败时 `last_error` 给的是最内层原因
（例如 `SSLWantReadError: …`），不是 `unhandled errors in a TaskGroup` 这种外壳。

### 没有校园网也能自查

交大端点只在校园网 / VPN 内可达，校外直接连会超时。想区分「代码坏了」还是
「网络不通」，先跑本机自检：

```bash
cd TeamPlane-v0.8.0
PYTHONPATH=. .venv/bin/python scripts/mcp_selftest.py     # 起一个 127.0.0.1:8799 的最小 MCP
# 另开一个终端，在工作台 MCP 页签登记 http://127.0.0.1:8799/mcp → 连接探测
# 期望：tools = ["echo", "ping"]，ping 返回 selftest-ok
```

## 2. 进 agent 工具箱

对话里的助手有两个新工具（`app/services/agent_tools.py`）：

- `list_mcp_tools()`：列出启用的 MCP 服务、状态、最近错误和最多 12 个工具名+描述；
- `call_mcp_tool(server, tool, arguments)`：按服务标识调一个工具，参数是 JSON 字符串。

这样「帮我看下这周课表」就不需要模型自己编，它可以先 `list_mcp_tools` 找到
`sjtu` 下的 `personal_course_table`，再 `call_mcp_tool` 真正去查。停用的服务会被拒绝
（PermissionError），调用失败会以「工具返回错误：…」的形式回到模型，而不是整个回合崩掉。

## 3. 交大专区：右侧工作台 → 交大

学校的教务 / 邮箱 / 场馆 / 第二课堂已经包成一个 MCP server（源码见 `_refs/sjtu-mcp-server`，
C# + 若干 Python 插件工具）。直接把这些英文工具名丢给用户不好用，所以
`app/services/sjtu_apps.py` 做了一层 **中文门面**：

| 分组 | 工具 | 读写 |
|---|---|---|
| 教务 | 个人课表、课程成绩、学积分与排名、考试安排 | 只读 |
| 邮箱 | 邮件列表、邮件详情、标记已读、发送邮件 | 发信是写操作 |
| 场馆 | 场馆信息、空场查询、预约场馆、我的预约、取消预约 | 预约/取消是写操作 |
| 校园资讯 | 第二课堂活动、报名活动、教务处通知、交大新闻 | 报名是写操作 |
| 账户 | 账户信息 | 只读 |

**接法**：在「交大」页签粘贴 `JAAuthCookie`（浏览器登录 my.sjtu.edu.cn 后 Cookie 里那一段）
→「保存并探测」。cookie 只写进本机 `mcp_servers.headers_json`，接口只回显末 6 位，
既不进代码也不进 git。没有 cookie 时，目录照样可见，只是每张卡片标「平台未列出」。

写操作（发信、预约、取消、报名）在界面上会先弹一次确认，避免误触真的下单。

**为什么默认走 HTTP 而不是 stdio**：方案里写的 `SJTUGeek.MCP.Server --use-stdio`
需要本机 dotnet，本机没有；HTTP 端点只需要网络。`connect()` 也接受 `command` 参数，
换到装了 .NET 的机器上可以随时切回 stdio。
