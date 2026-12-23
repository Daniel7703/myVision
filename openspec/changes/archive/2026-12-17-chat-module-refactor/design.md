# Design

## Context

`myVision/api/chat.py` 和 `web/src/pages/Chat.tsx` 在大规模功能迭代后成为集中式大文件，包含多个领域与协议逻辑。此前附件上传、harness 多模态、工具帧队列、错误处理和 UI 状态修复都需要在巨大文件中定位与修改。重构的主要目标是为后续变更提供清晰边界，而不是改变行为。

## Goals / Non-Goals

**Goals:**

- 将后端聊天代码拆分为可独立测试的服务与路由模块。
- 将前端 Chat 页面拆分为 hooks 与展示组件，明确状态所有权。
- 保持 API、流式协议、UI 行为和测试完全兼容。

**Non-Goals:**

- 不重写聊天 UI 设计或交互流程。
- 不替换现有 ZMQ/MQTT/WebSocket 通信机制。
- 不在本次重构中新增聊天功能或改变模型配置。

## Decisions

1. 后端按职责建立子包：路由与请求响应、会话存储服务、附件服务、流式编排、工具调度与工具实现；共享类型放入独立 schema/模块，禁止路由直接操作底层存储细节。
2. 前端提取 `useChatAttachments`、`useChatStream`、`useChatConversation` 等 hooks 与 `ChatMessageList`/`ChatDialog` 组件，保持现有 props 和 store 兼容。
3. 采用小步迁移策略：先提取纯函数/服务，再迁移路由与视图，每一步运行现有测试；通过兼容导出减少一次性大改风险。
4. 增加模块边界测试，例如禁止路由导入工具实现细节、检查关键契约响应快照。

## Risks / Trade-offs

- 大规模移动代码容易产生隐藏行为差异，需要严格基于测试和小步提交。
- 导入循环与启动顺序可能影响 FastAPI 路由注册，需要显式注册流程。
- 前端拆分可能影响状态刷新/HMR/持久化，需要 E2E 验证附件发送与恢复。
- 文件移动会造成 git diff 噪声，分阶段评审可降低风险。

## Migration Plan

1. 盘点 chat.py 与 Chat.tsx 的函数/职责并建立测试基线。
2. 先提取无状态工具函数与类型，再提取服务/hooks，保持导出兼容。
3. 运行后端完整聊天测试、前端 tsc/lint/E2E，清理旧代码。
4. 在文档中记录新模块职责与扩展指南。
