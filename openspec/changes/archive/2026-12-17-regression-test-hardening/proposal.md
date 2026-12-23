# Proposal

## Why

近期多项修复（附件上传数据库绑定、检测帧率默认 5、本地视频实时音频与字幕同步、Token Plan ASR、配置枚举本地化、TrackingDetails 无录像状态、HLS 默认音频策略等）主要依赖手工验证和局部测试，部分场景仍缺少自动化回归测试，例如无录像事件 E2E、配置枚举本地化 UI、应用启动模型绑定和音频模型准备。修复速度快但回归保障不足，容易在后续迭代再次出现同类问题。

## What Changes

- 为近期每类修复补充针对性自动化测试：后端单测、HTTP/配置测试、Sidecar 测试、前端组件/单测与 Playwright E2E。
- 建立前后端、sidecar 与 E2E 的分层验证清单和统一命令，确保新增修复必须附带回归测试。
- 为关键外部依赖和浏览器行为提供确定性 mock/fixture（视频、音频、网络错误、配置 schema、录制服务）。
- 增加 CI 友好检查（lint、typecheck、OpenSpec strict、diff check）与失败定位日志。

## Capabilities

### New Capabilities

- `regression-test-coverage`: 定义近期关键行为与缺陷修复的回归测试覆盖、测试分层与验证基线要求。

## Impact

- 后端测试：`myVision/test/`、`myVision/test/http_api/`、数据库初始化与附件测试。
- Sidecar 测试：`docker/chat-agent/tests/`。
- 前端与 E2E：`web/e2e/specs/`、组件/单元测试、Playwright fixture 与 mock。
- 文档与脚本：测试命令说明、CI 校验清单。
