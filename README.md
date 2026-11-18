# TeamPlane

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
| LLM 直接改任务和换人 | LLM 只生成建议；状态变更由确定性服务和人工审批完成 |

## 当前实现

- FastAPI + SQLite 的可运行控制平面；
- LangGraph 编排的六节点 Agentic Workflow；
- 七个明确职责的 Agent/服务角色（部分在 MVP 中合并）；
- Leader / Member 双视角 Web UI；
- 项目、任务 DAG、成员画像、产物、证据、风险、干预、重规划、交付包；
- 无 API Key 时降级为「已收到但未读」，不假装通过（见 [ADR 0003](docs/adr/0003-model-reports-human-decides.md)）；
- 内置 MCP Server 雏形，可被个人 Agent / OpenClaw 调用；
- 一份带“契约字段不一致、成员确认阻塞、工作量超载”的演示数据。

## Quickstart

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

uvicorn app.main:app --reload --port 8000
```

打开 <http://127.0.0.1:8000>。首次启动会加载演示项目“城市骑行数据分析”。

点击 **运行 Agent 调谐**，可以看到：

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

MCP 暴露 `get_my_tasks`、`pull_task_context`、`get_dependency_contract`、`submit_artifact_snapshot`、`request_assistance` 五个工具。详细边界见 [Agent Work 协议](specs/agent-work.md)。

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
  agents/       编译器、分工、审计、干预、重规划、LangGraph
  services/     确定性状态、证据、仪表盘、交付、Copilot
  api/          项目、任务、成员、Agent Work 路由
  static/       Leader / Member Web UI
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
- [原始讨论稿](docs/original-brainstorm.md)

## 这个骨架刻意没做什么

- 没有生产级认证、租户隔离和对象存储签名上传；
- 没有真实 Canvas / 飞书 / GitHub 连接器，只留了统一产物入口；
- 没有自动执行“换人”，因为那会把人类错误地当成可重启的 Pod；
- 没有把 LLM 输出当作事实：模型只能写报告和建议，`accepted` 只能由人写入。

这些是接下来最适合分给其他成员并行推进的模块。

## License

MIT
