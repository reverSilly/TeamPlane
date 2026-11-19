# TeamPlane Agent Work 协议 v0.2

## 目标

让每个成员的个人 Agent 能安全地参与协作，而不需要把全量项目数据交给它。原则是 **minimum sufficient context**。

## 两类通道

| 通道 | 方向 | 用途 |
| --- | --- | --- |
| Agent Work API / MCP | Agent → 控制平面 | 拉任务、拉消息、查契约、提交产物、声明阻塞 |
| Webhook / 可扩展 Channel | 控制平面 → Agent | 任务变更、契约变化、审读结果、私域消息通知 |

Webhook 只做通知，不携带全量隐私数据。Agent 收到事件后，用成员 token 调用 MCP 工具拉取正文。

## 工具

### `whoami()`

返回当前 MCP 会话绑定的 `project_id`、`member_id` 与是否启用了会话级范围锁定（`TEAMPLANE_MEMBER_ID`）。

### `get_my_tasks(project_id, member_id)`

返回该成员自己的任务、验收项、最近证据、可见披露。不返回其他人的风险或私聊。当会话绑定了 `TEAMPLANE_MEMBER_ID` 时，跨成员查询会被拒绝。

### `list_my_messages(project_id, member_id, unread_only=True)`

拉取该成员可见的私域帮助消息与透明披露摘要。

### `ack_message(intervention_id, member_id, note="")`

个人 Agent 转达或协助处理后标记消息已读。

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

### `submit_artifact_snapshot(task_id, filename, content, member_id, kind, metadata)`

文本快照入口。

### `submit_artifact_uri(task_id, filename, external_uri, member_id, kind, metadata)`

大文件/二进制入口：先上传对象存储，调接口时只传 `external_uri`、版本和类型。

### `declare_blocker(task_id, summary, member_id, needs_help_with)`

成员主动声明阻塞（保留 `request_assistance` 作为兼容别名）。不得由 Agent 根据“很久没提交”自动调用并声称成员在偷懒。

## 事件类型

```text
task.assigned
artifact.received
evidence.reported
task.accepted
task.revision_requested
risk.detected / risk.resolved
replan.proposed / replan.decided
intervention.created / intervention.acknowledged
```

## 安全边界

- 通过 `TEAMPLANE_MEMBER_ID` / `TEAMPLANE_PROJECT_ID` 绑定会话身份；生产版升级为成员级短期 token；
- Leader token 可看全项目，但不能伪造成员提交；
- artifact 写入后不可修改，只能创建新版本；
- Agent 不能调用验收接口（`POST /api/tasks/{id}/review`）；
- 所有写操作带 idempotency key，重复提交返回同一版本或明确冲突；
- 服务端记录 `actor`（human/agent）与来源。
