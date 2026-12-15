# language-settings Specification

## Purpose
规定语言设置界面的语言切换菜单使用共享键映射展示选项，并确保全部受支持语言的菜单标签覆盖完整且通过一致性检查的行为。

## Requirements
### Requirement: 语言菜单使用共享键映射

语言切换器 SHALL 通过 `languageUtil` 的共享映射解析菜单键，不得在组件内维护第二份特殊语言键映射。

#### Scenario: 特殊语言代码解析为菜单键

- **WHEN** 语言切换器渲染 `zh-CN`、`zh-Hant`、`pt-BR`、`nb-NO`、`yue-Hant` 或 `sr-Latn`
- **THEN** 菜单键分别解析为 `zhCN`、`zhHant`、`ptBR`、`nb`、`yue` 和 `srLatn`

#### Scenario: 新增语言只改一处映射

- **WHEN** 维护者为受支持语言新增或调整菜单键
- **THEN** 只需更新共享语言数据，语言切换器自动使用新映射
- **AND** 组件源码中不存在重复的特殊键映射表

### Requirement: 受支持语言的菜单标签覆盖完整

一致性检查 SHALL 遍历全部受支持语言，验证 `menu.language` 标签存在。缺少菜单键时检查 MUST 以非零状态失败，并指出语言代码与缺失键。设置页 `review.preferredLanguage` 标签 MAY 回退到英文语言名，但检查 MUST 报告哪些语言正在使用回退。

#### Scenario: 全部受支持语言通过菜单检查

- **WHEN** 34 个受支持语言的 `menu.language.<menuKey>` 都存在
- **THEN** 一致性检查成功退出，并报告已对齐的语言数量

#### Scenario: 某个语言缺少菜单标签

- **WHEN** 任一受支持语言缺少 `menu.language.<menuKey>`
- **THEN** 检查以非零状态失败
- **AND** 输出包含语言代码、缺失键和对应文件路径

#### Scenario: 设置页标签使用英文回退

- **WHEN** 某个受支持语言没有 `review.preferredLanguage` 标签
- **THEN** 设置页显示英文语言名作为回退
- **AND** 检查把该语言列入回退报告，而不是静默通过

