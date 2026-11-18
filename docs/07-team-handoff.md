# 团队交接与并行开发

这个骨架的目标是让其他成员可以**按接口并行**，而不是所有人都改同一批文件。

## 接口冻结区

修改以下内容时，必须同步更新 schema、测试和文档：

| 接口 | 文件 | 约束 |
| --- | --- | --- |
| `ProjectManifest` | `app/models.py` + `specs/project-manifest.schema.json` | 字段/默认值/枚举必须一致 |
| `EvidenceCheck` | `app/models.py` + `specs/artifact-evidence.schema.json` | `status` 只能是 pass/fail/unknown |
| `Repository` | `app/repository.py` | 路由与 Agent 只通过它访问数据库 |
| `WorkflowState` | `app/agents/graph.py` | 节点新增字段必须可选 |
| Agent Work tools | `app/api/agent_work.py` + `specs/agent-work.md` | 外部 Agent 兼容性 |
| 沟通政策 | `app/agents/policy.py` | 禁止词与渠道白名单不可随意放宽 |

## 可并行模块

### A. 认证与权限（后端）

- 校园 SSO / OAuth；
- 项目成员 token；
- 成员只能访问自己的 workspace；
- Leader 才能批准 Manifest、验收、重规划。

验收：新增权限测试；未授权请求返回 403；不破坏现有 demo。

### B. 连接器（集成）

实现统一接口：

```python
class ArtifactSource(Protocol):
    def poll(self, binding: dict) -> list[ArtifactSnapshot]: ...
```

首批连接器：GitHub 分支、飞书/腾讯文档链接、Canvas 文件。连接器只负责“产生新版本”，审计仍走 `ArtifactService`。

### C. 前端工程化（前端）

- 把 `app/static/` 迁移到 React/Vue；
- 保留 Leader/Member 两种视图和所有交互；
- 新增 DAG 连线、证据 diff、成员申诉；
- 不要增加公开排名或“在线状态”。

### D. 审计与评测（算法）

- 扩充确定性检查：代码可运行、测试结果、PDF 页码引用；
- 建立 20-50 个标注样例，评估误报/漏报；
- 将模型检查限制在 `qualitative`，不覆盖 deterministic fail；
- 记录每次检查的版本，便于回归。

### E. 沟通与可用性（产品/研究）

- 5 组真实课程小组的可用性测试；
- 记录“被监视感”和“是否愿意继续使用”；
- 校准升级阈值；
- 设计成员申诉与人工复核流程。

### F. 部署与运维（基础设施）

- Postgres + S3/OSS；
- Webhook/队列；
- 日志与审计留存；
- Docker/CI 已完成基础版。

## 开发约定

1. 每个 PR 只改一个模块，附带测试。
2. 新增 Agent 必须说明：输入、输出、是否可降级、失败时如何回滚。
3. 不允许模型直接写 `owner_id`、`status=accepted` 或删除证据。
4. 沟通文案必须通过 `assert_safe_message`。
5. 新增状态必须同时更新状态机文档和 UI 标签。
6. 演示数据可以“有问题”，但不能伪造成功结论。

## 本地检查

```bash
pytest
ruff check app mcp_server tests --select F,E9,I
node --check app/static/app.js
```

## 下一步建议

先冻结 `ProjectManifest` 与 `Artifact/Evidence` 两份 schema，再开始连接器和前端重构。否则每个模块都会各自发明字段，最后无法合并。
