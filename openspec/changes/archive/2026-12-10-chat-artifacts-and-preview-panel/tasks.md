# Tasks

## 1. 数据模型与迁移

- [x] 1.1 在 `myVision/models.py` 增加 `ChatArtifact` 模型，字段覆盖会话、消息、类型、名称、MIME、路径、大小、状态、摄像头集合、预览数据、创建与过期时间。验证：模型可导入，字段与 spec 一致，`python -u -m unittest myVision.test.test_chat_artifacts` 中的模型用例通过。
- [x] 1.2 新增 `migrations/044_create_chat_artifacts.py`，创建表与 `conversation_id`、`expires_at` 索引，并保证重复执行不报错。验证：在空库与已有 043 的库上各跑一次迁移，表与索引存在；重复执行无异常。
- [x] 1.3 在 `myVision/config/chat.py` 增加 `ChatArtifactsConfig` 并挂到 `ChatConfig.artifacts`，提供 `enabled`、`ttl_days`、`max_per_conversation`、`max_total_mb`、`video_pending_timeout_minutes` 及合理默认值。验证：配置解析测试覆盖默认值与非法值。
- [x] 1.4 在 `myVision/const.py` 增加产物根目录常量，并在启动路径确保目录存在。验证：导入常量后目录可创建，权限与 `CLIPS_DIR` 一致。

## 2. 产物存储与生命周期

- [x] 2.1 新增 `myVision/chat_artifacts/store.py`，实现路径生成、会话目录创建、临时文件写入与 `os.replace`、读取与删除，并拒绝绝对路径与 `..`。验证：单元测试覆盖正常写入、原子替换、越界路径被拒绝。
- [x] 2.2 实现单会话配额检查与按会话的进程内锁，数量和字节数都超限时返回可读错误且不写文件。验证：并发创建测试不超限，超限时磁盘无新增文件。
- [x] 2.3 实现 TTL 解析与惰性清理，`ttl_days=0` 时 `expires_at` 为空。验证：单元测试覆盖过期删除、永久保留、文件缺失时仍删行。
- [x] 2.4 实现启动扫描与孤儿文件清理，单项失败只记录日志。验证：构造过期行与无登记行文件，启动清理后只保留有效项。
- [x] 2.5 实现单个产物的幂等删除，权限由调用方传入。验证：重复删除返回成功，登记行与文件都被移除。

## 3. 文档生成工具

- [x] 3.1 在 `myVision/genai/tool_registry.py` 增加 `create_report` 的 schema 与 `access: "write"`，更新精确工具集测试。验证：`myVision/test/test_chat_tool_registry.py` 通过并包含新工具。
- [x] 3.2 实现 Word 渲染器，支持 heading、paragraph、bullets、table，并产出段落与表格预览。验证：生成后用 `python-docx` 重新打开，段落与表格数量与输入一致。
- [x] 3.3 实现 Excel 渲染器，支持多工作表与二维表头，并产出工作表预览。验证：用 `openpyxl` 重新打开，单元格值与工作表名一致。
- [x] 3.4 实现 PDF 渲染器，支持标题、段落、列表与表格。验证：输出以 `%PDF-` 开头且页数大于零；无法解析时测试失败。
- [x] 3.5 实现 Markdown、YAML、JSON 文本产物，保留换行并对预览截断。验证：内容端点返回的字节与输入一致，预览在超过上限时带 `truncated` 标记。
- [x] 3.6 在 `myVision/api/chat.py` 注册 `create_report` 实现，解析会话与摄像头上下文后创建产物并返回 `{artifact_id, name, kind, status}`。验证：工具调用测试断言数据库行、文件与返回值一致。
- [x] 3.7 在 `docker/main/requirements-wheels.txt` 增加 `python-docx`、`openpyxl`、`reportlab` 并更新锁文件或约束。验证：本地虚拟环境安装后 `python -c "import docx, openpyxl, reportlab"` 成功。

## 4. 视频导出与状态

- [x] 4.1 修改 `_execute_create_export`，在导出任务创建成功后登记 video 产物，返回 `artifact_id` 与状态。验证：工具测试断言 `chunk_artifact` 行存在且 `preview.export_id` 正确。
- [x] 4.2 实现视频状态解析：有 `Export` 行时 ready，否则 queued；超过等待期标记 failed。验证：单元测试覆盖三种状态与超时边界。
- [x] 4.3 内容端点读取视频时按 `Export.video_path` 返回文件，文件尚未生成时返回 409 与当前状态。验证：HTTP 测试覆盖 queued、ready、failed 与 Range 请求。

## 5. 鉴权与 HTTP 端点

- [x] 5.1 新增 `myVision/api/chat_artifacts.py`，提供产物列表、内容与删除端点，并注册到应用。验证：`/openapi.json` 中出现三个端点，未认证请求被拒绝。
- [x] 5.2 内容端点显式设置 `media_type`、`Content-Disposition`、`X-Content-Type-Options: nosniff` 并支持 Range；`download=1` 切换为 attachment。验证：HTTP 测试检查响应头与 206 响应。
- [x] 5.3 实现所有者或 admin 的会话归属检查，以及摄像头集合子集检查；无权时返回 404 且不泄露路径。验证：HTTP 测试覆盖所有者、他人、admin、摄像头越权四种情况。
- [x] 5.4 运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，再运行 `--check`。验证：两条命令都成功，spec 中端点鉴权级别正确。

## 6. 流式产物下发

- [x] 6.1 在 `myVision/genai/artifacts.py` 增加 `artifact_payload` 与 `artifact_chunk` 构造函数，统一 chunk 形状。验证：单元测试断言字段与 spec 一致。
- [x] 6.2 在内置循环执行工具后发送 `artifact` chunk，并在回合结束时把空 `message_id` 的产物绑定到最后一条助手消息。验证：流式测试解析 NDJSON，断言 chunk 顺序与绑定结果。
- [x] 6.3 在 `myVision/api/mcp_server.py` 增加按 run 的产物队列，`chat_harness.py` 的事件循环 drain 后翻译为 `artifact` chunk。验证：后端测试断言入队、取出与翻译；sidecar 测试断言 harness 不丢弃未知事件。
- [x] 6.4 处理重复下发与重连：同一产物在一个回合内只发一次，前端以会话详情去重。验证：重放测试中同一产物不产生两条链接。

## 7. 前端数据层

- [x] 7.1 新增 `web/src/types/artifact.ts`，定义 `ChatArtifact`、`ChatArtifactKind`、`ChatArtifactStatus` 与预览数据类型；在 `web/src/types/chat.ts` 增加 `artifact` chunk 与 `artifacts` 字段。验证：`npx tsc --noEmit` 通过。
- [x] 7.2 在 `web/src/utils/chatUtil.ts` 解析 `artifact` chunk，未知字段忽略；恢复会话时按 `message_id` 归组并去重。验证：e2e 的流式与恢复场景通过。
- [x] 7.3 在 `web/src/api/chat.ts` 或等价文件增加产物列表、内容 URL、删除请求封装。验证：类型检查与 lint 通过。

## 8. 前端链接条与面板

- [x] 8.1 新增 `web/src/components/chat/ChatArtifactChips.tsx`，按状态渲染链接，queued 与 failed 不可打开。验证：e2e 断言三种状态的文案与可点击性。
- [x] 8.2 新增 `web/src/components/chat/ChatArtifactPanel.tsx`，桌面复用右侧 Sheet，移动端复用 `MobilePage`，支持关闭与焦点归还。验证：e2e 覆盖打开、关闭、Esc 与移动端返回。
- [x] 8.3 按类型渲染预览：视频、图片、PDF iframe、文本、Word 段落与表格、Excel 表格，并提供下载与删除。验证：e2e 使用 mock 产物逐一断言渲染结果。
- [x] 8.4 在 `ChatMessage.tsx` 的 Markdown 链接渲染中拦截 `/chat/artifacts/<id>`，通过上下文调用打开面板；站外链接保持新标签。验证：e2e 点击正文链接后面板打开且页面未跳转。
- [x] 8.5 在 `Chat.tsx` 接入产物状态、当前选中产物与删除回调，切换会话时清空。验证：e2e 切换会话后旧面板关闭。

## 9. 国际化与可访问性

- [x] 9.1 在 `web/public/locales/en/views/chat.json` 增加链接条、状态、面板、下载、删除、确认与错误文案，并同步其它语言文件。验证：`npm run i18n:extract:ci` 通过。
- [x] 9.2 为关闭、下载、删除与状态增加可访问名称，面板打开时移入焦点、关闭后归还焦点。验证：e2e 用键盘打开与关闭，焦点落点符合预期。

## 10. 测试与文档

- [x] 10.1 新增 `myVision/test/test_chat_artifacts.py`，覆盖登记、配额、TTL、删除、状态解析与路径防护。验证：`python3 -u -m unittest myVision.test.test_chat_artifacts` 全部通过。
- [x] 10.2 新增 HTTP 测试覆盖列表、内容、下载、Range、权限与 404 语义。验证：`python3 -u -m unittest myVision.test.http_api.test_http_chat_artifacts` 全部通过。
- [x] 10.3 在 `web/e2e/specs/chat.spec.ts` 增加产物链接条、面板、正文链接、删除与刷新恢复场景。验证：`npm run e2e:build && npm run e2e` 中相关用例通过。
- [x] 10.4 更新 `docs/docs/configuration/genai/config.md`，说明 `create_report`、产物类型、配额、TTL 与面板行为。验证：文档构建或 markdown lint 无错误。
- [x] 10.5 运行 `uvx ruff@0.17.6 format myVision/`、`uvx ruff@0.17.6 check myVision/` 与 `npm run lint`。验证：三条命令无错误。

## 11. 集成检查

- [ ] 11.1 在后端全量测试与前端构建上验证本变更：`python3 -u -m myVision.test`、`npm run build`。验证：测试与构建都成功。
- [x] 11.2 手工走通一条完整链路：创建文档产物、流式收到链接、打开面板、下载、删除、刷新恢复。验证：每一步都可观察且无控制台错误。
- [x] 11.3 复核 `openspec validate --change chat-artifacts-and-preview-panel --strict` 与 `python3 generate_api_auth_spec.py --check`。验证：两条命令都通过。
