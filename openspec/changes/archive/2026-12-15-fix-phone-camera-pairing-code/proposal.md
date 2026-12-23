# Proposal

## Why

手机摄像头创建失败、配置回滚或手动修改 `config.yml` 后，状态文件、`cameras` 配置和 `go2rtc.streams` 可能各自留下不一致的数据。当前环境中 `phone` 只存在于状态文件和空的 go2rtc stream 中，`cameras.phone` 已缺失，导致管理界面仍显示该条目，但点击“重新配对”时接口返回 409 `Phone camera phone is not configured`，前端统一提示“无法生成配对码”。同时，用同名重新添加会被残留的 go2rtc stream 拒绝为“已存在”，用户没有可操作的自助恢复路径。

## What Changes

- 增加手机摄像头配置一致性检查：以 `cameras`、`go2rtc.streams` 和状态文件为准，识别完整、缺少 camera 配置、缺少 stream、仅有孤立 stream 等状态。
- 重新配对接口 SHALL 在状态存在且 go2rtc stream 为空时自动补齐缺失的手机摄像头配置，再签发配对码；无法安全恢复时返回稳定错误码和明确原因，而不是笼统的 409。
- 创建接口 SHALL 复用或清理同名的孤立空 go2rtc stream，使失败后重新添加可以成功；真实摄像头同名冲突仍返回名称冲突。
- 管理界面 SHALL 标记“配置缺失”的手机摄像头，提供“修复并重新配对”或删除操作，并显示可操作错误，不得把失败只显示为“无法生成配对码”。
- 补充后端单元/接口测试、前端向导 E2E，并在开发环境执行一次真实创建、获取配对码、重新配对、删除的冒烟验证。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `phone-camera`: 修改配对、创建和生命周期要求，增加配置漂移时的恢复、孤儿 stream 处理和界面可操作错误提示。

## Impact

- 后端：`myVision/api/phone_camera.py`、`myVision/phone_camera/config.py`，必要时新增一致性检查模块；`myVision/test/http_api/test_http_phone_camera.py` 及手机摄像头相关单元测试。
- 前端：`web/src/components/settings/phone/PhoneCameraPanel.tsx`、`web/src/types/phoneCamera.ts`、`web/public/locales/{en,zh-CN}/views/settings.json`。`zh-Hant` 当前没有 `phoneCamera` 命名空间，本次不扩展补齐，继续使用英文回退。
- 测试：`web/e2e/specs/phone-camera.spec.ts` 或手机摄像头向导相关 E2E；开发环境真实 API 冒烟脚本。
- 配置/状态：`config/config.yml` 与 `config/.phone_camera_state.json` 的现有数据无需手工迁移，由接口在读取或重新配对时兼容处理。
