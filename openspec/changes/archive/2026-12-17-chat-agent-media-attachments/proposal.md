# Proposal

## Why

智能体窗口目前只能通过回形针附加已有事件 ID，用户无法直接上传本地图片或视频让助手分析。家庭与安防排查中经常需要把手机拍摄的照片、临时录像或本地视频交给智能体判断，因此需要支持在对话输入区直接选择并发送媒体附件，同时确保内置工具循环和 OpenJiuwen harness 两种运行路径都能真正看到附件内容。

## What Changes

- 在智能体窗口的输入区增加本地媒体附件上传能力，支持一次最多选择 8 个图片或视频附件，显示待发送附件的名称、缩略预览、大小与移除操作；单个图片最大 20 MiB，单个视频最大 300 MiB 且时长不超过 10 分钟。
- 服务端新增受控附件上传与读取接口，校验文件类型、大小、数量、所有权和会话访问权限；文件存储在独立附件目录，过期未使用的暂存上传可被清理。
- 将附件引用随新消息提交并在服务端绑定到用户消息；消息持久化保存文本与附件引用，不把图片或视频的 base64 内容写入消息记录，刷新会话后仍可显示附件卡片并预览播放。
- 图片附件在发送给模型前转为视觉消息内容；视频附件在发送前由服务端通过 ffprobe/ffmpeg 校验并提取元数据与缩略图，消息中携带视频元数据和按需抽帧提示，同时保留原视频供用户预览与下载。新增内置 `video-analysis` skill 与只读视频抽帧工具，由 agent 按用户指令调整取帧数量、间隔或时间段，默认每分钟 8 帧，单视频单次最多 120 帧。
- 内置工具循环按 provider 兼容的多模态用户消息发送文本与图片帧；扩展 agent harness 契约与 OpenJiuwen sidecar，使当前用户消息、历史消息和工具返回的多帧图片能够传给模型，不破坏纯文本消息和既有审批/工具流程。
- 对不支持视觉的聊天模型、无效或超限附件返回可读错误；前端提供所有新增文案的中英文翻译与可访问控件。
- 本次范围仅包含图片与视频附件；音频、PDF、压缩包及其他普通文件不在本次范围内，服务端必须拒绝并给出可读提示。

## Capabilities

### New Capabilities

- `chat-agent-media-attachments`: 定义智能体窗口媒体附件选择、上传、校验、存储、消息绑定、权限、清理、消息展示以及图片/视频帧分析输入的行为。

### Modified Capabilities

- `chat-agent-harness`: 扩展 harness 消息契约与 sidecar 适配，使多模态用户消息能够传递到 harness 模型，并保持纯文本和历史消息兼容。

## Impact

- 前端：`web/src/components/chat/ChatComposer.tsx`、`ChatStartingState.tsx`、`ChatMessage.tsx`、新增附件选择/预览组件、`web/src/pages/Chat.tsx`、`web/src/api/chat.ts`、`web/src/types/chat.ts`、`web/src/utils/chatUtil.ts`、i18n `views/chat` 文案及 E2E。
- 后端：`myVision/api/chat.py`、`myVision/api/defs/request/chat_body.py`、`myVision/models.py`、数据库迁移、附件存储/清理模块、`myVision/genai/tool_registry.py`、`myVision/genai/tool_images.py`、`myVision/api/chat_harness.py`。
- Skill：新增内置 `skills/video-analysis/SKILL.md`。
- Sidecar：`docker/chat-agent/chat_harness/contract.py`、`docker/chat-agent/chat_harness/driver.py` 及对应测试。
- 规格：新增 `openspec/specs/chat-agent-media-attachments/spec.md`，同步更新 `openspec/specs/chat-agent-harness/spec.md`。
- 依赖：复用现有 FFmpeg/ffprobe 与 GenAI provider 多模态能力，不新增第三方依赖；不改变后端事件、Review 或摄像头配置行为。
