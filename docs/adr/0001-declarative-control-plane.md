# ADR 0001：采用声明式控制平面，而不是全能聊天 Agent

- 状态：Accepted
- 日期：2026-03-18

## 背景

校园已有大量 MCP，继续做“自然语言查询 UI”缺乏差异化。团队协作的痛点是状态不可信、风险发现晚、沟通成本高。

## 决策

采用类似 K8s 的声明式控制平面：

1. Leader 批准 `ProjectManifest` 作为 Desired State；
2. 成员提交产物形成 Actual State；
3. Reconciler 持续比较两者，产出 evidence、risk、intervention；
4. Agent 只生成建议与文案，状态变更由确定性服务和人工审批完成；
5. 人类不是 Pod，任何换人/转交都需要确认。

## 后果

正面：

- 可测试、可解释、可降级；
- 能与外部 Agent 通过稳定协议集成；
- 避免把 LLM 的不确定性扩散到权限和人事决策。

负面：

- 需要维护 Manifest 与证据 schema；
- 首版交互比“聊天框”复杂；
- 需要设计好成员透明与申诉机制。
