# Design

## Context

`SelectWidget` 读取 `ui:options.enumI18nPrefix` 并查询 `views/settings` 下的 key；`record.export.chapters` 最初没有配置前缀，导致显示 `review_items`。随后只补充 en/zh-CN 文案，仓库中其他语言文件没有新 key。配置 schema 来自 Pydantic 自动生成，配置 UI 需要更系统的枚举本地化检查。

## Goals / Non-Goals

**Goals:**

- 所有配置枚举在 UI 中有可读本地化选项。
- 缺少翻译时用基线英文回退，且检查能发现遗漏。
- 统一维护方式，减少逐个字段漏配前缀的问题。

**Non-Goals:**

- 不要求一次性人工翻译所有业务页面的非配置文案。
- 不修改 Pydantic 字段语义或配置结构。
- 不替换现有 react-i18next 方案。

## Decisions

1. 枚举字段在 section config 中统一配置 `enumI18nPrefix`，翻译 key 放在 `views/settings` 顶层命名空间下。
2. `SelectWidget` 在 `enumI18nOptional` 未开启时对缺失 key 使用英文基线或原始文本的明确回退；优先使用全局 fallback。
3. 增加脚本或测试枚举检查：从 config schema/section configs 收集前缀并在语言文件中校验 en 及项目声明的语言覆盖；可作为 `npm run lint` 一部分或独立测试。
4. 为 `recordExportChapters` 补齐所有语言文件的任务，并统一中文术语。

## Risks / Trade-offs

- 多语言翻译量大，可先保证英文基线 + 中文人工翻译，其余语言允许英文回退并由检查报告待翻译项。
- 自动枚举检查需要解析前端 section configs，可能随结构变化维护成本上升；测试可先从已有 prefix registry 校验。
- 回退逻辑可能与某些故意显示原始值的枚举冲突，需要显式 opt-out 标记。

## Migration Plan

1. 完善 SelectWidget 回退与检查脚本。
2. 补齐现有枚举（含 `recordExportChapters`）的翻译覆盖。
3. 在 lint/CI 中启用检查并修复历史遗漏。
