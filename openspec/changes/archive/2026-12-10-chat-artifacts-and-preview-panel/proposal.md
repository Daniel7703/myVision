# Proposal

## Why

对话智能体今天只能返回 id 与正文：`create_export` 只给出 `export_id`，图片被转成额外用户消息后前端不可见，文档类结果没有任何落盘与访问方式。用户需要可点击的产物链接，并在聊天页右侧的独立面板中查看，面板可人工关闭。

## What Changes

- 新增产物登记表 `ChatArtifact` 与迁移 `044_create_chat_artifacts`，记录会话、消息、类型、文件名、MIME、存储路径、大小、状态、关联摄像头、结构化预览数据与过期时间。
- 文档类产物由 Frigate 侧新工具 `create_report` 按结构化内容渲染为 Word、Excel、PDF、Markdown、YAML、JSON，落盘后通过鉴权端点提供内联预览与下载。
- `create_export` 在返回值中登记视频产物并给出状态（`queued` / `ready`），导出完成后链接自动可用。
- 对话响应流新增 `artifact` chunk；助手消息下渲染产物链接条；`GET /chat/conversations/{id}` 返回产物列表，刷新后链接仍在。
- `ChatMessage` 中指向本系统产物的同源链接改为打开右侧面板，站外链接行为不变。
- 新增右侧可关闭预览面板：桌面用右侧 Sheet，移动端用全屏页；按类型渲染视频、图片、PDF 内联、文本、Word 段落与表格、Excel 表格，并提供下载与删除。
- 产物鉴权采用会话归属加摄像头集合的双重校验；生命周期为随会话删除、默认 30 天 TTL（可配置为永久）、单会话数量与容量配额。
- 主镜像依赖新增 `python-docx`、`openpyxl`、`reportlab`，写入 `docker/main/requirements-wheels.txt`。

## Capabilities

### New Capabilities
- `chat-artifacts`: 产物的登记、存储、读取、鉴权、配额、状态与生命周期清理。
- `chat-artifact-panel`: 产物链接条、右侧可关闭预览面板、正文链接拦截、移动端布局与国际化文案。

### Modified Capabilities
- `chat-trace-blocks`: 响应流新增 `artifact` chunk，现有思考块类型与语义保持不变。
- `chat-conversations`: 会话详情包含产物列表，删除会话时级联删除产物。

## Impact

- 后端：`myVision/models.py`、`migrations/044_create_chat_artifacts.py`、`myVision/genai/tool_registry.py`、`myVision/api/chat.py`、`myVision/api/chat_harness.py`、`myVision/api/mcp_server.py`、`myVision/api/chat_artifacts.py`（新增）、`myVision/config/chat.py`、`myVision/const.py`。
- 前端：`web/src/components/chat/*`（新增产物链接条与预览面板）、`web/src/pages/Chat.tsx`、`web/src/utils/chatUtil.ts`、`web/src/types/chat.ts`、`web/src/types/artifact.ts`（新增）、`web/public/locales/en/views/chat.json` 及其他语言同名文件。
- 依赖与文档：`docker/main/requirements-wheels.txt` 新增三个库；`docs/docs/configuration/genai/*` 增补产物与配置说明。
- API 契约：新增产物读取与删除端点，修改会话详情与流式 chunk，需重新生成 `docs/static/frigate-api.yaml`。
- 测试：后端单元测试与 HTTP 测试、前端 e2e 的产物链接与面板场景、删除级联与配额测试。
