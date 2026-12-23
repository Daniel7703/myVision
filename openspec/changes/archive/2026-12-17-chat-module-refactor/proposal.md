# Proposal

## Why

`myVision/api/chat.py` 已增长到数千行，同时承担路由、鉴权、附件接口、会话管理、模型调用、工具实现、流式响应与持久化；前端 `web/src/pages/Chat.tsx` 也集中了上传队列、会话状态、流式渲染、事件附件和多个视图逻辑。模块边界不清导致修复（例如附件绑定、实时语音同步、错误处理）需要跨大文件修改，审查和测试成本高，容易出现回归。

## What Changes

- 拆分后端聊天模块为清晰的领域/服务边界：路由层、会话与消息服务、附件服务、流式编排、工具实现注册与持久化访问，保持现有 API 路径和响应兼容。
- 拆分前端 Chat 页面为状态 hook、附件管理、消息渲染、流式请求与弹窗/视图组件，统一错误与加载状态管理。
- 保持工具注册、审批流程、多模态消息、附件和所有现有行为不变，补充重构前后的契约测试。
- 明确各模块职责与依赖方向，避免循环依赖和大范围耦合。

## Capabilities

### New Capabilities

- `chat-module-boundaries`: 定义智能体聊天前后端模块职责边界、公共契约与可维护性约束，确保内部重构不改变外部行为。

## Impact

- 后端：`myVision/api/chat.py` 拆分为 `myVision/chat/` 或 `myVision/api/chat/` 子模块，工具实现/附件/流式处理分离。
- 前端：`web/src/pages/Chat.tsx` 拆分为 hooks 与组件，`web/src/components/chat/`、`web/src/api/chat.ts` 相关类型整理。
- 测试：现有后端聊天/附件/工具测试与前端 E2E 需全部保持通过，新增模块级单测。
