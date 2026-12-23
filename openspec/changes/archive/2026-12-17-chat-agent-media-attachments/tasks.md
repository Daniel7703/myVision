# Tasks

## 1. 附件数据模型、校验与接口

- [x] 1.1 在 `myVision/models.py` 新增 `ChatAttachment` 模型并添加数据库迁移（含用户、会话、消息、状态、过期时间索引），新增 `myVision/chat_attachments/` 存储与生命周期模块，实现服务端生成存储路径、路径越界防护、24 小时 pending TTL 清理、会话删除文件清理与启动扫描；补充模型/存储/清理单元测试并运行 `.venv/bin/python -u -m unittest myVision.test.test_chat_attachments` 验证通过。
- [x] 1.2 在新模块实现图片（JPEG/PNG/WebP/GIF）与视频（MP4/WebM/MOV/MPEG/MKV）内容探测、限制校验（图片 20 MiB、视频 300 MiB、时长 10 分钟、单条消息最多 8 个）以及图片分析图生成、ffprobe 元数据、首帧缩略图与按需抽帧函数（支持帧数、间隔、时间段，默认每分钟 8 帧，单视频单次最多 120 帧，按附件与参数缓存）；补充有效/伪装/超限/无画面视频/抽帧参数与缓存单元测试并运行测试验证通过。
- [x] 1.3 在 `myVision/api/chat.py` 或独立路由新增 `POST /chat/attachments`（multipart 单文件上传，需登录鉴权）与 `GET /chat/attachments/{id}/content`（内联与 `download=1`、所有者/admin/摄像头访问校验、`nosniff`），在 `myVision/api/defs/request/chat_body.py` 为 `ChatCompletionRequest` 增加可选 `attachment_ids`，实现发送前归属/状态/数量校验、消息绑定与引用内容持久化，并在删除会话时清理附件；补充 HTTP/单元测试覆盖上传、越权、重复绑定、删除会话清理，运行相关测试并通过 `.venv/bin/python generate_api_auth_spec.py` 更新 OpenAPI 规范。
- [x] 1.4 在消息进入会话前处理附件引用：把引用内容保留为消息记录形状，新增服务端附件展开器把图片转为 `image_url` 内容部分、视频展开为元数据与按需抽帧提示，并在解析失败或已知模型不支持视觉时于写入消息前返回可读错误；补充图片展开、视频元数据展示、视觉能力拒绝与不写入半成品消息的单测并运行通过。
- [x] 1.5 在工具注册表与工具执行层新增只读工具 `get_video_attachment_frames`，校验会话绑定视频附件与参数（`frame_count`/`interval_seconds` 互斥，时间段合法，1 到 120 帧上限，拒绝路径），返回元数据与带时间戳的多帧图片，并扩展 `myVision/genai/tool_images.py` 支持多图内容供内置循环与 MCP 路径共用；补充工具列表、参数校验、默认每分钟 8 帧、抽帧缓存复用、越权与多帧结果单测并运行 `.venv/bin/python -u -m unittest myVision.test.test_chat_tool_registry myVision.test.test_chat_tool_approval myVision.test.test_chat_media_attachments` 验证通过。

## 2. Agent harness 多模态透传

- [x] 2.1 更新 `myVision/api/chat_harness.py`，使 `_run_payload` 保留结构化 `text` / `image_url` 内容列表而不再整体字符串化，并确保流式 `messages` 输出仍为附件引用内容而非 base64；补充 harness 契约单元测试，验证当前消息与历史消息的多模态内容透传以及纯文本兼容，运行相关 unittest 通过。
- [x] 2.2 更新 `docker/chat-agent/chat_harness/contract.py` 的 `RunMessage.content` 支持字符串或内容部分列表，更新 `docker/chat-agent/chat_harness/driver.py` 将当前用户消息的文本作为查询、图片部分作为带说明的 `UserMessage` 内容列表注入会话上下文，并保留历史多模态消息到 OpenJiuwen 上下文映射；在 `docker/chat-agent/tests/` 补充当前图片、历史图片、纯文本与结构不被字符串化测试并运行 sidecar 相关测试通过。
- [x] 2.3 扩展 harness MCP 图片队列与 sidecar 工具结果注入：工具产生的多帧图片通过 `enqueue_extra_user_message` 按 run 排队，sidecar 在工具执行后调用 `frigate/take_extra_user_messages` 取出并在下一次模型调用前以带时间戳说明的 `UserMessage` 多模态内容注入上下文；补充 sidecar 多帧注入、时间戳保留、队列隔离和纯文本工具回归测试。
- [x] 2.4 新增内置 `skills/video-analysis/SKILL.md`，提供 `video-analysis` 描述、读取视频元数据、解析用户帧数/间隔/时间段指令、默认每分钟 8 帧、120 帧上限和失败说明流程；补充 skill 发现、启用列表过滤与加载测试并运行相关 unittest 通过。

## 3. 前端上传、展示与国际化

- [x] 3.1 更新 `web/src/types/chat.ts`、`web/src/utils/chatUtil.ts`、`web/src/api/chat.ts`、`web/src/components/chat/ChatMessage.tsx` 和 `web/src/pages/Chat.tsx`，支持结构化用户内容解析、附件上传 API 调用、`attachmentIds` 随请求发送、消息气泡中图片缩略图点击预览与视频播放卡片、刷新恢复以及带附件消息的编辑兼容；运行 `cd web && npm exec tsc -- --noEmit` 并补充解析/渲染相关测试或类型验证通过。
- [x] 3.2 更新 `web/src/components/chat/ChatComposer.tsx`、`ChatStartingState.tsx`、`ChatPage` 状态管理与新增附件预览组件，加入媒体上传按钮、隐藏多选文件输入、客户端数量/类型/大小预检、逐文件上传进度与失败提示、上传中禁用发送、发送/新对话清空与 object URL 释放，并保留原事件回形针功能；在 `web/public/locales/en/views/chat.json` 与 `web/public/locales/zh-CN/views/chat.json` 添加全部新增文案与可访问名称，运行 `cd web && npm exec eslint -- src/components/chat src/pages/Chat.tsx src/api/chat.ts src/utils/chatUtil.ts` 与 `npm run i18n:check-languages` 通过。
- [x] 3.3 扩展或新增 `web/e2e/specs/chat.spec.ts`（或独立 `chat-media-attachments.spec.ts`）覆盖图片/视频待发送卡片、数量/类型/大小客户端校验、上传失败提示、发送携带附件 id、用户消息图片预览/视频播放、刷新恢复、越权/无效附件错误以及纯文本和事件附件回归；运行 `cd web && npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/chat.spec.ts e2e/specs/chat-media-attachments.spec.ts --reporter=line` 验证通过。

## 4. 集成验证

- [x] 4.1 运行后端相关测试（附件存储/接口、抽帧工具、skill 发现、聊天会话、harness、chat artifacts 回归）、sidecar 测试、前端 `cd web && npm exec tsc -- --noEmit && npm run lint`、聊天相关 Playwright E2E、`/home/peng/.nvm/versions/node/v22.22.3/bin/openspec validate chat-agent-media-attachments --type change --strict --json` 与根目录 `git diff --check`，确认全部通过且既有事件附件、工具审批和纯文本聊天未回归。

## Workflow follow-up

- 归档时使用 openspec-archive-change 同步新增主规格 `openspec/specs/chat-agent-media-attachments/spec.md` 并更新 `openspec/specs/chat-agent-harness/spec.md`。
