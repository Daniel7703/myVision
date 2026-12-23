# Tasks

## 1. 工具注册与暴露

- [x] 1.1 在 `myVision/genai/tool_registry.py` 添加 `get_event_video` 只读 schema，参数为必填 `event_id`；验证：`myVision.test.test_chat_tool_registry` 断言工具存在、`access` 为 `read`、schema 为 OpenAI 兼容格式。
- [x] 1.2 补充只读权限和 MCP 暴露测试，断言 `get_event_video` 出现在只读工具列表和 `tools/list`；验证：`PYTHONPATH=. .venv/bin/python -u -m unittest myVision.test.test_agent_permission_mode myVision.test.test_chat_mcp_server` 通过。

## 2. 事件短片解析与工具执行

- [x] 2.1 从 `myVision/api/media.py` 的事件短片端点提取或复用统一的流式生成 helper，并让原端点继续返回相同短片；验证：现有事件短片 API 测试通过，事件缺失或无短片时仍返回 404。
- [x] 2.2 在 `myVision/api/chat.py` 实现 `_execute_get_event_video`，校验 `event_id`、事件存在、摄像头范围、`has_clip`、会话上下文和可用录像记录；验证：新增单元测试覆盖成功、事件缺失、无短片、越权和无会话。
- [x] 2.3 注册工具实现并返回事件元数据、短片可用性和 `artifact_id`、`artifact_name`、`artifact_kind`、`artifact_status`，错误信息提示先用 `search_objects` 找有短片的事件；验证：测试断言返回结构、结果不含视频字节、失败时不创建产物。

## 3. 事件短片产物

- [x] 3.1 新增 `register_event_video_artifact`，写入 `kind=video`、`preview.source=event_clip`、`preview.event_id`、`storage_path=""`、`size_bytes=0`、`status=ready`；验证：注册测试断言字段、摄像头范围和引用型存储语义。
- [x] 3.2 扩展 `resolve_artifact_status`，事件短片按事件存在、`has_clip` 和可用录像记录判定 ready 或 failed，导出型视频逻辑保持不变；验证：状态测试覆盖事件短片 ready、事件缺失、无短片、录像缺失，以及导出 queued/ready/failed 回归。
- [x] 3.3 扩展产物内容端点支持事件短片，复用 `stream_event_clip` 保留内联播放和 `download=1` 附件下载，不额外实现 Range；验证：内容端点测试断言 `200 video/mp4`、附件文件名、不可用时的 409/404、跨会话 404，以及删除产物不会删除事件录像。
- [x] 3.4 更新 `web/src/types/artifact.ts` 的 `ChatArtifactPreview`，加入可选的 `event_id`、`camera`、`source`；验证：`npm run lint` 和 `npm run build` 通过。

## 4. 聊天界面验证

- [x] 4.1 在 `web/e2e/specs/chat.spec.ts` 的 artifacts 场景新增 ready 事件短视频产物，断言视频 chip、`<video controls>` 和下载链接；验证：`npm run e2e:build` 后运行对应 Playwright 用例通过。
- [x] 4.2 回归现有 queued/failed 导出视频产物的面板行为，确认事件短片不改变原有导出等待状态；验证：相关 chat artifacts E2E 用例通过。

## 5. 文档

- [x] 5.1 更新 `docs/docs/configuration/genai/config.md`，说明 `get_event_video`、事件短片引用和播放/下载行为；验证：文档描述与实现的字段、状态和权限一致。
- [x] 5.2 更新 `docs/myVision-PRD.md` 的只读工具清单和工具说明，加入 `get_event_video`；验证：`rg` 确认工具同时出现在只读清单和说明段。

## 6. 集成验证

- [x] 6.1 运行后端相关测试和 Ruff：`PYTHONPATH=. .venv/bin/python -u -m unittest myVision.test.test_chat_tool_registry myVision.test.test_agent_permission_mode myVision.test.test_chat_mcp_server myVision.test.test_chat_artifacts myVision.test.test_chat_harness_contract`，并运行 `ruff format --check` 和 `ruff check`；验证：全部通过。
- [x] 6.2 运行前端 `npm run lint`、`npm run build` 和目标 chat E2E；验证：全部通过。
- [x] 6.3 检查没有新增数据库迁移、Python 依赖或前端依赖；验证：`git diff --stat` 不包含 `migrations/`、`requirements*.txt`、`package.json` 的依赖变化。
- [ ] 6.4 在真实对话中验证：让智能体按事件 ID 取回短视频，确认视频在聊天中可播放和下载；验证：真实 UI 操作成功且不出现“没有这个工具”。
- [x] 6.5 运行 `openspec validate add-chat-event-video-tool --json`；验证：校验通过。

## Workflow follow-up

- 实现完成并通过验证后，按项目流程归档此 change。
