# Tasks

## 1. 聊天事件关联补全

- [x] 1.1 在 `web/src/utils/chatUtil.ts` 的 `getEventIdsFromToolCalls()` 中把 `get_event_video` 加入事件工具白名单，并更新注释说明支持的工具；通过类型检查与 `npm run lint` 验证。
- [x] 1.2 为事件 ID 解析补充前端测试覆盖：`get_event_video` 成功结果会加入事件缩略图行，多个工具或重复 ID 会去重并保持首次出现顺序，错误或缺少 ID 的结果不抛错也不添加事件；运行相关测试及 `npm run lint`、`npx tsc --noEmit` 验证。
- [x] 1.3 如需调整聊天事件缩略图交互或提示，更新 `web/e2e/specs/chat.spec.ts` 或对应组件测试，覆盖调用 `get_event_video` 后消息下方出现事件缩略图；通过 `npm run e2e:lint` 和对应 Playwright 用例验证。

## 2. 事件短片引用产物的配额与大小展示

- [x] 2.1 明确并测试事件短片引用产物只计入次数配额、不计入总字节配额，且保持 `size_bytes=0` 兼容语义；在 `myVision/test/` 对应 artifact 测试中补充计数配额触发和字节配额不阻塞的用例，并运行目标 unittest 验证。
- [x] 2.2 在 `web/src/components/chat/ChatArtifactPanel.tsx` 中根据 `artifact.preview?.source === "event_clip"` 隐藏误导性的 `0 B` 大小行或展示引用说明，其他产物的字节大小展示保持不变；通过类型检查、`npm run lint` 及相关组件或 E2E 用例验证。
- [x] 2.3 如新增或修改事件短片引用说明文案，同步更新英文和简体中文 locale 键并运行 `npm run i18n:extract:ci`（或对应 i18n 校验命令）与 `npm run lint` 验证；确认不需要新增文案时在任务完成说明中记录理由。

## 3. 产物内容读取移出事件循环

- [x] 3.1 重构 `myVision/api/chat_artifacts.py` 的 `get_artifact_content()`：保持路由为异步处理事件短片流式返回，把会话访问检查、过期清理、状态解析、事件查询和路径检查等同步数据库与文件系统操作移入线程池或同步辅助函数；通过定向读取端点测试和 `npx tsc --noEmit` 无关改动验证。
- [x] 3.2 重构 `myVision/api/media.py` 的 `recording_clip()` 与 `stream_event_clip()` 共用的同步准备逻辑（Recordings 查询、流选择、播放列表写入），将阻塞准备移出事件循环，保留现有 ffmpeg 流式响应和清理行为；补充或更新媒体/事件短片相关测试验证。
- [x] 3.3 在 `myVision/test/http_api/test_http_chat_artifacts.py` 中保持现有测试边界并通过：普通文件内联/下载与 Range 206 行为、事件短片 `stream_event_clip` mock 的流式返回与响应头、缺失事件或未就绪状态的 404/409 语义；运行 `python3 -u -m unittest myVision.test.http_api.test_http_chat_artifacts` 验证。

## 4. 手机摄像头修复失败回滚保护

- [x] 4.1 在 `myVision/phone_camera/config.py` 中扩展修复结果或回滚接口，使回滚在配置 `FileLock` 内执行：读取当前配置并与修复结果快照比较，检测到并发修改时不得覆盖，恢复写入失败时必须返回或抛出可识别的失败结果而不是仅记录日志；通过配置模块单元测试验证。
- [x] 4.2 更新 `myVision/api/phone_camera.py` 的配对修复失败路径，调用受锁保护的比较与回滚逻辑，并在并发冲突或回滚失败时返回明确错误，不得声称已恢复且不得签发配对码；成功回滚时恢复原快照并保留其他摄像头和 stream 配置。
- [x] 4.3 在 `myVision/test/test_phone_camera_config.py` 和手机摄像头 HTTP/API 测试中补充：正常回滚、并发配置修改保护、回滚写入失败显式报错、未新增 stream 时不触发 go2rtc 重启或回滚；运行对应目标 unittest 验证。

## 5. 集成验证

- [x] 5.1 运行本次涉及的后端目标测试（`python3 -u -m unittest` 对应 chat artifacts、phone camera、media 测试模块），确认全部通过并记录命令与结果。
- [x] 5.2 运行前端 `npm run lint` 与 `npx tsc --noEmit`，确认无 lint、类型或 i18n 校验错误。
- [x] 5.3 运行 `openspec validate fix-event-video-and-phone-rollback-gaps --strict --json` 确认变更规格与工件有效；如修改了文档或接口说明，同步更新对应文档并通过校验。

## Workflow follow-up

- 完成实现与验证后，归档该变更并运行 `openspec validate --specs` 同步主规格。
- 提交前检查 `git status`，确认只包含本变更相关代码、测试、locale 与规格工件。
