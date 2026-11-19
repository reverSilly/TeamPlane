# TeamPlane 架构讨论纪要（v0.3）

> 覆盖范围：从 commit `03afdc0`（Make every gate LLM-based）之后的全部讨论。
> 定位：不是设计文档，是**共识基线 + 未决问题清单**。设计文档见 `03-architecture.md`，
> 本文记录「为什么改成这样」和「还差什么」，供团队交接与评审准备使用。
>
> 基线状态：`03afdc0`，16 项测试通过，34 个 Python 文件，工作区干净。

---

## 一、产品定位的最终表述

### 1.1 这不是 multi-agent system

早期架构叙事偏向「多个 Agent 协作完成项目管理」，这个方向已被否决。理由是：一旦让 Agent 之间互相商量，责任链就断了——出问题时无法定位是哪个环节判断错了。

最终定位：

> **TeamPlane 替小组 leader 做四种劳动，但不把判断权交给 AI，而是交给事先约定的判据。**

### 1.2 leader 的四种劳动，以及它们能否被判据化

| leader 的劳动 | 能否判据化 | 架构归属 |
|---|---|---|
| 发布任务 | 高：把要求编译成 DAG 和每人的交付判据 | 确定性编译 |
| 检查 | 高：对照判据验产物 | 模型审读 + 人确认 |
| 合并 | 高：契约一致性和清单完整性 | 确定性检查 |
| 催稿 | 中：**何时催**能算，**怎么催**不能 | 规则 + 模型 |

这张表是分层的唯一依据：**判据覆盖得到的，用代码；覆盖不到的，才用模型。**

### 1.3 角色转变

人的角色从「监督者」变成「判据的制定者」。系统不做判官，做书记员：记下谁答应了什么，替人把杂乱的交付整理成能对照的样子，然后把「这条算不算过」递回给人点头。

---

## 二、五个参照项目带来的教训

检查了 `JWJW000/multica`、`chinmaykhatri/aligno-aura-design`、`zhimaAi/goteams`、
`zhangzhefang-github/project-manager-assistant`、`zhulvglos/ai-project-management-agent`。

**共同前提**：五个项目都在回答「怎么把 Agent 塞进项目管理」。TeamPlane 要回答的是另一个问题——**怎么让 Agent 判断「这件事真的做完了」**。

三个被推翻的假设：

| 它们假设 | 我们的反证 | 架构后果 |
|---|---|---|
| 任务/issue 是一等公民 | 以任务为中心会长出看板、状态流转、"谁在拖延"，即管理人的工具 | **以承诺为中心**（承诺是人话，证据格式不限） |
| AI 是分析层，挂在数据旁边 | 价值在"AI 建议 + 人看板"之间被稀释 | AI 必须是执行层，输出要落库、可撤销、可重放 |
| 用户愿意进这个系统 | 小组作业没人愿意再装一个 App | **入口尽量松，出口尽量紧** |

五条教训推到深处之后的架构改动：

| 来源 | 表面结论 | 推到深处 | 架构改动 |
|---|---|---|---|
| 以 issue 为中心会变成管理人 | 以产物为中心 | 产物为中心仍要求产物有形态 | **以承诺为中心** |
| AI 当分析层 | AI 当执行层 | 模型会越权下判断 | **AI 出提请，不做判定** |
| 可配置工作流是陷阱 | 用编译代替配置 | 老师中途改要求 = 全部重来 | 编译产物必须**可局部重编译** |
| 环形多 Agent 断责任链 | 单一编排者 | 单一编排者应是**时钟**，不是总控 Agent | 工位是函数，只有一处能改状态 |
| 集成边界要抽象 | 连接器插件化 | 真正缺的是从非结构化输入恢复结构 | 新增**归一化工位** |

**明确的工程红线**：GoTeams 是「社区源码可用许可 1.0」，非 OSI 开源，只能看设计不能抄代码。

---

## 三、判据的五个类别

早期把「确定性」当成「严格格式」的同义词，导致字段比对被当成通用审计路径。这个错误已修正。

| 判据类型 | 例子 | 怎么验 | 侵入性 |
|---|---|---|---|
| 存在 | 报告交了 | 有文件或链接 | 无 |
| 完整性 | 5 个交付物到了 3 个 | 计数 | 无 |
| 契约 | JSON 里有 `user_id` | 字段比对 | 高，**仅限代码/数据类** |
| 内容 | 是否回应了"指标口径"这条要求 | 模型读原文 + 引用原句 + 人确认 | 低，**不需要任何格式** |
| 质量 | 图表好不好看 | 不判 | — |

关键区分：**内容类判据不需要格式，只需要"能读"。** 一份排版混乱的 Word、一段贴在群里的文字，模型都能判断"有没有回应指标口径"，还能引原句作为依据。

因此模型不是「高级文本比对」，字段比对只适合契约判据，两者不是替代关系。

---

## 四、架构形态：一个时钟 + 六个工位

```text
群里一段话 / 网盘链接 / 截图 / 半成品 Word
                  │
        ┌─────────▼──────────┐
        │  ⓪ 归一化工位       │  认出这是什么产物，归到哪条承诺
        └─────────┬──────────┘
                  ▼
    ① 编译 → ② 派活 → ③ 收件+检查 → ④ 催稿 / ⑤ 合并
```

**新增⓪号工位的理由**：原设计隐含假设「产物是规范上传的」，这个假设在小组作业里不成立。低侵入的落点不是界面简单，而是**系统替人把乱七八糟的东西整理清楚**。

由此得到贯穿架构的原则：

> **入口尽量松，出口尽量紧。**

入口什么都能收：文字、截图、链接、半成品。出口必须紧：最后合成一个能直接交的包。格式约束全部集中在合并工位——因为那是**交付边界**，不是**协作边界**。共事的接口不必整齐，交出去的端口必须整齐。

**工位之间只通过数据表通信，不通过 Agent 对话。** 这是刻意选择，避免回到环形协同导致责任链断裂。

### 各工位的确定性/模型配比

| 工位 | 确定性 | 模型 |
|---|---|---|
| 编译 | DAG 校验、时间分布 | 从非结构化 brief 抽判据 |
| 派活 | 谁有空、谁有能力 | 任务卡的自然语言表述 |
| 检查 | 字段比对（仅契约类）、清单完整性 | 判断"这份文档有没有真的回应判据" |
| 催稿 | 何时该催（float 归零 + 承诺到期） | 怎么开口（不伤人、给出路） |
| 合并 | 契约一致性、交付物齐全 | 集成说明的撰写 |

注意模型出现的位置：**全部是"读不懂的东西"和"说话"，没有一处是"决定"。**

---

## 五、三层边界（本次讨论最重要的产出）

```text
┌──────────────┬──────────────┬──────────────┐
│  Web UI      │  MCP         │  Plane Agent │
│  人在用       │  外部 agent  │  系统自己用   │
├──────────────┼──────────────┼──────────────┤
│ 上传/下载/签字 │ 拉取/提交     │ 全局只读      │
│ 有表单有确认   │ 原子、无 UI   │ 无写权        │
└──────────────┴──────────────┴──────────────┘
        ↓              ↓              ↓
     同一批 Repository 方法，不同 scope 与入口
```

三者不是三个系统，是同一套能力的三个入口。「外部 agent 绕过控制平面」在结构上不可能——不是靠约定，是因为它们调的是同一个函数、更窄的 scope。

### 5.1 Leader 端（四个渠道，全部在 Web UI，不走 MCP）

| 动作 | 落地方式 | 现状 |
|---|---|---|
| 上传项目资料 | 进 `ProjectSource`，被编译成 `Requirement.source_ref` | 缺 |
| 从 Canvas 拉文件 | 连接器（Canvas LMS REST API）或收 zip | 缺 |
| 下载成员进度与成果 | `delivery.zip` + 每人 evidence 报告 | 有 |
| 输出最终成果 | 同上，含「要求—成果」对照表 | 有 |

**Leader 不需要 MCP。** 他的动作是「看全貌 + 签字」，这是人的动作。若他想用自己的 agent 汇总，那他就是外部 agent，走只读面。

### 5.2 Teammate 端（两个渠道，一条红线）

**下载**：只接受与自己任务有关的资料。这不只是过滤，是数据层可见性——任务卡 + 本任务上游契约 + 标记为 `all` 或 `task:T2` 的资料。

**上传**：产物（含中间产物），**不是进度**。

> **红线：「不要让他们自己上报进度」在实现上不是一句约束，是工具集里物理不存在。**
> MCP 中绝不能有 `report_progress(percent)` / `update_status(done)` / `mark_complete()`。
> 「完成」的定义权必须在系统，不能在提交者。一旦给了 `update_status`，判据就交回给了被审计的人。

### 5.3 MCP 提供什么（六个工具够用）

| 工具 | 干什么 | 现状 |
|---|---|---|
| `whoami()` | 我是谁、在哪个项目 | **缺**（当前最大的洞） |
| `list_my_tasks()` | 我的任务和状态 | 有，但签名错 |
| `get_task_context(task_id)` | 任务卡 + 判据 + 契约 | 有 |
| `list_task_sources(task_id)` | 我这条任务能看的资料 | **缺** |
| `read_source(source_id)` | 读资料正文 | **缺** |
| `read_upstream_artifact(artifact_id)` | 读上游实际交的东西 | **缺** |
| `submit_artifact(...)` | 交成果（文本） | 有 |
| `submit_artifact_uri(...)` | 交大文件/二进制 | **缺** |
| `declare_blocker(...)` | 报阻塞 | 有，名字叫 `request_assistance` |

**明确不提供**：任何进度上报、任何 `accept`/`review`/`approve`、任何跨成员读、任何改判据。

---

## 六、判断权的三个层次

边界不按「这事重不重要」划，按**能不能撤回**划。审计报告写错了，人看一眼即可否掉；「这人没在干活」说出口就撤不回来；`accepted` 一旦落库，下游据此联调，反悔代价由别人承担。

| 层次 | 内容 | 实现位置 |
|---|---|---|
| **只有人能写** | `accepted` / `revise_requested`；换人；Manifest 批准；分工落定 | `artifacts.accept()` / `request_revision()` / `approve-manifest` / `approve-assignments` |
| **代码算，模型不该碰** | 文件到没到、哈希、能不能解码；DAG 有无环；还剩几天；成员有没有报阻塞；事件流水 | `reconciler` / `db` / `utils` |
| **模型草拟，人点发送** | 催稿话术、审读报告措辞、风险摘要 | `evidence` / `intervention` / `copilot` |

一句话：

> **Plane 能替 leader 做的，是「读完、写完、算完」；不能替的是「签名」。**

### 6.1 两个重要的设计细节

**（1）模型可以描述产物，不能描述人。**

`policy.py` 现在只过滤「发给成员的话」（`FORBIDDEN_PHRASES`），**没有过滤「发给 leader 的关于人的描述」**。这是实测缺口：模型可以在 `leader_inbox` 里写「陈可这周似乎投入不足」，而策略不拦——因为那是 leader 私域。

这句话一旦进了 leader 的判断，成员就再没有辩解机会。应补 `assert_no_person_judgement()`，与催稿话术同等强度。

**（2）模型现在有权决定「要不要让 leader 知道」。**

`intervention.py` 的 `escalate` 由模型判断，等于给了它一项社会权力：可以瞒住 leader，也可以告一状。更干净的分法：

- 模型只回答「这会不会影响下游、是不是不可逆」——这是可验证的事实；
- 「要不要现在打扰 leader」由 leader 自己设的偏好决定（静默时段、每日摘要一次）——这是关系。

---

## 七、Agent Runtime 选型

### 7.1 现状：两层都用最浅的一层

**LLM 层**：`LLMClient` 只有 `json()` 和 `text()`（`llm.py:37-82`），都是单轮 `chat.completions.create`——无 `tools=`、无 `tool_calls` 分支、无多轮循环。全项目搜 `bind_tools` / `tool_call` / `tools=` 零命中。

**编排层**：`graph.py:52-65` 六个节点全部 `add_edge` 硬连线，等价于一个 `for` 循环。LangGraph 真正值钱的三样——条件跳转、循环、human-in-the-loop——一个都没用上。

后果：所有上下文都是 Python 在调用前拼好、一次性塞进 user message。模型只能读摆在桌上的东西，桌上没有的它永远不知道存在。

### 7.2 两层 Agent 的区分（本次澄清）

| | Internal Plane Agent | External Agent |
|---|---|---|
| 谁用 | 系统自己 | 用户自带（MCP 接入） |
| 能力 | **必须有完整 tool 能力** | 无所谓，用户自己决定 |
| 视野 | 全项目只读 | 仅自己的任务 |
| 输出 | 审计报告、通知、决策提请 | 产物、阻塞声明 |
| 写权 | 无 | 仅自己的产物 |

Internal agent 的 tool 不是为了「增强」，是**判断得以成立的前提**——「这个任务完成了吗」的答案不在产物里，散在整个项目里。

### 7.3 全部用现成件，不自己写

已装依赖中可直接调用（已实测导入通过）：

```text
langgraph 0.6.11     → create_react_agent / ToolNode / tools_condition
langchain-core 1.8.2 → @tool 装饰器、with_structured_output
langgraph.types      → interrupt / Command
langgraph.checkpoint → InMemorySaver
```

`create_react_agent(model, tools, prompt, response_format, checkpointer, interrupt_before)`
——tool 循环、并行调用、错误重试、状态持久化、结构化输出、暂停等人确认，全是参数。

**手写的东西可以删的比写的多**：

| 手写 | 换成 | 净变化 |
|---|---|---|
| 自研 tool loop | `create_react_agent` | 不写 |
| `llm.py:85-101` `_extract_json()` 正则 | `response_format=<Pydantic>` | 少 17 行 |
| `llm.py:47-51` `schema_hint` 拼串 | 同上 | 少 5 行 |
| 自定 tool 协议/校验/重试 | `@tool` + `ToolNode(handle_tool_errors=)` | 不写 |
| `notified_tasks` 集合去重 | `interrupt_before` + checkpointer | 可退役 |
| 文档抽取自写 | `markitdown`（单库，pdf/docx/pptx/xlsx/图片） | 少写 |

新增依赖只有一个：`markitdown`。

### 7.4 为什么不用 DSH（DeepSeek Harness）

DSH 是 DeepSeek 2025-08 开源的 MIT Agent 运行时，TypeScript/Node.js，基于 Cordis 插件架构（连 agent loop 都是插件），定位与 Claude Code / Codex 同赛道。

**结论：DSH 该坐在「外部个人 Agent」位置，不该坐 internal 位置。**

| 理由 | 说明 |
|---|---|
| 语言栈 | Node 运行时 vs Python 控制平面。要么重写 backend（12/23 前不可能），要么两个进程通信——**那就等于外部 agent** |
| 定位不同 | 它是 coding agent，靠**执行**验证（跑测试）；我们靠**判断**验证（一份报告有没有回应指标口径，没有 `assert`） |
| 成熟度 | 自标 Developer Preview，插件 API 会不兼容变更。11/25 交方案、12/23 演示，中间 break 一次演示就废 |
| 抽象层级 | 它是「操作系统」，我们是「一个很窄的判断函数」。用 OS 装一个函数，配置成本远大于收益 |
| 设计目标相反 | 它追求长程自主（连跑数小时）；我们要求审计一个产物 3–6 步收敛、轨迹可读、结果可复现 |

**值得抄的一点**：Cordis 的两个性质正好命中我们的毛病——

- *Temporal composability*（插件移除时不留残留状态）↔ 我们的 `notified_tasks` 锁死、risk 关了又开、`accepted` 后无法回退，全是状态残留；
- *Spatial composability*（依赖出现/消失时自动启停）↔ 我们六个节点硬连线，没用条件边。

这两点可以在 LangGraph 上用 checkpointer + 条件边实现，不需要 Cordis。

**该用它的地方**：演示时用一个真实外部 agent 走 MCP 交一次产物，是「侧门是通的」最有力的证据，也顺便证明「去掉 MCP 系统仍完整」。

> **DSH 是「手」，我们是「判据」。手可以换、可以插拔、可以让用户自带；判据不能外包。**

---

## 八、问题清单

### P0（必须在演示前解决）

> **2026-11-19 核对（commit `1978d66`）**：三条均已落地——`accept()` 补了无证据拒签、
> `policy` 新增 `assert_no_person_judgement`、MCP 新增 `whoami` 与环境变量身份绑定、
> `evidence` 接入 markitdown。但当时 **`markitdown` 既未装也未写进 `pyproject.toml`**，
> `except ImportError` 让二进制路径静默降级，P0 在部署上等于没修；已补依赖并加测试。
> 另外 `intervention` 的 escalate 已按第 6.1-(2) 节改成「模型答事实、代码做决定」。
> 遗留：MCP 在未设 `TEAMPLANE_MEMBER_ID` 时仍回退信任调用方（fail-open），
> 部署时必须显式绑定，或改为默认拒绝。

| 问题 | 证据 | 影响 |
|---|---|---|
| **二进制产物完全读不了** | `evidence.py:281-299`，`BINARY_FORMATS` 直接返回"读不了" | 演示时组员交的必然是 docx/pdf/截图，"模型读产物写报告"的核心主张在第一步就撞墙 |
| **`accept()` 允许无证据签字** | `artifacts.py:104-107`，`if evidence:` 缺 `else: raise` | leader 可对一个从未提交过任何产物的任务点"确认通过"，把"读过才签"的语义做空 |
| **MCP 无身份，`member_id` 由调用方传** | `server.py:38` `get_my_tasks(project_id, member_id)` | 任何 agent 可读任何人的任务，违反"只接受与自己任务有关的资料" |

### P1（影响真实可用性）

| 问题 | 证据 |
|---|---|
| 成员干预一次性锁死 | `intervention.py:45-51,70,94`，同一 task 有过任一次 member 消息即永不再发 |
| leader 升级同样一次性 | `intervention.py:96-97` `if has_leader_note: continue` |
| `copilot.py` 死代码 | `:129` 仍比对已不存在的 `state == "failed"` |
| `source_ref` 是假指针 | `seed.py:90-93` 值为 `"rubric.p1"`，指向不存在的文档，模型无法引用 |
| `planner` 未用 `busy_windows` | `planner.py:91-93` 只传 name/hours/skills/preferences |
| 审计上下文靠预拼 | `evidence.py` 一次性拼 prompt，只看 `latest_artifact`，不知任务声明了几个交付物 |
| `submit_artifact_snapshot` 只有文本 | `server.py:68-88`，而 `instructions` 声称"大文件用 URI"，该工具不存在 |

### P2（已知边界，方案文档说明即可）

| 问题 | 证据 |
|---|---|
| 无鉴权 | `app/api/*.py`、`main.py` 搜 `Header`/`Depends`/`Authorization` 零命中 |
| UI 无项目创建/成员管理表单 | 前端只走 `bootstrap` 的 demo 项目 |
| Webhook 未实现 | 仅出现在 `docs/03-architecture.md` 与 `agent_work.py` 注释 |
| 无关键路径/浮动时间 | 无 float 计算，无法用"还有几天浮动"决定是否升级 |
| 无跨项目负载 | `available_hours` 是项目内视角，成员跨项目时双重计算 |
| 贪心而非最优分配 | `_by_skill` 按字面重合 + 剩余时间排序，人多会偏 |

### 文档与规格漂移

| 位置 | 现状 |
|---|---|
| `specs/artifact-evidence.schema.json:35,39` | 仍枚举 `passed/failed/needs_review`，仍要求 `checks`+`confidence` |
| `specs/agent-work.md:58` | 仍写 `evidence.audited`，实际是 `evidence.reported` |
| `docs/05-mvp-demo.md:45,48` | 仍描述 `TODO` 占位检查与 `failed` 状态 |
| `README.md` | 演示脚本仍写"审计失败"，该状态已不存在 |

---

## 九、待决策

1. **`recommendation: accept` 的 UI 呈现**：字段本身合理，但绝不能预勾选、不能一键采纳。若将来做"批量确认"，这条界线会立刻破掉。是否永久禁用批量？
2. **模型能否决定打扰 leader 的时机**（见 6.1-(2)）：改为"事实归模型、时机归偏好"需要新增一张偏好表。
3. **审计的输入单位**：从 `audit_artifact(artifact)` 改为 `audit_task(task_id)`，判据是任务级的，产物只是证据来源之一。这决定 tool 清单的形状。
4. **是否引入 `langchain-mcp-adapters`**：建议不引入。内部 agent 与外部 MCP 共用的是 `Repository` 层，不是 MCP 传输层；内部同进程绕 stdio 只增加调试难度。
5. **`request_assistance` 是否改名 `declare_blocker`**：语义上是"声明阻塞"而非"求助"，与"阻塞是声明不是推断"对齐。

---

## 十、下一步建议顺序

| 顺序 | 动作 | 解决什么 | 成本 |
|---|---|---|---|
| 1 | MCP 身份注入（`whoami` + token，工具不接受 `member_id`） | P0 权限洞 | 半天 |
| 2 | `audit` 节点换 `create_react_agent` + 3 个工具，`response_format=AuditResult` | 审计第一次看得到整个项目 | 1 天 |
| 3 | 接 `markitdown` 做 `extract_document` | P0 二进制 | 半天 |
| 4 | `ProjectSource` 表 + `source_ref` 真锚点 | 让审计能引用指导书 | 1 天 |
| 5 | `artifacts.accept()` 补"无证据不可签" + 干预去重改 `(task_id, risk_kind)` | P0 + P1 | 半天 |
| 6 | 修 `copilot.py:129` 与四份规格文档 | 漂移 | 半小时 |
| 7 | `graph.py` 加条件边（`cannot_tell` → 请求补充 → 再读） | 让 LangGraph 第一次真正被用上 | 半天 |

时间约束：**11/25 交方案，12/23 演示**。方案文档现在比代码更值钱——要交的是「这四种劳动为什么能被判据化、判据由谁定、模型做到哪一步为止」。

---

## 附：一句话版本

> 我们不做判官，我们做书记员：记下谁答应了什么，替他把乱七八糟的交付整理成能对照的样子，然后把「这条算不算过」递回给人点头。
>
> 模型负责读和说，代码负责记和算，人负责签。
