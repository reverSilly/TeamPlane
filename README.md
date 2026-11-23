# TeamPlane v0.8.2

本版修复多人或 Agent 并行修改计划时的编号冲突。升级时先停止旧版，备份并复制旧目录中的 data 和 .env 到新版目录。首次启动会在副本中修复重复编号，原编号保留给最早创建的任务，其他同号任务分配新编号。按编号设置的依赖仍指向保留原编号的任务，可在任务详情核对。尚无提交的任务不显示复核标记。

用一个新项目就能演示完整的团队协作。组长填写项目说明，添加组员，生成并发布计划，逐项确认负责人。组员在自己的任务下交稿，组长打开待审作品，验收后可以导出交付包。

## Windows · Anaconda 启动

解压到新文件夹，在 Anaconda Prompt 中进入包含 `pyproject.toml` 的目录。已有 `teamplane-v08` 环境可以继续使用。首次安装本版时运行以下命令。

```bat
conda activate teamplane-v08
python -m pip install -e ".[dev]"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

全新电脑先运行 `conda create -n teamplane-v08 python=3.12 pip -y`。打开 http://127.0.0.1:8000 ，在浏览器访问 http://127.0.0.1:8000/healthz 可确认服务已启动。之后在同一环境、同一目录中仅需运行启动命令，按 Ctrl+C 停止。

## 比赛演示

默认首次启动带有「城市骑行数据分析」示例。点左侧「＋ 新建」就能在同一实例建立空项目。要演示从零组队，可取消「创建时生成计划草稿」，填好组员姓名和技能之后再点「生成计划草稿」。离线时草稿卡会标记「规则模板」。接通模型后，按项目说明生成的草稿会标记「Agent 生成」。想在没有示例的空库开场，可在新目录首次启动前运行 `set TEAMPLANE_DEMO_SEED=false`。

按 [功能测试指引](docs/12-test-guide.md) 的「空白项目演示」一节走通组长和成员两端。[发布说明](docs/10-release-notes.md) 列出了修订稿验收和交付包的变化。

## v0.8.0 相对 v0.7.0 的新增

- **Agent 层统一到 Pydantic AI 原生工具调用**：审计 Agent 可真实调用 `notify_member` / `report_to_leader` / `update_task_node_state` 三个工具；Compiler Agent 可调用 `list_source_docs` / `inspect_source_doc` / `get_member_profiles` / `get_current_manifest` 四个只读工具，按需翻资料而不是一次性塞满 prompt。工具调用先暂存（staged），Agent 干净结束并产出合法结构化输出后才原子落库，中途断线不会留下半成品状态。证据见 [tests/test_pydantic_ai_tools.py](tests/test_pydantic_ai_tools.py)。
- **Layer 2 执行投影**：上游节点状态变化时通过 hook 把快照推给全部下游，下游标记 `projection_stale`，审计 Agent 增量重算后写入 `projected_seq`。Spec DAG（第一层）与 Execution 投影（第二层）权责分离，见 [docs/05-mvp-demo.md](docs/05-mvp-demo.md)。
- **编译器 · 改派工作台**：草稿会话里上传资料、快速改派 / 改放行策略、或用自然语言迭代，最后由组长在工作台批准为第一层变更预览。
- **成员画像**：支持 survey / manual / github 三种采集渠道，画像只用于任务匹配，不做个人综合分。
- **人工审核台**：模型不可用或产物无法读取时，任务转入 `manual_review_required`，人工审核台拥有与审计 Agent 完全对等的上下文与写权限，绝不假装通过。
- **模型运行时**：Tenacity 作为唯一重试所有者（客户端 `max_retries=0`）、指数退避 + 抖动、可选 FallbackModel 次端点、结构化输出校验重试、`llm_output_mode` 可选 auto / tool / prompted。
- **彻底去 Rule-Based 化**：v0.7.0 的 `mode: "rules"` 规则降级路径已移除，无模型时统一转人工审核。
- **Agent 注册表（WP2）**：`app/agents/registry.py` 是所有模型型 Agent 的唯一事实来源——system prompt、输出类型、可用工具、采样温度、请求上限、需要的技能都在一处声明。12 个条目里 `planner` / `grader` 明确标为 `wired=false`（WP6 才接线），注册表不会把未接线的东西算成能力。`GET /api/agent-work/agents` 直接返回这张表，界面与设计书读的是同一份声明。
- **流式回答（WP2）**：`app/services/streaming.py` + `app/api/stream.py` 提供 4 个 SSE 端点（组长助手 / 成员助手 / 工作台协助 / 作业批阅），事件序列 `start → thinking → text → tool_call → tool_result → done`。前端 `app/static/streams.js` 用 fetch + ReadableStream 手写 SSE 解析（EventSource 不支持 POST），文本经打字机队列 18–30ms/字吐字，默认先展示思考过程。生成中途失败只发 `error` 帧并保留 `stream_runs` 记录，**不写半成品对话**。
- **上下文预算（WP2）**：`app/services/context_budget.py` 用不依赖 tokenizer 的估算（CJK 1.6 字/token、ASCII 4 字符/token），按「任务契约 > 最新产物 > 近期事件 > 历史对话」的优先级裁剪，超预算时用模型摘要压缩并显式标注「以下为早期内容的摘要」。助手对话、工作台协助、作业批阅都走同一套预算。

## 流式回答怎么看

组长工作台或成员视图里提问后，回答会边生成边显示：先出现「思考过程」块（deepseek-reasoner 这类模型才有，生成时自动展开），然后正文逐字出现，工具调用会追加到正文下方。

输入框上方有两个开关，逐次提问生效，不需要改配置：

- **显示思考过程**：默认打开，取消勾选就只显示正文。
- **深度思考（较慢）**：勾上后这次提问改用推理模型（`TEAMPLANE_LLM_REASONING_MODEL`，默认 `deepseek-reasoner`），适合「这个方案哪里站不住」这类问题；不勾用日常模型，快得多。

退回到一次性返回可以用同名的非流式端点（`/api/projects/{id}/copilot/leader`），脚本与 MCP 走的是那条。生成中途失败只会收到一个 `error` 帧，**不保存半成品**；浏览器关掉页面时那次 run 会被记成 `client_disconnected` 而不是一直挂着「生成中」。

## 已有项目怎样升级

1. 停止旧服务，复制整个旧项目作为备份。数据库和作品需要一起保留在 data 目录里。
2. 把新包解压到一个新目录，在看到 pyproject.toml 的这一层操作。若要接着旧记录演示，将旧项目的 data 文件夹和 .env 文件复制到这里。若使用自定义数据库或作品路径，检查 .env 中这两个路径。首次用新版本打开的是数据库副本。
3. 使用 Python 3.11 或 3.12，以下示例用 3.12。电脑只有 3.9.6 时先另外安装 Python 3.12。每台电脑在本机创建虚拟环境。已有使用 3.12 的环境也可在原项目备份后更新源码，并重新执行安装依赖这一步。

**Windows PowerShell**（在包含 pyproject.toml 的文件夹打开）

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

**macOS 终端**（先进入同一层目录）

```bash
python3.12 -m venv .venv
./.venv/bin/python -m pip install -e ".[dev]"
./.venv/bin/python -m uvicorn app.main:app --port 8000
```

浏览器打开 http://127.0.0.1:8000 。若仍显示旧页面，Windows 按 Ctrl+F5，Mac 按 Command+Shift+R。想从头演示时，先停服务，把 data 改名留作备份，再启动即可重新生成初始项目。自定义数据路径时，同时备份相应数据库和作品目录。恢复时停服务，把备份的整个 data 放回原位置。

首次安装依赖需要联网。基础演示可离线运行；使用真实模型时，从旧版复制 .env 或参照 .env.example 填写模型地址、模型名和 API Key。压缩包内仅包含空白配置示例。

## 三个角色的一轮演示

1. **王博提交。** 在成员视图选择王博，在 T2 点“提交作品”，选择 examples/metrics_revised.json。勾选下游样例，并将陈可选为文件接收人。
2. **陈可验证。** 切到陈可，打开“样例交接”，下载本版文件。实际读取 user_id、started_at、distance_km，核对数值与单位；按实际结果填写验证记录。确认依赖已恢复时勾选解除卡点。组长可看到本版回执。
3. **组长审读。** 在组长工作台 T2 卡点击“审读与变更”，查看文件名、版本、验收项、正文摘录或下载原件。可运行“审读本版作品”，也可直接人工审读。分别填写“发给负责人”和“组长备忘”。王博的共享对话会显示他的反馈；组长自己的共享对话会显示备忘。按需标记已读。
4. **试一次任务变更。** 在同一窗口展开“变更任务要求或申请豁免”，修改一条验收项并写明原因，点“预览影响”。核对变更前后、涉及的上下游和模型建议的关联状态调整，再点“批准应用”。点击“放弃预览”可结束这次提议。已批准的规约会同步进入下载交付包中的 manifest.json。
5. **检查共享边界。** 陈可私聊询问助手，或让助手代问王博。需让其他成员参考自己的想法时，选择共享对象并确认摘录。成员视图可展开全组任务进展；正文和个人对话沿用原有的提交审阅、指定接收人及样例交接规则。

## 放行方式与文档范围

- 新项目与 v0.6.0 升级任务默认由组长确认。组员合并版数据库里已经保存的放行设置会沿用，可在审读窗口逐项核实。开启自动审读需通过变更预览。全项满足、原文引用匹配且模型建议通过时，系统可自动验收；模型有明确、可核对的部分完成或退回意见时，可按相应建议更新进度。成员已登记的卡点需要负责人确认解决。
- DOCX 读取正文段落与表格，XLSX 读取工作表中的单元格值和公式文本，PDF 读取文字层。原件用于核对图片、批注、图表、复杂版式和扫描件。每份摘录最多 14,000 字；有截取提示或内容无法读取时，交由人工判断。模型暂不可用时，组长可直接审读，模型恢复后可在任务窗口重新审读。
- 原件上传上限 16 MiB，下游交接的 UTF-8 文本样例上限 64 KiB。各人的电脑单独启动会形成各自的演示数据。多人同步演示需使用同一个服务实例。角色选择器用于本地演示，正式产品仍需登录鉴权。
- 其他版本遗留的待批准预览需要重新生成，以便审核当前任务版本。已完成的审读、任务、聊天和版本记录沿用各自数据库。升级两份独立数据库时，可分别在两个目录演示；本包合并的是程序功能。

## 个人 Agent 接口

MCP 增加 whoami、list_my_messages、ack_message。可用 TEAMPLANE_PROJECT_ID 和 TEAMPLANE_MEMBER_ID 约束本次 MCP 进程的项目与身份。消息、上游任务状态和文件版本可按需拉取。站内提醒默认可用。如果需要将新建的成员风险干预提醒推送到自有 HTTPS 服务，管理员可在 .env 中配置 TEAMPLANE_MEMBER_WEBHOOKS，值是以成员 ID 为键、回调地址为值的 JSON 对象。推送内容仅包含事件类型、提醒编号、成员编号及通道；正文通过成员接口查看。

## 成员协作演示

此场景使用「城市骑行数据分析」示例。升级步骤见上文「已有项目怎样升级」。

1. 陈可在任务助手中输入“帮我问问王博样例做好了吗？”。王博在共享对话收到带陈可署名的代问，点“回复”即可定向回答。组长和组员都可在共享对话中选择某位成员或全组。页面打开时约每四秒更新，项目检查产生的成员提醒也会送到这里。
2. 王博在“提交作品”中选择文件及接收人。单个文件最多 16 MiB，支持原文件下载。核对下游接口时，可以另外勾选交接 UTF-8 文本样例（最多 64 KiB）。组长可审阅提交文件。成员可以下载获准查看的原件。
3. 展开“我提交和收到的作品”管理定向共享，点“刷新作品”读取其他窗口的更新。撤回并删除文件会一并移除该版的审阅和验证记录。新版本沿用递增编号。已经交接的样例仍按任务依赖可见，作品列表的勾选项控制额外的接收成员。
4. 陈可保存读取结果后，交接卡折叠并显示结果，原表单关闭。撤回验证只撤回这一版本的读取记录；如果卡点再次出现，可以重新请求协助。
5. 成员点击页首项目状态可看风险来源，自己负责任务可看详细原因。协助请求和沟通记录均可展开查看详情。

当前各角色使用同一服务实例时可以收发消息。不同电脑各自启动的本地数据库分别保存记录。助手在私聊中可参考该身份可见的近期消息，以及他人主动共享的对话摘录。演示版通过身份选择器切换角色。

## 演示协助请求

陈可在 T3 的任务卡上可以看到原先登记的卡点和希望获得的帮助。新任务遇到卡点时，负责人点击“请求协助”，填写这两项后提交。每个任务同时跟进一条请求，其他相关情况可写入处理说明。协助请求会出现在组长工作台，任务助手也可以参考其中的信息。

1. 切到组长，在“任务协助、交接与风险”找到陈可的请求，填写“请王博提供距离单位和一条可运行的样例”，点击“记录进展”。
2. 切回陈可，在 T3 卡中查看组长的回复，也可以向助手询问“我的协助进展如何？”。另一台已打开的页面需要刷新才能看到新进展。
3. 如已有王博共享的文件，下载并实际读取。若仍需确认单位，只保存读取结果，保留协助请求。卡点全部解决后，陈可可填写处理说明并点击“确认已解决”，或在保存通过的验证记录时同时勾选解除阻塞。
4. 回到组长工作台，在“历史协助请求”中查看跟进过程。T2 的产物验收仍由组长单独决定。

从 v0.4 升级会读取原数据库里的卡点事件和交接验证记录。旧版缺少明确解决记录的历史卡点会标为“历史记录”。新演示库已为陈可预置一条请求；王博需要主动共享文件，陈可才会收到相应版本的样例。

## 从本地演示到邀请制试用

建议首批服务一个课程项目组。组长从空项目建立分工，两名成员完成一次上下游文件交接，并通过协助请求处理一个真实卡点。首版以这段经历能独立完成作为验收目标。

| 顺序 | 实施内容 | 交付检查 |
| --- | --- | --- |
| 1. 账号与团队 | 增加登录、邀请和退出团队，由服务端会话确定身份；覆盖任务、文件下载、对话、共享摘录、项目导出与智能体接口。 | 用两个项目、三个独立账号测试，成员只能读取或修改获准的数据。 |
| 2. 空项目工作流 | 用现有项目、成员、任务和验收 API 做建组、任务分配、依赖设置、文件上传与接收的页面。把截止时间和阶段改为每个项目可配置。 | 组长无需修改代码或使用演示身份即可创建课程项目，并邀请同学交接文件。 |
| 3. 部署与恢复 | 部署一个独立试用实例，数据库与文件挂载持久卷，配置 HTTPS、模型密钥、备份和恢复。为交接和协助进展增加站内未读提示。 | 重启后任务、文件和进展均可恢复。两个浏览器分别以组长和成员账号完成一次协作。 |
| 4. 小组试用 | 邀请 1–3 个自愿小组使用一个作业周期，先观察首次交接和求助。请参与者说明共享后谁能看见内容。 | 记录独立完成交接的小组数、请求首次获回应的时间，以及用户误解可见范围的具体步骤。 |

智能体以参与者确认共享的摘录和相关任务事实给建议，并展示来源。涉及调整分工、截止日期或团队决定时，应将建议交给相关成员确认。试用前，用真实模型分别测试经授权的引用、未授权的提问和上游换版后的答复。

## 演示团队对话

打开“成员视图”，选择王博，向任务助手输入“建议先做距离分布图。我的草稿还要再改。”点击询问后，这一轮对话会保存在本机项目数据库中。选择该条消息下的“选择内容与他人共享”，将预览改为“建议先做距离分布图”，勾选陈可并确认共享。也可以先生成摘要，再编辑预览文字。每次共享只发送确认时的文字。

切换到陈可，问“王博建议我先做什么？”展开回答下的来源，核对作者和实际共享内容。其他已打开的窗口可点击“刷新对话”。切到组长，展开“我可见的共享意见”，检查定向给陈可的内容是否隔离。王博可另选组长或“全组成员”。切回王博或刷新网页，可继续自己的对话。

历史保存在 SQLite，模型回答会参考本人最近 8 轮的摘录、至多 6 条获准参考的意见和当前任务事实。接收方只能获得已共享的文字。现有身份选择器用于本地演示，能接触这个演示实例的人可以切换身份；请使用模拟内容。配置模型后可进行自由追问和生成摘要。未配置模型时不再用规则冒充 Agent 判断：助手只陈述看板事实与最近记录，并明确标注当前处于人工降级模式，摘要可手动编辑。

## Windows 升级与验证

1. 在运行旧版的 PowerShell 中按 Ctrl+C，备份原项目的 data 文件夹。
2. 将新版解压到新目录。需要旧数据时，将备份的 data 和 .env 复制到新版含 pyproject.toml 的目录，检查自定义路径是否指向副本。
3. 使用 venv 的组员在新版目录建立本机环境后运行以下命令；使用 Anaconda 的组员按本文开头启动。打开 http://127.0.0.1:8000 并按 Ctrl+F5。
   
```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

升级后，选择演示身份“陈可”，在 T3 任务卡下查看王博已共享的最新版。未验证的文件会展开正文，可以下载并用自己的图表脚本读取。已有 v3 且原文件仍在时无需重新提交。

王博在 T2 的“提交作品”窗口可以选择文件或粘贴内容，勾选共享后，下游收到本次提交的完整文本（最多 64 KiB）。示例见 examples/metrics_revised.json。陈可反馈实际读取结果，并在卡点确实消除时勾选解除阻塞。组长切回工作台可见该版本的结果，其他已打开的页面可刷新。T2 的正式验收由组长单独决定。演示身份用于本地切换，尚未接入账号鉴权。



> A declarative collaboration control plane for human–agent teams.
> 让证据说话，不监视人。

TeamPlane 面向课程大作业、科研小组和任何“多人 + 多个个人 Agent”共同交付的场景。它不把 Agent 做成“自然语言版的 Trello”，而是把 K8s 的**声明式规约、调谐循环、命名空间隔离**迁移到团队协作中：

- **Desired State**：Leader 与 Agent 把作业说明、Rubric 和接口要求编译为 `ProjectManifest`；
- **Actual State**：成员提交代码、数据、草稿等可审计产物，而不是自报“完成 80%”；
- **Reconciliation**：Agent 对比两者，产出证据状态、风险、最小帮助动作和可逆的重规划建议；
- **Human authority**：系统可以调度任务，但不能调度人。任何人员调整都需要成员确认与 Leader 批准。

## 为什么不是“又一个校园聊天助手”

| 常见做法 | TeamPlane |
| --- | --- |
| 问一句、答一句的短生命周期 | 事件驱动调谐循环，持续比较期望状态与实际产物 |
| 靠成员口头汇报进度 | 只读产物，输出可质疑的 evidence checks |
| 一个万能聊天框接十个 MCP | 控制平面 + 角色 Copilot + Agent Work 接口 |
| 群里公开催人 | 私域优先、透明披露、无公开排名 |
| LLM 直接改任务和换人 | 组长指定放行方式；更改规约与分工需人工确认 |

## 当前实现

- FastAPI + SQLite 的可运行控制平面；
- LangGraph 编排的六节点 Agentic Workflow；
- 七个明确职责的 Agent/服务角色（部分在 MVP 中合并）；
- Leader / Member 双视角 Web UI；
- 项目、任务 DAG、成员画像、产物、证据、风险、干预、重规划、交付包；
- 无 API Key 或产物读不了时转入人工审核台（`manual_review_required`），不假装通过（见 [ADR 0003](docs/adr/0003-model-reports-human-decides.md)）；
- 内置 MCP Server 雏形，可被个人 Agent / OpenClaw 调用；
- 五个页面：组长工作台、成员视图、人工审核台、编译器·改派、成员画像；
- 一份带“契约字段不一致、成员确认阻塞、工作量超载”的演示数据。

## Quickstart

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

uvicorn app.main:app --reload --port 8000
```

打开 <http://127.0.0.1:8000>。首次启动会加载演示项目“城市骑行数据分析”。

点击 **检查项目进展**，可以看到：

1. 审读王博提交的 JSON，在报告里引用原文指出 `uid/startedAt/distance` 与契约 `user_id/started_at/distance_km` 对不上；
2. 识别陈可已确认的阻塞，以及 T4 的上游依赖风险；
3. 先给成员生成私域帮助，再给 Leader 生成带事实、影响和选项的风险摘要；
4. 生成缩小范围、拆分任务或“经确认后转交”的可逆方案，不自动换人。

### Test

```bash
pytest
```

### Docker

```bash
docker compose up --build
```

### MCP Server

```bash
# 先启动 HTTP 服务
uvicorn app.main:app --port 8000

# 另开一个终端
TEAMPLANE_API_URL=http://127.0.0.1:8000 teamplane-mcp
```

MCP 暴露 `get_my_tasks`、`pull_task_context`、`get_dependency_contract`、`submit_artifact_snapshot`、`request_assistance` 等工具，另支持身份查询、查看提醒和确认已读。详细边界见 [Agent Work 协议](specs/agent-work.md)。

## 架构

```text
Leader Web UI ── Leader Copilot ┐
                                ├── Team Control Plane ── SQLite / Artifact Store
Member Web UI ── Member Copilot ┘             │
                                              ├── Project Manifest + DAG
                                              ├── Evidence / Risk state
                                              ├── Communication policy
                                              └── Replan proposals
                                                        ▲
                                                        │ Agent Work API / MCP
                                              External personal agents
```

### 控制平面 vs Agent

**确定性服务**负责只做事实：状态机、权限、文件哈希、DAG 校验、事件记录、交付打包。**判断类工作全部交给模型**：审读、巡检、分工、升级、重规划。

**Agent 只负责需要理解与生成的部分**：

| 角色 | 职责 |
| --- | --- |
| Project Compiler | 将说明、Rubric、资料编译为 Manifest 与 DAG |
| Assignment Planner | 在技能、档期、依赖、负载约束下提出分工与备选 |
| Evidence Auditor | 将产物映射为明确的 evidence checks，允许 `unknown` |
| Reconciler | 比较期望与实际，产出风险；不做人格判断 |
| Intervention Agent | 选择私域帮助、透明升级与最小下一步 |
| Replanner | 生成可逆的范围/拆分/支持方案，等待人工批准 |
| Delivery Agent | 汇总证据与产物，生成可追溯交付包 |

Agent 层统一走 Pydantic AI：`app/services/llm_runtime.py` 提供 `PydanticAIRuntime`（Tenacity 独占重试、可选 FallbackModel）与流式事件；`app/agents/llm.py` 是门面，暴露 `run_agent` / `stream` / `structured` / `json` / `text` / `vision`，并给出 `supports_native_tools` 判断——模型支持原生工具调用时走工具循环，否则回落 prompted JSON，两条路径最终落库的状态机完全一致。

Reconciler 的 LangGraph 流程：

```text
START → observe → audit_artifacts → detect_risks → intervene → propose_replan → finalize → END
```

见 [Agentic Workflow](docs/02-agentic-workflow.md)。

## 核心原则

1. **没有检测到证据 ≠ 没有工作。** 设计、阅读和调研可能暂时没有代码或文档产物。
2. **不生成个人综合分。** 画像只用于特定任务的匹配，并附理由、不确定性与备选方案。
3. **不公开排名、不公开催人。** 先私域帮助，只有影响依赖或关键路径时才向 Leader 升级。
4. **透明而非秘密监控。** 成员能看到哪些信息会被共享、为何升级。
5. **Agent 是参谋，不是管理者。** 任务可自动调度，人不能被自动替换。
6. **最小充分上下文。** 不是“给 Agent 越多越好”，而是完成任务所需且被授权的信息。

## 仓库结构

```text
app/
  agents/       审计、干预、重规划、分工、LangGraph 编排
  compiler/     Project Compiler 草稿会话（第一层 Spec DAG 变更提案）
  profiles/     成员画像采集（survey / manual / github）
  services/     确定性状态、证据、投影、仪表盘、交付、Copilot、Office 生成
  api/          项目、任务、成员、Agent Work、编译器、画像路由
  static/       Leader / Member / 人工审核台 / 编译器 / 成员画像 Web UI
mcp_server/     Agent Work MCP adapter
specs/          Manifest / Artifact / Agent Work 协议
docs/           产品边界、架构、沟通政策、演示与开放问题
tests/          端到端工作流与政策测试
```

## 文档

- [讨论沉淀与关键决策](docs/00-discussion-digest.md)
- [产品边界](docs/01-product-scope.md)
- [系统架构](docs/03-architecture.md)
- [Agentic Workflow](docs/02-agentic-workflow.md)
- [沟通与透明政策](docs/04-communication-policy.md)
- [MVP 与演示脚本](docs/05-mvp-demo.md)
- [开放问题](docs/06-open-questions.md)
- [团队交接与并行开发](docs/07-team-handoff.md)
- [架构讨论纪要 v0.3](docs/08-architecture-review.md)
- [CI/CD 式 DAG 调谐与去规则化](docs/09-cicd-dag-reconciliation.md)
- [原始讨论稿](docs/original-brainstorm.md)

## 这个骨架刻意没做什么

- 没有生产级认证、租户隔离和对象存储签名上传；
- 没有真实 Canvas / 飞书 / GitHub 连接器，只留了统一产物入口；
- 没有自动执行“换人”，因为那会把人类错误地当成可重启的 Pod；
- 没有把 LLM 输出当作事实：模型只能写报告和建议，组长可按任务启用基于原文引述的自动放行。

这些是接下来最适合分给其他成员并行推进的模块。

## License

MIT
