# Proposal

## Why

配置 UI 的枚举值此前显示原始值 `review_items`，修复时仅补充了 en/zh-CN 的 `recordExportChapters` 文案，其他语言仍缺少翻译；不同配置枚举的术语也与现有“核查/复核”等表达不完全一致。需要建立配置枚举本地化覆盖、缺失 key 检测与统一术语策略，避免后续新增枚举再次暴露原始值。

## What Changes

- 定义配置枚举本地化 key 命名规范与语言回退规则，英文作为必填基线，缺失翻译时不得直接显示原始枚举值（除非明确设计）。
- 补齐现有 `recordExportChapters` 等配置枚举在所有已支持语言中的翻译覆盖，统一中文术语。
- 扩展 i18n 检查或配置 schema 检查，能发现配置枚举缺失本地化 key 或未配置 `enumI18nPrefix`。
- 增加配置表单渲染测试/E2E，验证本地化选项显示与语言切换。

## Capabilities

### New Capabilities

- `config-option-localization`: 定义配置界面枚举选项的本地化覆盖、回退、术语与校验行为。

## Impact

- 前端：`web/src/components/config-form/section-configs/`、`theme/widgets/SelectWidget.tsx`、`web/public/locales/*/views/settings.json`、i18n 检查脚本。
- 工具链：可能扩展 `npm run lint`/i18n 校验或新增测试。
- 文档：配置贡献与翻译约定说明。
