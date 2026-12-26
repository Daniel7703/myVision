# Proposal

## Why

画面隐私目前只有一个自定义设置页：全局范围无法编辑，摄像头范围保存时会把全部字段写入摄像头，之后全局默认的改动不再对该摄像头生效。目标检测等配置已经用通用配置表单提供了全局页和摄像头页，摄像头页显示生效值、只保存用户改动的字段，未改动的字段持续回退到全局默认。画面隐私需要同样的拆分和兜底行为，避免全局默认被一次保存固化，也让两个页面的操作方式与目标检测保持一致。

## What Changes

- 为 `frame_privacy` 提供带类型的配置模型，使 JSON Schema 能驱动通用配置表单；现有校验规则、拒绝行为与错误信息保持不变。
- 新增全局"画面隐私"设置页和摄像头级"画面隐私"设置页，两者都使用与目标检测相同的通用配置表单机制，并进入对应的设置菜单分组。
- 摄像头页显示生效值（全局兜底）并标出被摄像头覆盖的字段；保存时只写入用户改动的字段；用户可以把单个字段恢复为全局默认，恢复后该字段继续跟随全局。
- 兜底规则与目标检测保持一致：摄像头显式设置优先，未显式设置的字段逐字段回退到全局，全局未设置的字段回退到内置默认；`params` 与 `surfaces` 整体替换，不逐键合并。
- 变换种类与各类型的参数来自运行时注册表，表单用自定义字段呈现，不依赖静态枚举。
- 运行时状态展示调整：全局页仅在配置表单下方显示无法转换的路径，不显示摄像头状态卡片；摄像头页不显示摄像头状态卡片；状态接口保持兼容。
- 移除现有自定义页面中的编辑表单，状态展示部分迁移到通用表单的附加区。
- 非 BREAKING：已有 YAML 配置键、`GET /frame_privacy` 状态接口的路径与响应结构保持不变。

## Capabilities

### New Capabilities
- 无

### Modified Capabilities
- `frame-privacy-transform`: 补充全局与摄像头两级设置页面、摄像头页的生效值与覆盖标识、只保存改动字段、恢复为全局默认、运行时状态展示的调整，以及与目标检测一致的兜底规则。

## Impact

- 后端：`myVision/config/frame_privacy.py`、`myVision/config/config.py`、`myVision/config/camera/camera.py`、`myVision/api/app.py`（摄像头生效值与 `base_config`）、`myVision/config/profile_manager.py`（是否纳入配置档案）。
- 前端：`web/src/pages/Settings.tsx`、`web/src/types/settings.ts`、`web/src/components/config-form/sectionConfigs.ts`、新增 `section-configs/frame_privacy.ts`、自定义字段、状态附加区、`web/src/views/settings/FramePrivacyView.tsx`、`web/src/utils/configUtil.ts`。
- 文案：`web/public/locales/{en,zh-CN}/config/{global,cameras}.json`（由脚本生成）与 `views/settings.json`。
- 文档：`docs/docs/configuration/frame_privacy.md`。
- 测试：`myVision/test/test_frame_privacy_config.py`、`myVision/test/http_api/test_http_frame_privacy.py`、前端 E2E 与 mock 数据。
- 风险：类型化模型可能改变校验时机与错误信息，需要保证拒绝行为和可读错误与现状一致；自定义字段的保存必须走"只写改动字段"的路径，否则兜底会再次失效。
