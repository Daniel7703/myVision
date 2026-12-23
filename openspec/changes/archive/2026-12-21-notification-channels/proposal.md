# Proposal

## Why

本项目的对外通知只有 Web Push 与 MQTT，没有面向即时通讯平台的通道。DeepCamera 把 Signal、Matrix、LINE 做成带类型化凭据与统一动作的技能，便于把告警与 agent 对话接到用户实际使用的沟通渠道。

## What Changes

- 新增通知通道抽象：统一的动作集合（发送消息、发送文件、回复、反应）与类型化凭据配置，通道实现可插拔。
- 首批实现若干即时通讯通道，每条通道 MUST 声明所需凭据、平台要求与失败语义。
- 通道 MUST 支持按事件类型路由，并复用现有通知触发点；未配置通道时行为与现状一致。
- 凭据 MUST 遵循现有脱敏与日志规范，MUST NOT 出现在日志、事件或 API 响应中。
- 发送失败 MUST 可重试且 MUST NOT 阻塞检测与录像。

## Capabilities

### New Capabilities
- `notification-channels`: 定义通知通道的抽象、统一动作、类型化凭据、事件路由与失败重试行为。

### Modified Capabilities
- 无（现有通知触发点的需求不变）

## Impact

- 受影响代码：通知发送链路（`myVision/comms/` 邻近模块）、新增通道实现、设置界面。
- 受影响配置：新增通道配置段与凭据字段。
- 依赖：部分通道需要外部 CLI 或平台 SDK，需要明确安装方式与缺失时的降级行为。
- 风险：外部平台限流与封禁风险；凭据存储与脱敏必须与现有配置写流程一致。
