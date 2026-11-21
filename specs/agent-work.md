# TeamPlane Agent Work 协议 v0.1

## 目标

让每个成员的个人 Agent 能安全地参与协作，而不需要把全量项目数据交给它。原则是 **minimum sufficient context**。

## 两类通道

| 通道 | 方向 | 用途 |
| --- | --- | --- |
| Agent Work API / MCP | Agent → 控制平面 | 拉任务、查契约、提交产物、报告阻塞 |
| Webhook | 控制平面 → Agent | 管理员订阅的成员风险干预提醒 |

Webhook 只做通知，不携带全量隐私数据。本地演示使用 MCP 绑定身份拉取对应消息。

## 工具

whoami 用于确认会话身份。list_my_messages 可读取可见对话及提醒，ack_message 将本人的提醒设为已读。

### `get_my_tasks(project_id, member_id)`

返回该成员自己的任务、验收项、最近证据、可见披露。不返回其他人的风险或私聊。

### `pull_task_context(task_id)`

返回：

```json
{
  "task": {},
  "project": {},
  "member": {},
  "contracts": [],
  "upstream": [],
  "latest_evidence": {},
  "context_policy": "minimum-sufficient"
}
```

### `get_dependency_contract(task_id)`

只返回该任务相关的契约与上游产物摘要。

### `submit_artifact_snapshot(task_id, member_id, filename, content, kind, metadata)`

文本快照入口。大文件/二进制建议：

1. 上传对象存储；
2. 调接口时只传 `external_uri`、SHA-256、版本和类型。

### `request_assistance(task_id, member_id, summary, needs_help_with)`

成员主动确认阻塞。不得由 Agent 根据“很久没提交”自动调用并声称成员在偷懒。

## 事件类型

```text
manifest.compiled / manifest.approved
assignment.proposed / assignment.approved
task.assigned / task.status_changed / task.accepted / task.revision_requested
artifact.received / artifact.withdrawn
evidence.reported / audit.manual / audit.manual_queue / audit.projected / audit.failed
contract.changed / handoff.checked / handoff.withdrawn
dag.node_state_updated / dag.hook.propagated / dag.downstream_notified
dag.preview_proposed / dag.preview_approved
blocker.reported / blocker.updated
risk.detected / risk.resolved
milestone.at_risk
intervention.created
replan.proposed / replan.decided
workflow.completed / workflow.failed
```

## 安全边界

- 成员级短期 token，scope 限定 project + member；
- Leader token 可看全项目，但不能伪造成员提交；
- artifact 写入后不可修改，只能创建新版本；
- Agent 不能调用验收接口；
- 所有写操作带 idempotency key，重复提交返回同一版本或明确冲突；
- 服务端记录 `actor`（human/agent）与来源。

## 当前实现

`mcp_server/server.py` 通过 HTTP 调用后端；`app/api/agent_work.py` 暴露工具描述。比赛版是单机可信环境，没有真实 token，生产化前必须补上。
