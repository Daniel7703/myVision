# Tasks

## 1. 后端：按摄像头的渠道选择

- [x] 1.1 在 `myVision/config/camera/notification.py` 增加 `channels: list[str] | None`（带 title 与 description），并在 `myVision/config/notification_channels.py` 的 `validate_notification_channels` 里校验摄像头选择：未知渠道名拒绝并给出可读原因，`web_push` 作为保留名。验证：`python3 -u -m unittest myVision.test.test_notification_channel_config` 通过，新增用例覆盖未知渠道名被拒绝、未设置时保持为未设置。
- [x] 1.2 在 `myVision/notification_channels/manager.py` 按摄像头选择过滤路由结果（没有摄像头上下文的测试通知不过滤），在 `myVision/comms/webpush.py` 的 `publish` 里跳过排除了 `web_push` 的摄像头。验证：`python3 -u -m unittest myVision.test.test_notification_channel_manager myVision.test.test_notification_channel_gating` 通过，新增用例覆盖"选择与路由的交集"、"排除 Web Push 后不推送"、"测试通知不受影响"。

## 2. 后端：种类声明、模板与入站配置

- [x] 2.1 在 `myVision/notification_channels/registry.py` 给 `CredentialField` 增加可选默认值，给 `ChannelKind` 增加投递参数默认值与"是否支持入站"声明，并在 `as_dict` 暴露；在 `myVision/notification_channels/kinds.py` 为 Telegram、Discord、signed_webhook 填好模板（仅 Telegram 声明支持入站）。验证：`python3 -u -m unittest myVision.test.test_notification_channel_registry myVision.test.test_notification_channel_contract` 通过，种类接口返回模板默认值与入站标记。
- [x] 2.2 在 `myVision/config/notification_channels.py` 增加入站配置块（是否启用、发送者白名单）与校验：仅声明支持的种类可启用，启用时必须有非空白名单与该种类的必填凭据，配置里不含凭据明文。验证：`python3 -u -m unittest myVision.test.test_notification_channel_config` 通过，新增用例覆盖不支持的种类被拒绝、白名单为空被拒绝、缺少必填凭据被拒绝。
- [x] 2.3 每通道状态增加入站块（是否启用、是否运行、最近一次可读错误），保持仅管理员可见。验证：`python3 -u -m unittest myVision.test.http_api.test_http_notification_channels` 通过，非管理员仍被拒绝且看不到入站状态。

## 3. 后端：Telegram 入站接收与智能体驱动

- [x] 3.1 新增 `myVision/notification_channels/inbound.py`：每个启用入站的 Telegram 渠道一个守护线程，随渠道服务启动与停止；`getUpdates` 长轮询（offset 为上一条 id 加一、复用无重定向会话并放宽读超时、失败有界退避），只处理"发送者在白名单且会话 id 等于渠道绑定会话"的文本消息，其余静默忽略，日志不含凭据与正文。验证：新增 `myVision/test/test_notification_channel_inbound.py` 覆盖白名单、会话过滤、非文本消息、offset 推进、失败退避，`python3 -u -m unittest myVision.test.test_notification_channel_inbound` 通过。
- [x] 3.2 指令转发：在 FastAPI lifespan 记录事件循环；接收线程构造合成 `StarletteRequest`（`remote-user: channel:<name>`、`remote-role: admin`）并用 `asyncio.run_coroutine_threadsafe` 调用 `myVision.api.chat.chat_completion`，摄像头范围为已启用摄像头、权限模式为完全权限；每个（渠道, 会话）一个确定性 id 的持久会话，归属服务身份，不出现在 Web 聊天列表，其他用户不能读取、续接或删除。验证：新增用例覆盖合成请求的身份与摄像头范围、会话复用、`/new` 新建会话、同一会话并发被拒绝，`python3 -u -m unittest myVision.test.test_notification_channel_inbound` 通过。
- [x] 3.3 写工具在渠道内确认：列出待审批调用的工具名与序号，按会话保存"序号到调用 id"映射，`/approve <序号>` 与 `/reject <序号>` 用审批决策恢复同一次运行，无效或过期序号回复可读原因，待审批期间收到新的文本指令时按新消息处理并放弃待审批调用。验证：新增用例覆盖批准、拒绝、无效序号、新指令放弃待审批，`python3 -u -m unittest myVision.test.test_notification_channel_inbound` 通过。
- [x] 3.4 回复与错误回传：用渠道自身的出站路径把回复发回同一会话（来源标记为入站），超过 Telegram 单条消息长度限制时分段，失败只回可读原因且不含凭据、URL 或平台原始错误；接收异常不影响出站投递、检测与录像。验证：新增用例覆盖分段、失败文案与出站不受影响，`python3 -u -m unittest myVision.test.test_notification_channel_inbound myVision.test.test_notification_channel_manager` 通过。

## 4. 前端：通知与渠道分页面及保存入口

- [x] 4.1 新增 `web/src/views/settings/ChannelsSettingsView.tsx`（采用与其他设置页一致的页面标题与说明、状态卡片与渠道实例配置分段布局，包含渠道状态表与 `notification_channels` 分段，隐藏"渠道种类"区域与摄像头配置覆盖徽标，只请求状态并做管理员门控），简化 `web/src/views/settings/NotificationsSettingsView.tsx` 为只渲染通知分段与附加区，删除 `web/src/views/settings/NotificationChannelsView.tsx`，在 `web/src/pages/Settings.tsx` 更新 `SECTION_VIEWS` 与 `GLOBAL_SECTION_MAPPING`（`notification_channels` 映射到"渠道"），在 `web/src/types/settings.ts` 的"通知"分组上方增加管理员专用的"渠道"菜单项并同步 en/zh-CN 菜单文案。验证：`grep -rn "NotificationChannelsView" web/src` 无结果；`cd web && npx tsc --noEmit` 通过。
- [x] 4.2 给 `ConfigSection` 与 `ConfigSectionTemplate` 增加可选的 `showSaveButton`（默认 `true`），通知页与渠道页分别对各自分段传 `false`，每页只保留"保存全部 / 撤销全部"；`showSaveAllButtons` 对 `notifications` 与 `channels` 页面生效。验证：更新 `web/e2e/specs/settings/notifications-consolidated.spec.ts` 覆盖菜单"渠道"位于"通知"上方、管理员在通知页看不到渠道内容、管理员在渠道页看到渠道状态与配置、非管理员看不到渠道入口且直接访问被重定向、每页只有一个保存入口，`cd web && npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/notifications-consolidated.spec.ts` 通过。
- [x] 4.3 通知设置卡片去掉按摄像头的选择开关，只保留全局启用开关与邮箱且只写全局通知配置；全局设置卡片只读各摄像头的生效状态用于显示。验证：E2E 断言保存请求只包含全局 `notifications` 段；`node --experimental-strip-types --test e2e/unit/*.test.ts` 通过（如新增纯函数）。

## 5. 前端：按摄像头的通知渠道选择列

- [x] 5.1 全局设置卡片为每个摄像头一行新增"通知渠道"多选列，以胶囊样式的选择器显示当前选择摘要（全部渠道、已选渠道名称或未选择渠道），点击后弹出面板提供 Web Push、各已配置渠道与全选（缺省全选；停用或不可用渠道不可选并给出原因；已保存的停用渠道保留并标记），通过 `formContext.onPendingDataChange("notifications", camera, 完整摄像头段)` 写入，待保存数据不含服务端计算的 `enabled_in_config`，"全选"删除该键。验证：新增 `web/e2e/specs/settings/notifications-channel-selection.spec.ts` 覆盖选择器摘要与弹出面板交互，`web/e2e/unit/notifications-channel-selection.test.ts` 覆盖完整段写入与全选删除键，`cd web && node --experimental-strip-types --test e2e/unit/*.test.ts` 通过。
- [x] 5.2 在 `web/src/components/config-form/section-configs/notifications.ts` 隐藏 `channels` 字段（全局与摄像头），并补齐 E2E。验证：新增 `web/e2e/specs/settings/notifications-channel-selection.spec.ts` 覆盖多选保存、停用渠道不可选、已保存的停用渠道保留并标记、只写入发生变化的摄像头，`npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/notifications-channel-selection.spec.ts` 通过。

## 6. 前端：种类模板字段与路由进高级设置

- [x] 6.1 新增种类与凭据模板自定义字段（种类下拉来自 `GET /notification_channels/kinds`，凭据字段按声明渲染类型、必填标注与掩码输入，切换种类时套用模板并清空未声明的凭据键），在 `web/src/components/config-form/section-configs/notification_channels.ts` 挂载到 `kind` 与 `credentials`。验证：新增 `web/e2e/specs/settings/notification-channels-kinds.spec.ts` 覆盖自动套用模板、必填标注、掩码输入、不可用种类不可选，`npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/notification-channels-kinds.spec.ts` 通过。
- [x] 6.2 在同一 section config 用 `advancedFields` 把路由、各渠道的投递参数与入站块放进高级折叠区并默认折叠。验证：E2E 覆盖路由在高级设置下可展开、路由保存沿用现有校验。

## 7. 前端：Web Push 卡片与文案

- [x] 7.1 "设备专用设置"改名为"Web Push 设置"，"发送测试通知"改名为"发送测试"并移到卡片右侧、与左侧内容留出间距，注册、注销与测试行为不变。验证：E2E 覆盖卡片与按钮文案、按钮位置与行为不变。
- [x] 7.2 用户可见文案统一为"渠道"（卡片、状态表、实例标题、种类标签），渠道页分段标题为"渠道实例"，移除渠道页的"渠道种类"能力区域与摄像头配置覆盖徽标，渠道状态表的可用性徽标使用可读的前景色与背景色搭配，渠道实例卡片的种类选择框位于卡片标题行并与实例名称对齐；通过 Pydantic 的 `title` 改动后运行 `python3 generate_config_translations.py` 重新生成 `web/public/locales/en/config/{global,cameras}.json`，手工同步 `web/public/locales/zh-CN/config/*.json` 与 en、zh-CN 的 `views/settings.json`（新增 Web Push 设置、发送测试、渠道列、入站与模板键，移除不再使用的键），不运行 `npm run i18n:extract`。验证：`cd web && npm run lint`（含枚举与语言检查）通过；`git diff --stat web/public/locales/en/config` 只包含通知渠道相关键。

## 8. 文档与生成文件

- [x] 8.1 更新 `docs/docs/configuration/notifications.md` 与 `docs/docs/configuration/notification_channels.md`（通知与渠道分页面、按摄像头渠道选择与交集语义、种类模板、入站白名单与渠道内确认、路由位于高级设置、改名）。验证：`cd docs && npm run build` 通过。
- [x] 8.2 更新 E2E 夹具（运行 `PYTHONPATH=. python3 web/e2e/fixtures/mock-data/generate-mock-data.py`，并补齐 `GET /api/notification_channels/kinds` 与 `status` 的 mock 数据）。验证：`git diff web/e2e/fixtures/mock-data` 只包含相关键；`cd web && npm run e2e:build` 通过。

## 9. 集成检查

- [x] 9.1 后端全量：`python3 -u -m myVision.test`、`ruff format --check myVision/`、`ruff check myVision/`、`python3 -u -m mypy --config-file myVision/mypy.ini myVision`、`python3 generate_api_auth_spec.py --check` 全部通过。
- [x] 9.2 前端全量：`cd web && npx tsc --noEmit`、`npm run lint`、`node --experimental-strip-types --test e2e/unit/*.test.ts`、`npm run e2e:build && npm run e2e` 通过。
- [x] 9.3 手工回归（只读，不修改 `config/config.yml`）：在 `frigate-dev` 上确认左侧设置中"渠道"入口位于"通知"上方、渠道页仅管理员可见且包含状态表与配置，不显示"渠道种类"区域或摄像头配置覆盖徽标、通知页不再显示渠道内容、按摄像头选择生效、入站白名单与渠道内确认可用；如需重启，只重启 `frigate-dev`、`frigate-gateway`、`frigate-frontend`。

## Workflow follow-up

- 评审通过后执行 `openspec archive notifications-channels-consolidation`，把增量规格同步到主规格。
- 归档后运行 `openspec validate --specs --strict` 确认主规格有效。
