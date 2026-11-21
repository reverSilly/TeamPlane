# TeamPlane v0.8.0 发布说明

> 本包用于课程小组本地演示与验收。解压即用源码，首次启动自动生成唯一演示项目。
> 完整功能对照见 `docs/11-feature-comparison.md`，逐步验收见 `docs/12-test-guide.md`，安全检查见 `docs/13-security-review.md`。

## 1. 这个版本是什么

TeamPlane 是一个“证据驱动”的小组协作控制台：任务是否完成由可核验的作品与审读决定，而不是由成员自报百分比决定。v0.8.0 在 v0.7.0 的任务 / 审读 / 交接骨架上，补齐了：

- **计划**：AI 分析或手工导入 → 草稿 → 可编辑 → 发布审批 → 单条任务增改删 → 导出 CSV。
- **工具**：14 个内置技能、插件管理、出站 MCP 与交大专区（18 个中文门面工具）。
- **公共空间**：项目参考资料库、产出成果仓库、草稿库（历代版本 + AI 改动说明）、项目流水（收支 + 票据）；成果卡片显示真实作者（含所有提交过草稿的成员），不再把归档人算成作者。
- **画像**：个人画像 8 字段、逐字段公开、AI 概括；12 个 Agent 的称呼 / 沟通风格 / 工作原则。
- **设置**：模型网关、模型 id、Key、思考 / 视觉 / 回落模型可在页面修改并测试连接。
- **双端界面**：组长端 / 成员端一键切换，右侧常驻工作台（对话、技能、插件、MCP、交大）。
- **Agent 层**：Pydantic AI 原生工具调用、staged 暂存、执行投影、FallbackModel、上下文预算、Agent 注册表；对话附件读取、公共空间三库读写、单条计划增改删工具。

## 2. 包内有什么

```
TeamPlane-v0.8.0/
├── app/                 后端与前端静态资源
├── mcp_server/          入站 MCP 服务（11 个工具）
├── tests/               自动化测试（180 个用例）
├── docs/                设计文档 + 本包新增的对照表 / 测试指引 / 安全报告
├── examples/            演示用样例（metrics_revised.json 等）
├── specs/               Manifest 与证据 schema
├── scripts/             demo.sh、MCP 自检脚本
├── pyproject.toml       依赖声明
├── Makefile             install / dev / test / demo
├── Dockerfile           可选容器构建
├── .env.example         空白配置模板（不含任何真实密钥）
└── README.md            原有说明 + 升级步骤
```

**不包含**：`.venv/`、`data/`（数据库与作品）、`.env`（本机密钥）、`_shots/`（开发截图）、`__pycache__/`、`.pytest_cache/`。这些都由每台机器自己生成或填写。

## 3. 安装与启动

需要 Python 3.11 或 3.12。

**macOS / Linux**

```bash
cd TeamPlane-v0.8.0
python3.12 -m venv .venv
./.venv/bin/pip install -e ".[dev]"
./.venv/bin/uvicorn app.main:app --port 8000
```

**Windows PowerShell**

```powershell
cd TeamPlane-v0.8.0
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

浏览器打开 http://127.0.0.1:8000 。首次安装依赖需要联网；不配模型也能离线演示（计划走启发式、技能出模板、审计转人工）。

> **依赖修复（2026-11-21）**：上一版包漏声明了 `pydantic-ai-slim`、`python-pptx`、`tenacity`，组员会看到 `ModuleNotFoundError: No module named 'pydantic_ai'` 或 `No module named 'pptx'`。本包已在 `pyproject.toml` 的 `[project].dependencies` 补齐，重新 `pip install -e ".[dev]"` 即可；实测版本为 pydantic-ai-slim 1.107.10、python-pptx 1.0.2、tenacity 9.2.1。
> 若只想先救活旧包，可在原环境执行：`python -m pip install "pydantic-ai-slim[openai]>=1.107.10,<2" "python-pptx>=1,<2" "tenacity>=9,<10"`。

## 4. 配置模型（可选）

复制 `.env.example` 为 `.env`，填写：

```dotenv
TEAMPLANE_LLM_API_KEY=你的 Key
TEAMPLANE_LLM_BASE_URL=https://你的网关/v1
TEAMPLANE_LLM_MODEL=模型 id
```

也可以启动后在页面左侧「设置 → 模型 API」里直接改，保存即生效，点「测试连接」验证。Key 只写不读，接口只回显末四位。

## 5. 首次启动会看到什么

- 唯一项目「城市骑行数据分析」（CS337 数据分析），4 位成员：张三（组长）、李思、王博、陈可。
- 4 条任务：T1 已验收、T2 待审、T3 受阻、T4 已分配。
- 14 个内置技能、2 个插件（站内收件箱、Webhook）。
- 公共空间、流水、画像、聊天记录均为空，方便从零演示。

**想重新开始**：停服务，把 `data` 目录改名备份，再启动，会重新生成同一套演示数据。

## 6. 升级 / 从旧版本迁移

1. 停旧服务，备份旧目录（整个 `data/` 与 `.env`）。
2. 解压新包到新目录。
3. 若想沿用旧记录：把旧 `data/` 与 `.env` 复制到新包同层；不想沿用就跳过，首次启动会自动生成演示项目。
4. 重新执行 `pip install -e ".[dev]"`，再启动。
5. 浏览器强刷（Ctrl+F5 / Command+Shift+R），避免旧静态缓存。

## 7. 已知限制

- 没有登录鉴权：身份由页面选择的成员决定，**只适合本机 / 可信内网**，不要直接暴露公网。
- 交大 MCP 需要校园网 / VPN 与真实 JAAuthCookie；校外会超时。
- 计划发布后不会自动分配负责人，需要再点「按画像分配」。
- `planner` / `grader` 两个 Agent 仅声明未接线；作业批阅只有数据层，没有界面。
- 流式回答速度取决于模型；中途刷新页面，该轮不会落库。
- 没有数据库迁移工具，跨大版本请备份 `data/` 后重建。

## 8. 安全提醒（分享前必读）

- 本包已移除开发期的真实 Cookie、聊天记录与测试项目；**请勿**把运行后生成的 `data/` 或自己的 `.env` 再打包发给别人。
- 服务默认只监听 `127.0.0.1`；不要用 `--host 0.0.0.0` 裸奔。
- 交大 Cookie 仅保存在本机数据库，演示结束请清空。
- 详尽清单见 `docs/13-security-review.md`。

## 9. 验收清单（最短路径）

1. 启动后能看到唯一演示项目与 4 位成员。
2. 顶部「组长端 / 成员端」可来回切，左侧导航与右侧助手随之变化。
3. 计划面板是列表 + 进度条，点任务能看详情；「加一条任务」能保存。
4. 对话能流式回答；工具架能点名技能 / Agent。
5. 技能页能跑出一个 docx 并下载。
6. 公共空间四个页签都有内容或空态提示；流水能记一笔并上传票据。
7. 设置页能保存模型配置、测试连接、清空 Key。
8. `pytest -q` 全绿。

祝演示顺利。
