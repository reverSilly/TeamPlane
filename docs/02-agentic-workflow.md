# Agentic Workflow

> **2026-11-19 修订（v0.2）**：本文件下半部分描述的「确定性检查优先」实现已被
> [ADR 0003](adr/0003-model-reports-human-decides.md) 取代。当前实现是：
>
> ```text
> observe        ─ 拉取事实快照（任务、产物、时间、负载），不做判断
> read_artifacts ─ 模型读产物，写报告 + 逐条意见 + recommendation
> survey         ─ 模型巡检全量快照，产出风险；成员自报的阻塞单独作为事实
> intervene      ─ 模型决定要不要升级给 Leader，再写该说的话
> propose_replan ─ 模型按「代价从小到大」提可逆动作
> finalize       ─ 记录
> ```
>
> 状态语义：`received`（收到）→ `reviewed`（读过）→ `accepted` / `revise_requested`（人决定）。
> 不再有 `passed` / `failed`。以下内容保留作为设计推演记录，不再是实现说明。


## 设计立场

TeamPlane 使用 LangGraph 是为了**显式表达控制循环**，不是为了堆叠 Agent 数量。节点之间传递结构化状态；模型输出只作为检查或文案增强，不直接写入最终状态。

```text
START
  │
  ▼
observe ──────── 读取项目、任务、计数、最近产物
  │
  ▼
audit_artifacts ─ 对新版本产物做确定性检查 + 可选语义检查
  │
  ▼
detect_risks ─── 过期、无证据、审计失败、上游阻塞、负载超限
  │
  ▼
intervene ────── 私域帮助 / 透明升级 / 无公开点名
  │
  ▼
propose_replan ─ 缩范围、拆分、支持、经确认转交
  │
  ▼
finalize ─────── 记录事件、更新计数、结束 run
  │
  ▼
END
```

代码：`app/agents/graph.py`。

## 节点契约

| 节点 | 输入 | 输出 | 是否用模型 |
| --- | --- | --- | --- |
| observe | project_id | 项目状态、任务快照、计数 | 否 |
| audit_artifacts | 最新 artifact | evidence records | 可选（定性 Rubric） |
| detect_risks | tasks + evidence + deadlines | open risks | 否 |
| intervene | risks + history + owner | interventions | 可选（改写文案） |
| propose_replan | high/critical risks | replan proposals | 否（当前版本规则） |
| finalize | 全状态 | event + run summary | 否 |

## 为什么不是一个大 Agent

- 每个节点的输入输出可单测；
- 风险判定与文案生成解耦；
- 任意外部模型失败时仍能完成闭环；
- 以后可将某个节点替换成专用模型或人工审核，不影响其他节点。

## 产物审计

### 确定性检查

1. **存在性**：是否收到文件/URI；
2. **可读性**：内容是否为空、过短；
3. **占位符**：`TODO`、`TBD`、`待补充`、`lorem ipsum` 等；
4. **重复度**：有效行重复率过高，识别模板化填充；
5. **契约**：JSON 是否合法，必需字段是否完整；
6. **上游一致性**：通过 contract 的 producer/consumer 关系检查字段。

### 模型检查

仅在配置 LLM 时运行，输出：

```json
{ "status": "pass|fail|unknown", "message": "引用具体内容" }
```

模型不能覆盖确定性 `fail`。证据状态规则：

```text
任一 fail              → failed
无 fail 但有 unknown    → needs_review
全部 pass              → passed
```

### 为什么保留 unknown

外部链接可能无权限、二进制可能无法解析、设计稿可能需要人看。把 `unknown` 当作失败会制造错误结论。

## 风险模型

| kind | 触发 | 级别 |
| --- | --- | --- |
| no_evidence | 过检查点仍无可审计产物 | high |
| evidence_failed | 最新证据 failed | high / watch |
| overdue | 任务截止已过且未验收 | critical |
| blocked | 成员主动报告阻塞 | high |
| upstream_block | 依赖未验收且下游 72h 内要交 | watch |
| workload | 未完成预估工作量 > 可用时间 1.15 倍 | watch |

风险摘要明确写“证据不足，不等同于没有工作”。

## 沟通决策

`InterventionAgent` 先查该风险的历史：

- 没有成员私信 → 生成第 1 级私域帮助；
- 风险 critical 或 high 且有下游 → 同时生成 Leader 摘要；
- 已有 Leader 摘要 → 不重复骚扰；
- 永远不生成群聊公开提醒。

详细政策见 [沟通与透明政策](04-communication-policy.md)。

## 重规划

只对 high/critical 风险生成，且同一风险只保留一个最新方案。动作类型：

- `reduce_scope`：保留核心验收路径；
- `split_task`：拆出 2 小时内可完成的最小包；
- `add_support`：由 Agent 提供脚手架/Mock；
- `offer_reassignment`：列出候选人，但必须双方确认；
- `renegotiate_checkpoint`：把“完成百分比”改成可验证产物。

接受方案只标记风险为 `deferred`，不会自动改负责人。

## 事件与可追溯

每个关键动作写入 `events`：

```text
manifest.compiled
manifest.approved
assignment.proposed / approved
artifact.received
evidence.reported
audit.projected / audit.failed
dag.hook.propagated / dag.downstream_notified
risk.detected / resolved
intervention.created
replan.proposed / decided
task.accepted
workflow.completed / failed
```

UI 的“Agent 活动”直接消费这些事件，不靠模型编故事。

## 触发方式（目标态）

当前实现由 UI/API 手动触发。生产版应支持：

1. `artifact.received` Webhook；
2. 每晚 Cron 全量调谐；
3. DDL 前 48/24/6 小时风险扫描；
4. 上游产物更新后只调谐受影响子图；
5. 成员请求帮助时即时触发。

无论触发源是什么，都进入同一个 `ReconcileWorkflow.run()`。
