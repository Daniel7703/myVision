# Tasks

## 1. 后端配置修复核心

- [x] 1.1 在 `myVision/phone_camera/config.py` 新增 `PhoneCameraConflict`、`PhoneCameraRepairResult` 和 `ensure_phone_camera(config_file, name, allow_existing_camera)`。该函数在现有 `FileLock` 内只补齐缺失的 camera 配置和空 stream，拒绝非空 stream 或非手机摄像头，写入或解析失败时恢复原始 YAML。验证：用临时 YAML 分别构造缺 camera、缺 stream、两者都缺和空孤儿 stream 四种场景，确认返回值和写回内容正确。
- [x] 1.2 将 `add_phone_camera` 改为调用 `ensure_phone_camera(..., allow_existing_camera=False)`，并新增 `repair_phone_camera` 调用修复模式。验证：确认真实同名摄像头仍抛出 `PhoneCameraExists`，非空 stream 抛出 `PhoneCameraConflict`，空孤儿 stream 可以完成创建。
- [x] 1.3 新增 `myVision/test/test_phone_camera_config.py`，覆盖缺失 camera/stream 补齐、空孤儿 stream 复用、非空 stream 冲突、非手机 camera 冲突、重复修复幂等和失败回滚。验证：`PYTHONPATH=. .venv/bin/python -u -m unittest myVision.test.test_phone_camera_config`。
- [x] 1.4 检查 `add_phone_camera` 和 `repair_phone_camera` 的调用方及异常映射，确保严格创建流程和修复流程不会互相改变现有配置。验证：`PYTHONPATH=. .venv/bin/python -u -m unittest myVision.test.test_phone_camera_pairing myVision.test.test_phone_camera_tokens myVision.test.test_phone_camera_state`。

## 2. 后端 API 修复流程

- [x] 2.1 扩展 `myVision/api/phone_camera.py` 的 `_error(message, status_code, code=None)`，让冲突返回 409 `phone_camera_conflict`，修复失败返回 503/500 `phone_camera_repair_failed`，并保持现有 404/400/409 响应的 message 兼容。验证：用临时配置构造冲突和失败场景，确认响应状态码、message 与 `code` 字段符合设计。
- [x] 2.2 改造 `POST /phone_camera/{camera}/pairing`：状态不存在返回 404；camera 和空 stream 都存在时直接签发配对码；否则调用 `repair_phone_camera`，仅在新增 stream 时调用 `restart_go2rtc`，重启失败时恢复配置并返回 503。修复后调用 `swap_runtime_config`，只有新增 camera 时发布 `CameraConfigUpdateEnum.add`。验证：补充接口测试后运行 `PYTHONPATH=. .venv/bin/python -u -m unittest myVision.test.http_api.test_http_phone_camera`。
- [x] 2.3 调整 `POST /phone_camera` 创建流程：状态已存在仍返回 409 并引导修复；空孤儿 stream 不再提前拒绝，交给 `add_phone_camera` 复用；非空 stream 和真实同名 camera 仍返回 409。验证：在接口测试中分别构造空 stream、非空 stream 和同名 camera 场景，断言创建结果和配置内容。
- [x] 2.4 扩展 `myVision/test/http_api/test_http_phone_camera.py`，覆盖状态存在但缺 camera、camera 与 stream 都缺失、非手机 camera 冲突、空孤儿 stream 创建、go2rtc 重启失败回滚，以及修复后 summary 的 `configured` 为 true。验证：`PYTHONPATH=. .venv/bin/python -u -m unittest myVision.test.http_api.test_http_phone_camera`。
- [x] 2.5 更新 `docs/docs/configuration/phone_camera.md` 的 “Manage the camera” 和 “Troubleshooting” 段落，说明重新配对会安全补齐缺失配置、空孤儿 stream 可重新创建、非空 stream 或非手机摄像头会返回冲突。验证：逐条对照文档中的 `curl` 命令和实际 API 行为，确认路径、状态码与错误码描述一致。

## 3. 前端配置缺失提示

- [x] 3.1 更新 `web/src/components/settings/phone/PhoneCameraPanel.tsx`：列表和详情在 `configured` 为 false 时优先显示“配置缺失”，主操作显示“修复并重新配对”，并保留删除入口和配置缺失说明。验证：`npm run build` 通过，并在页面上确认已配置与未配置条目显示不同操作。
- [x] 3.2 调整 `handleRepair` 的提示与刷新逻辑：未配置条目失败时使用 `repairError`，成功时使用 `repairSuccess`；已配置条目继续使用 `pairError` 和 `rePairSuccess`；修复成功后刷新列表和详情。验证：在 E2E 中 mock `configured:false` 条目，确认失败标题、成功标题和 `configured` 刷新符合预期。
- [x] 3.3 在 `web/public/locales/en/views/settings.json` 和 `web/public/locales/zh-CN/views/settings.json` 的 `phoneCamera` 下新增 `notConfigured`、`repairConfig`、`repairConfigHint`、`repairError`、`repairSuccess`。不扩展 `zh-Hant`，该语言继续使用英文回退。验证：JSON 可解析，`npm run lint` 通过，且 en 与 zh-CN 的 `phoneCamera` key 集合一致。
- [x] 3.4 扩展 `web/e2e/specs/phone-camera.spec.ts`，新增 `configured:false` 条目的列表状态、详情按钮、修复成功显示配对码和修复失败显示具体原因的用例。验证：`npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/phone-camera.spec.ts`。

## 4. 集成验证

- [x] 4.1 重启后端加载新代码，对现有 `phone` 残留调用重新配对接口，确认返回 200、生成配对码且 `cameras.phone` 被补齐；随后调用删除接口清理该残留。验证：检查响应、`config/config.yml` 和 `config/.phone_camera_state.json`，确认没有遗留的 `phone` 配置或状态。
- [x] 4.2 用临时名称执行真实开发环境冒烟：创建手机摄像头、获取配对码、重新配对、删除，并检查 `config.yml` 与状态文件无残留。验证：记录每一步的 HTTP 状态码和关键响应字段，删除后确认 camera、go2rtc stream 和状态条目都不存在。
- [x] 4.3 执行完整回归：后端手机摄像头相关 unittest、`npm run lint`、`npm run build` 和 `phone-camera.spec.ts`。验证：所有命令退出码为 0，E2E 桌面端和移动端用例全部通过。
- [x] 4.4 检查工作区差异只包含本次手机摄像头修复和既有未提交改动，不提交代码。验证：`git diff --stat` 和 `git status --short` 中没有意外文件、构建产物或配置改动。

## Workflow follow-up

- 在用户确认实现和验证通过后，归档 `fix-phone-camera-pairing-code`。
- 归档后运行 `openspec validate --specs` 检查主 spec。
