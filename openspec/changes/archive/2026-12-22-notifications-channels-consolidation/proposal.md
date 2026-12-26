# Proposal

## Why

设置里"通知"页面既要放通知设置、Web Push 与按摄像头的开关，又塞进渠道状态和完整配置，页面过长且渠道入口不直观。渠道种类目前是自由文本、凭据是自由键值，管理员必须事先知道每种渠道需要哪些参数。同时渠道只能单向发送，收到消息后无法在渠道里直接指挥对话智能体。在"通知"上方提供独立的管理员专用"渠道"页，把渠道状态与配置移过去，把渠道选择下沉到每个摄像头，并把入站指令接到对话智能体，可以让通知和渠道各自清晰、操作路径明确。

## What Changes

- 在左侧设置菜单的"通知"上方新增管理员专用的"渠道"页面：通知页面只保留通知设置、Web Push 设置与全局设置；通知设置只保留全局启用开关与邮箱，摄像头级启用开关继续从"摄像头设置 → 通知 → 开启通知"读取与修改，通知页的改动只写全局开关。
- "全局设置"里每个摄像头一行新增"通知渠道"多选列：可选项为 Web Push、各已配置渠道实例与"全选"，默认全选；被停用或不可用的渠道显示为不可选并给出原因。新增按摄像头的渠道选择配置（`cameras.<name>.notifications.channels`，未设置表示全部），实际投递为摄像头选择与路由的交集。
- "通知通道"改名为"渠道"，渠道页面（状态表、渠道列表、路由、入站）仅管理员可见，且不显示"渠道种类"能力区域与摄像头配置覆盖徽标；非管理员看不到"渠道"入口，直接访问会被重定向。
- 新增渠道时先选择种类（Telegram、Discord、signed_webhook），系统按种类套用模板：自动填入该种类的参数与默认值，需要用户填写的凭据字段标注为必填；未注册的种类与缺失运行时组件的种类不可选。
- 路由位于渠道页面的"高级设置"下。
- "设备专用设置"改名为"Web Push 设置"，"发送测试通知"改名为"发送测试"并右移留出空间。
- 渠道新增入站能力（首批仅 Telegram）：白名单内的发送者可以在渠道里直接给对话智能体发指令，智能体以完全权限运行，写工具在渠道内用 `/approve <序号>`、`/reject <序号>` 确认，渠道把智能体的回复发回同一会话。
- 非 BREAKING：现有 YAML 键、`/notification_channels/*` 与 `/notifications/*` 的路径保持不变；新增配置键均为可选，未配置时行为与现状一致。

## Capabilities

### New Capabilities

- `notifications-settings`: 通知页与渠道页的拆分行为，包括菜单入口顺序与管理员可见性、全局开关与摄像头级开关的边界、每个摄像头的通知渠道选择、渠道添加时的种类模板、路由位于高级设置、Web Push 设置卡片与命名、每页独立保存入口。
- `channel-inbound-commands`: 渠道接收远程指令并驱动对话智能体的行为，包括来源白名单、指令转发与权限、写工具在渠道内确认、回复与错误回传、入站与出站的隔离。

### Modified Capabilities

- `notification-channels`: 种类声明增加入站支持与模板默认值；路由增加按摄像头的渠道选择这一层；每通道状态增加入站信息；入站配置仅对声明支持的种类开放。

## Impact

- 后端：`myVision/config/camera/notification.py`（摄像头级渠道选择）、`myVision/config/notification_channels.py`（入站配置、模板默认值、按摄像头选择的校验）、`myVision/notification_channels/{kinds,registry,manager,service}.py` 与新增的 `myVision/notification_channels/inbound.py`、`myVision/comms/webpush.py`（按摄像头选择过滤 Web Push）、`myVision/api/notification_channels.py`（状态里的入站块）。
- 前端：新增 `web/src/views/settings/ChannelsSettingsView.tsx`、简化 `web/src/views/settings/NotificationsSettingsView.tsx` 并删除 `NotificationChannelsView.tsx`；`web/src/pages/Settings.tsx`、`web/src/types/settings.ts`、`web/src/components/config-form/section-configs/{notifications,notification_channels}.ts`、`web/src/components/config-form/sectionExtras/NotificationsSettingsExtras.tsx`、新的种类与凭据模板自定义字段、`web/src/components/config-form/sections/{BaseSection,ConfigSectionTemplate}.tsx`（隐藏分段保存按钮）。
- 文案：`web/public/locales/{en,zh-CN}/views/settings.json`、`web/public/locales/en/config/{global,cameras}.json`（由 `python3 generate_config_translations.py` 重新生成）、`web/public/locales/zh-CN/config/*.json`（手工维护）。
- 文档：`docs/docs/configuration/notifications.md`、`docs/docs/configuration/notification_channels.md`。
- 测试：`myVision/test/test_notification_channel_*.py`、新增 `myVision/test/test_notification_channel_inbound.py`、`myVision/test/http_api/test_http_notification_channels.py`、前端 E2E（`web/e2e/specs/settings/`）。
- 运行时：入站接收线程随渠道服务启动；配置变更仍需重启；不新增 HTTP 端点。
