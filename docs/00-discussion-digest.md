# 讨论沉淀与关键决策

> 本文件把从“校园 Agent 还能做什么”到“TeamPlane 技术骨架”的讨论压缩为可执行结论。
> 完整探索过程保留在 [原始讨论稿](original-brainstorm.md)。若两者冲突，以本文件和代码为准。

## 1. 起点：Agent 未被发现的能力角落

当校园 MCP 已经覆盖课表、水电、校车、教务、图书馆等系统时，继续做“自然语言版 UI”不会产生新价值。真正值得探索的是：

1. **跨源异构信息对账**：规则文档、票据/截图、系统状态一起找茬。
2. **有状态的异步驻留**：不是问一句答一句，而是在条件满足时主动触发。
3. **非标传感器接入**：消息图片、终端日志、旧客户端等没有官方 API 的信息源。
4. **社交缓冲**：催队友、算账、约时间等高频微摩擦。

当时提出的五个冷门方向是：报销预审、实验成果到组会 PPT、培养方案/奖学金合规压测、公用仪器捡漏、组队“幽灵监工”。

## 2. 收敛：为什么选择“幽灵监工”

“幽灵监工”同时满足：

- 高频、真实、可演示；
- 能把多个校园 MCP 与个人 Agent 组合起来；
- 核心不是查询，而是**证据推理 + 异步调谐 + 沟通设计**；
- 比赛评审容易在 3 分钟内看懂痛点与闭环。

产品后来被重新命名为 **TeamPlane**，定位为“面向人机混合团队的声明式协作控制平面”，不再局限于“监工”。

## 3. 产品边界：我们做什么，不做什么

### 做

- Leader 与 Member 两端的 Web UI；
- 内置 Leader Copilot / Member Copilot，让没有个人 Agent 的同学也能用；
- 可选的 Agent Work API / MCP，让外部个人 Agent 接入同一控制平面；
- 项目 Manifest、任务 DAG、产物证据、风险、沟通、可逆重规划、交付包。

### 不做

- 不做所有成员的个人 Agent；
- 不做“给 Agent 最多上下文”的无限权限系统；
- 不做公开排名、在线时长统计、Commit 数考核；
- 不把组员当成可被自动替换、重启或迁移的 Subagent；
- 不让 LLM 直接改任务、换人或生成“完成百分比”。

## 4. K8s 类比及其边界

采用的部分：

| K8s | TeamPlane |
| --- | --- |
| Declarative API | ProjectManifest / Desired State |
| Reconciliation Loop | 定时或事件触发的 Agent 调谐循环 |
| Readiness Probe | 可审计中间产物与 evidence checks |
| Namespace / ConfigMap | 每个成员只拿到与任务相关的最小上下文 |
| Controller | 确定性状态机 + 有限职责的 Agent |
| GitOps 式可追溯 | 事件日志、证据版本、人工审批记录 |

明确拒绝的部分：

> **K8s 调度的是任务，不是人。**

人不能被 `kill`、重启、自动迁移。系统可以提出拆分、补位、缩范围，但必须经过成员确认和 Leader 批准。

## 5. 角色与信息架构

### Leader 端

四个核心界面：

1. 项目资料与目标；
2. 任务 DAG 与分工；
3. 风险与待决策事项；
4. 成果集成与下载。

Leader Copilot 是“参谋长”：给事实、影响、选项，不替 Leader 做人际判断。

### Member 端

只保留：我的任务、必要资料、交付要求、上传/关联产物、请求帮助。

Member Copilot 是“助教”：理解任务、定位资料、给出最小下一步、帮忙修格式；不做监工语气。

### 信息原则

- Agent 需要的是**最小充分上下文**，不是最大上下文。
- Leader 看健康度与决策选项；Member 看自己的任务与上下游契约。
- 成员能看到：哪些产物会被检查、哪些信息会同步给 Leader、为什么升级。

## 6. 内部 Agent 分工

最初列了七个角色，后来决定 MVP 合并为三个逻辑 Agent，架构保留边界：

1. **项目规划**：Project Compiler + Assignment Planner；
2. **产物审计**：Evidence Auditor + Contract Check；
3. **沟通与重规划**：Intervention + Replanner；
4. Delivery 作为独立服务/Agent，负责最终打包与可追溯报告。

确定性服务负责状态机、队列、权限、定时器、哈希、CI 和通知路由。**不要为了“多智能体”制造无意义的 Agent 间对话。**

## 7. 进度模型：证据状态而不是百分比

任务状态：

```text
proposed → assigned → evidence_received → accepted
                         ↓
                    needs_revision
assigned/evidence_received → blocked（成员主动确认）
```

证据状态：

```text
missing → received（已收到，未读）
        → reviewed（模型写了报告，等人看）
        → accepted / revise_requested（只有人能写）
```

没有 `passed` / `failed`：机器只能写报告，不能判定工作被完成。

关键原则：

> “没有检测到证据”只说明系统无法验证，不等于成员没有工作。

证据可以是代码、数据、草稿、决策记录、参考文献批注、实验日志或截图。不同任务必须定义自己可接受的证据类型。

## 8. 用户画像：任务匹配，不是个人评分

画像包含：

- 能力证据（自报 + 可选作品链接）；
- 可用时间与忙碌时段；
- 任务偏好与学习目标；
- 当前负载；
- 历史交付信号（是否形成有效产物，而不是在线时长）。

分工先满足硬约束（技能、档期、依赖、容量），再优化软目标（兴趣、成长、负载均衡）。输出必须包含推荐理由、不确定性与备选方案。

## 9. 沟通：产品成败的关键

透明干预阶梯：

1. Agent 私下提供技术帮助或降低首次交付门槛；
2. 与成员协商一个最小检查点；
3. 只有影响上下游或关键路径时，才向 Leader 升级；
4. Leader 收到的是事实、影响、已做动作和可选方案。

禁止公开点名、公开排名和人格化措辞。Member 必须能看到共享摘要，避免“秘密监控”。

## 10. 接口：Webhook 不等于 Agent 接口

- **Web UI** 调普通后端 API；
- **内置/外部 Agent** 调同一套 Agent Work API 或 MCP；
- **Webhook** 只推事件，不传全量上下文；
- 大文件放对象存储，接口只传 URI、哈希和版本。

Agent Work 核心工具：`get_my_tasks`、`pull_task_context`、`get_dependency_contract`、`submit_artifact_snapshot`、`request_assistance`。

## 11. 演示闭环

1. Leader 上传作业说明，编译 Manifest 与 DAG；
2. 基于画像提出分工，Leader 调整并批准；
3. 成员提交真实产物；
4. Agent 识别契约错误、占位符、阻塞与关键路径风险；
5. 先私域帮助，再给 Leader 风险摘要与可逆方案；
6. Leader 批准缩范围/拆分/支持，系统更新并打包交付。

## 12. 当前代码对应关系

| 讨论结论 | 代码位置 |
| --- | --- |
| Manifest / DAG | `app/agents/compiler.py`、`specs/project-manifest.schema.json` |
| 任务匹配画像 | `app/agents/planner.py` |
| 证据审计 | `app/services/evidence.py` |
| 调谐循环 | `app/services/reconciler.py`、`app/agents/graph.py` |
| 沟通政策 | `app/agents/intervention.py`、`app/agents/policy.py` |
| 可逆重规划 | `app/agents/replanner.py` |
| 交付包 | `app/services/delivery.py` |
| Agent Work / MCP | `app/api/agent_work.py`、`mcp_server/server.py` |
| 双端 UI | `app/static/` |
