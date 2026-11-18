# 系统架构

## 总览

```text
┌──────────────────────────── Web ────────────────────────────┐
│ Leader UI + Leader Copilot      Member UI + Member Copilot   │
└───────────────────────────┬─────────────────────────────────┘
                            │ REST
┌───────────────────────────▼─────────────────────────────────┐
│                     Team Control Plane                       │
│                                                              │
│  Project Manifest ── Task DAG ── Evidence ── Risk ── Events │
│        │                │           │          │             │
│  Project Compiler   Reconciler   Auditor   Intervention      │
│                         │                       │            │
│                    Replan proposals         Delivery         │
└───────────────────────────┬─────────────────────────────────┘
                            │ Agent Work API / MCP + webhooks
              ┌─────────────┴─────────────┐
              │                           │
     External Member Agent       External Leader Agent
```

## 分层

### 1. Interaction layer

- `app/static/`：无构建依赖的双视角 Web UI；
- REST API：UI 与自动化共用；
- MCP：外部 Agent 的适配层。

### 2. Control plane

- `projects`：期望状态、Manifest、审批时间；
- `tasks`：DAG、负责人、验收项、截止与证据检查点；
- `artifacts`：版本、哈希、URI/本地路径；
- `evidence_records`：检查结果、置信度；
- `risks`：事实、影响、选项；
- `interventions`：受众、渠道、阶梯级别、披露摘要；
- `replan_proposals`：可逆变更，不自动执行；
- `events` / `agent_runs`：完整审计轨迹。

### 3. Agent layer

LangGraph 编排调谐循环，节点调用职责单一的 Agent 服务。模型是可选增强项，失败时自动降级为规则。

### 4. Storage

MVP 使用 SQLite 与本地文件系统。接口已隔离在 `Repository` 和 `ArtifactService`，后续可替换：

- SQLite → Postgres；
- 本地文件 → S3/OSS + 签名 URL；
- 进程内定时 → 队列 / Cron / Webhook。

## 为什么 Agent 不直接改数据库

1. **可测试**：规则、状态机、DAG 校验不依赖模型。
2. **可解释**：每条状态变化都有 event 和 evidence。
3. **可控制**：模型只能产出结构化建议，不能越权换人。
4. **可降级**：无 API Key 也能完整演示。

## 数据模型

```text
Project 1 ── n Member
Project 1 ── n Task
Task    1 ── n Artifact ── 1 EvidenceRecord
Task    1 ── n Risk ── n Intervention
Risk    1 ── 0..1 ReplanProposal
Project 1 ── n Event
```

Manifest 中的 `manifest_key` 维持人类可读的任务标识（T1/T2），数据库任务 ID 独立，避免跨项目冲突。

## 状态机

### Project

```text
draft → manifest_ready → active ⇄ at_risk → delivering → complete
```

### Task

```text
proposed → assigned → evidence_received → accepted
                         ↓
                    needs_revision
任何未完成状态 + 成员确认 → blocked
```

`at_risk` 是项目级别汇总，不是任务状态；任务风险由 `risks` 表表达。

## 角色与权限（目标态）

| 能力 | Leader | Member | External Agent | Copilot |
| --- | --- | --- | --- | --- |
| 编辑 Manifest | ✓ | — | 建议 | 建议 |
| 批准分工 | ✓ | 确认自己的部分 | — | — |
| 读取全项目证据 | ✓ | 仅自己 + 必要上游 | 仅被授权范围 | 同所属人 |
| 提交产物 | — | 自己的任务 | 代表所属成员 | 代表所属成员 |
| 验收 | ✓ | — | — | — |
| 发起换人 | 提议 | 同意/拒绝 | — | 只能建议 |

当前 MVP 未实现认证，所有接口默认本机可信环境。生产化时应引入 OAuth/校园 SSO、成员 token 与租户隔离。

## 可靠性与失败处理

- Agent 运行失败写入 `agent_runs.status=failed` 与 event，不破坏已有状态；
- 审计结论使用 `unknown`，避免把不可读产物误判为失败；
- 风险有去重键 `(project, task, kind)`，调谐循环幂等；
- 重规划是独立提案，不会自动修改负责人；
- 每个 artifact 有 SHA-256 和版本号，可追溯审计的是哪一版。

## 未来演进

1. **连接器**：Canvas、GitHub、飞书文档统一抽象为 `ArtifactSource`。
2. **队列化**：文件变更、Webhook、Cron 都投递到同一个 reconciliation queue。
3. **策略引擎**：把沟通和权限规则外置为可配置 policy。
4. **证据包**：支持截图 OCR、PDF 页码引用、代码测试结果。
5. **多租户**：项目级 namespace 与成员级 capability token。
