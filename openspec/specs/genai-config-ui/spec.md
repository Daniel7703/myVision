# genai-config-ui Specification

## Purpose
规定 GenAI 配置界面的语言选择、提示词润色、快速行为研判配置，以及提示词展示、编辑、校验、翻译与按钮交互等本地化行为。

## Requirements

### Requirement: 目标字幕提示支持模型润色

配置界面 SHALL 在 GenAI 对象配置的「字幕提示」（`objects.genai.prompt`）字段提供与「活动上下文提示词」一致的润色能力：字段标题行右端显示仅含图标的按钮并带可访问名称与悬停提示。点击后 MUST 调用已配置的 chat 角色模型，按当前界面语言把提示词改写为结构化 markdown，先把结果显示为只读预览，用户确认后才写入字段；空内容、未配置 chat 角色或请求失败时 MUST 给出可读提示。请求进行中 MUST 禁用按钮并防止重复提交。

#### Scenario: 润色按钮位置与状态

- **WHEN** 用户查看 GenAI 对象配置的「字幕提示」字段
- **THEN** 字段标题行右端 MUST 显示仅含图标的「润色」按钮
- **AND** 按钮 MUST 与标题垂直居中对齐，并提供可访问名称与悬停提示
- **AND** 请求进行中按钮 MUST 显示处理中状态且不可重复点击

#### Scenario: 生成并应用润色结果

- **WHEN** 用户点击「润色」且字幕提示内容非空
- **THEN** 系统 MUST 调用 chat 角色的模型，并按当前界面语言生成 markdown
- **AND** 结果 MUST 先以只读预览显示在文本框下方
- **AND** 用户选择应用后 MUST 用润色结果替换字幕提示内容，且不自动保存配置

#### Scenario: 取消润色结果

- **WHEN** 用户在预览中选择取消
- **THEN** 字幕提示内容 MUST 保持不变
- **AND** 预览 MUST 关闭

#### Scenario: 字幕提示为空

- **WHEN** 用户点击「润色」且字幕提示没有内容
- **THEN** 系统 MUST NOT 发送请求
- **AND** 界面 MUST 提示先填写提示词

#### Scenario: 未配置 chat 角色或请求失败

- **WHEN** 没有配置 chat 角色，或润色请求失败
- **THEN** 界面 MUST 显示可读的提示
- **AND** 字幕提示内容 MUST 保持不变

### Requirement: 首选语言以语言列表选择

配置界面 SHALL 把 review GenAI 的「首选语言」（`preferred_language`）呈现为下拉选择，选项 MUST 与界面语言设置使用同一份受支持语言集合，并按当前界面语言显示语言名称。选中值 MUST 以英文语言名写入配置，以保持 `Provide your answer in {preferred_language}` 提示词与既有 YAML 配置兼容；已保存但不在受支持列表中的值 MUST 继续出现在选项中且 MUST NOT 被静默改写。配置键与后端字符串类型 MUST 保持不变。

#### Scenario: 下拉列出受支持语言

- **WHEN** 用户打开 review 的 GenAI 配置分区
- **THEN** 「首选语言」MUST 以下拉列表呈现
- **AND** 选项 MUST 覆盖界面语言设置中可选的每一种语言
- **AND** 选项名称 MUST 按当前界面语言显示

#### Scenario: 按界面语言显示名称而不改变取值

- **WHEN** 用户把界面语言从中文切换为英文
- **THEN** 「首选语言」的选项名称 MUST 改为英文名称
- **AND** 已保存的 `preferred_language` 取值 MUST 保持不变

#### Scenario: 回显已保存的语言

- **WHEN** 已保存的 `preferred_language` 是受支持语言之一
- **THEN** 下拉 MUST 选中对应选项
- **AND** 表单 MUST NOT 静默改写该值

#### Scenario: 保留不在列表中的已保存值

- **WHEN** 已保存的 `preferred_language` 不在受支持语言列表中
- **THEN** 该值 MUST 作为一个额外选项保留并处于选中状态
- **AND** 用户 MUST 能继续保存该值

#### Scenario: 选择后写入英文语言名

- **WHEN** 用户在下拉中选择西班牙语
- **THEN** 写入表单的 `preferred_language` MUST 为英文语言名 `Spanish`
- **AND** 生成的 review 提示词 MUST 继续要求模型使用该语言回答

### Requirement: 回复风格选项随界面语言本地化

review GenAI 的「回复风格」下拉 SHALL 使用配置翻译文案显示 `default`、`natural`、`concise`、`detailed` 四个选项，MUST NOT 在中文界面显示原始枚举值。选择结果写入配置的枚举值 MUST 保持不变。

#### Scenario: 中文界面显示中文风格名称

- **WHEN** 界面语言为简体中文并打开「回复风格」下拉
- **THEN** 四个选项 MUST 显示对应的中文名称
- **AND** MUST NOT 显示 `default`、`natural`、`concise`、`detailed` 等原始值

#### Scenario: 英文界面显示英文风格名称

- **WHEN** 界面语言为英文并打开「回复风格」下拉
- **THEN** 四个选项 MUST 显示对应的英文名称

#### Scenario: 保存的枚举值不变

- **WHEN** 用户在「回复风格」中选择任一选项并保存
- **THEN** 配置中写入的值 MUST 仍是 `default`、`natural`、`concise` 或 `detailed` 之一
- **AND** 既有已保存的回复风格 MUST NOT 因文案改动而被改写

### Requirement: 润色请求使用稳定的英文语言名

润色请求 SHALL 使用与 `preferred_language` 存储约定一致的英文语言名，而不是界面语言代码；未知语言 SHALL 回退到原始代码。

#### Scenario: 中文界面发送英文语言名

- **WHEN** 当前界面语言为 `zh-CN` 且用户点击润色
- **THEN** 请求体中的 `language` 为 `Simplified Chinese`
- **AND** 活动上下文与目标字幕两种润色使用相同的语言名规则

#### Scenario: 未知语言回退

- **WHEN** 当前界面语言不在受支持语言列表中
- **THEN** 请求体发送该语言的原始代码，不发送空值

### Requirement: 润色按钮反映 chat 角色的加载与失败状态

润色按钮 SHALL 区分 chat 角色加载中、请求失败和未配置三种状态，并在不可用时给出可读原因或重试入口，而不是只显示禁用按钮。

#### Scenario: chat 角色加载中

- **WHEN** `/genai/roles` 请求尚未完成
- **THEN** 润色按钮处于禁用状态，并向用户表明正在加载模型信息

#### Scenario: chat 角色请求失败

- **WHEN** `/genai/roles` 请求失败
- **THEN** 用户看到失败原因和可重试的操作
- **AND** 界面不误报为「未配置 chat 角色」

#### Scenario: 未配置 chat 角色

- **WHEN** 请求成功但没有 chat 角色
- **THEN** 继续显示现有的「请为 chat 角色分配模型」提示

### Requirement: 润色组件的 i18n 命名空间可配置

润色组件 SHALL 允许调用方通过 `ui:options` 指定文案命名空间，默认保持 `views/settings`，以便在设置页以外复用而不丢失文案。

#### Scenario: 使用默认命名空间

- **WHEN** 调用方未设置 `polishI18nNamespace`
- **THEN** 润色、预览、应用、取消和错误提示继续从 `views/settings` 读取

#### Scenario: 覆盖命名空间

- **WHEN** 调用方将 `polishI18nNamespace` 设置为其他命名空间
- **THEN** 组件从该命名空间读取全部润色文案，不再依赖 `views/settings`

### Requirement: 语言选项的稳定性与一致性校验

首选语言的英文名称 SHALL 由稳定的静态映射提供，跨浏览器保持一致；项目 SHALL 通过自动化检查验证语言列表、界面标签、语言切换器键和英文名映射互相对齐。

#### Scenario: 不同浏览器得到相同保存值

- **WHEN** 用户在任意受支持浏览器中选择同一个语言
- **THEN** 保存到 `preferred_language` 的英文名称相同，不随 `Intl.DisplayNames` 的实现差异变化

#### Scenario: 缺少语言标签或映射

- **WHEN** 新增受支持语言但未补齐 `views/settings` 标签、`menu.language` 键或英文名映射
- **THEN** 一致性检查失败并指出缺失的语言代码或键

#### Scenario: 列表外的已保存值

- **WHEN** 配置中存在不在受支持列表中的已保存语言
- **THEN** 该值仍作为额外选项保留，且不参与一致性校验的缺失判定

### Requirement: 润色结果与源文本保持一致

润色预览 SHALL 绑定生成该预览时的源文本。源文本被修改或用户发起新的润色后，旧预览 MUST 立即失效，且不得被应用到新文本上。

#### Scenario: 编辑文本后旧预览失效

- **WHEN** 用户润色提示词后继续修改文本框内容
- **THEN** 旧预览被清除或标记为已过期
- **AND** Apply 不可用，或应用前要求重新润色

#### Scenario: 发起新的润色

- **WHEN** 文本已经变化且用户再次点击润色
- **THEN** 之前的预览被清除，加载完成后只显示针对当前文本的新结果

#### Scenario: 预览与当前文本一致时应用

- **WHEN** 预览对应的源文本与文本框当前内容完全一致
- **THEN** 用户可以把预览应用到文本框

### Requirement: 润色请求的超时反馈

`POST /genai/polish` SHALL 在超过有界等待时间后以可读错误结束，不得无限占用请求线程。前端 SHALL 结束加载状态，显示超时原因，并允许用户重试。

#### Scenario: 润色请求超时

- **WHEN** 润色请求超过配置的等待上限仍未返回
- **THEN** 前端停止加载状态并显示超时提示
- **AND** 用户可以直接重试，不需要刷新页面

#### Scenario: 超时后不覆盖文本

- **WHEN** 超时发生且文本框内容在此期间被修改
- **THEN** 迟到的响应或错误不会覆盖用户当前文本

### Requirement: 快速行为研判配置字段与默认值

配置界面 SHALL 在 Review 的 GenAI 分区提供快速行为研判配置，写入 `review.genai.fast_triage`。字段 MUST 包含启用开关、限制区域、复核通知开关、间隔秒数、最大尝试次数和模型超时；默认值 MUST 分别为关闭、空列表、关闭、5 秒、5 次和 10 秒。间隔秒数、最大尝试次数和模型超时 MUST 使用可键入的数字输入框，不得使用滑块；界面 MUST 在对应字段旁展示允许的数值范围说明（间隔 1 到 3600 秒、最大尝试次数 1 到 20、模型超时 1 到 60 秒）。间隔与模型超时以秒为单位；最大尝试次数包含首次尝试，1 表示不重试。相机级限制区域 MUST 以该相机已定义的区域作为多选项，空选择表示不限制区域。所有标签与帮助文案 MUST 使用现有 i18n 机制，不得硬编码在组件中。

#### Scenario: 显示默认配置

- **WHEN** 用户打开尚未配置快速行为研判的 Review GenAI 分区
- **THEN** 启用开关 MUST 处于关闭状态
- **AND** 限制区域 MUST 为空
- **AND** 复核通知开关 MUST 处于关闭状态
- **AND** 间隔秒数 MUST 为 5
- **AND** 最大尝试次数 MUST 为 5
- **AND** 模型超时 MUST 为 10 秒
- **AND** 间隔秒数、最大尝试次数和模型超时 MUST 渲染为可键入的数字输入框
- **AND** 界面 MUST 显示各自的允许数值范围

#### Scenario: 输入数值并显示范围说明

- **WHEN** 用户查看或编辑间隔秒数、最大尝试次数或模型超时字段
- **THEN** 这些字段 MUST 接受直接键入的整数值
- **AND** 每个字段 MUST 显示其允许范围：间隔 1 到 3600 秒、最大尝试次数 1 到 20、模型超时 1 到 60 秒

#### Scenario: 选择限制区域

- **WHEN** 用户在相机配置中打开限制区域选择
- **THEN** 选项 MUST 来自该相机已定义的区域
- **AND** 选中的区域 MUST 以字符串列表写入 `review.genai.fast_triage.required_zones`

#### Scenario: 清空限制区域

- **WHEN** 用户取消选择全部限制区域
- **THEN** 系统 MUST 保存空列表
- **AND** 界面 MUST 说明空列表表示任何区域都可触发

#### Scenario: 修改重试参数

- **WHEN** 用户修改间隔秒数、最大尝试次数或模型超时
- **THEN** 界面 MUST 说明间隔和模型超时以秒为单位
- **AND** MUST 说明间隔是同一相机两次快速研判启动之间的最小间隔
- **AND** MUST 说明最大尝试次数包含首次尝试，1 表示不重试

#### Scenario: 保存配置

- **WHEN** 用户修改快速行为研判字段并保存
- **THEN** 启用状态、区域、通知开关、间隔秒数、最大尝试次数和模型超时 MUST 写入对应配置键
- **AND** 既有 Review GenAI 配置 MUST 保持不变

### Requirement: 快速行为研判配置校验与字段约束

配置界面 SHALL 校验快速行为研判配置：间隔秒数 MUST 为 1 到 3600 的整数；最大尝试次数 MUST 为 1 到 20 的整数；模型超时 MUST 为 1 到 60 的整数；限制区域 MUST 只接受非空字符串。启用快速行为研判但缺少 descriptions 模型时，界面 MUST 显示可读警告，但 MUST NOT 阻止用户保存其他配置。启用通知时，界面 MUST 说明通知只用于 alert 级别且需要复核的结果。

#### Scenario: 间隔秒数越界

- **WHEN** 用户输入小于 1、非整数或大于 3600 的间隔秒数
- **THEN** 界面 MUST 显示校验错误
- **AND** MUST NOT 保存该无效值

#### Scenario: 重试参数越界

- **WHEN** 用户输入不在允许范围内的最大尝试次数或模型超时
- **THEN** 界面 MUST 显示对应的校验错误
- **AND** MUST NOT 保存该无效值

#### Scenario: 配置组合不需要总预算

- **WHEN** 用户同时配置合法的间隔秒数和模型超时
- **THEN** 界面 MUST 允许保存该组合
- **AND** MUST NOT 要求配置总预算字段或校验两者之间的大小关系

#### Scenario: 缺少 descriptions 模型

- **WHEN** 用户启用快速行为研判但没有配置 descriptions 模型
- **THEN** 界面 MUST 显示可读警告
- **AND** 用户仍 MUST 能保存配置

#### Scenario: 通知说明

- **WHEN** 用户查看复核通知开关
- **THEN** 界面 MUST 说明它只影响 alert 级别且 `needs_review` 为真的快速研判结果
- **AND** MUST 说明该通知不会创建新的告警

#### Scenario: 配置文案国际化

- **WHEN** 用户切换界面语言
- **THEN** 快速行为研判的字段标签、帮助文本、校验错误和警告 MUST 使用对应语言
- **AND** MUST NOT 回退为硬编码英文或原始配置键名

### Requirement: 快速研判内置提示词展示

配置界面 SHALL 在快速行为研判设置中用一个合并编辑器展示当前生效的提示词：存在自定义提示词时显示自定义内容，否则显示后端内置模板。界面 MUST 明确当前使用内置还是自定义提示词，并展示受支持变量及含义。内置模板 MUST 从只读接口获取，MUST NOT 在前端复制维护。内置模板 SHALL 体现危险行为或现象识别、正常活动不报告和非穷尽示例，并说明标题必须清晰直接、不得使用模糊前缀。

#### Scenario: 默认展示内置提示词

- **WHEN** 用户打开尚未配置自定义提示词的快速行为研判设置
- **THEN** 合并编辑器 MUST 直接显示从后端获取的内置提示词模板
- **AND** 界面 MUST 说明当前使用内置提示词
- **AND** MUST NOT 再要求用户先把内置模板复制到另一个编辑框

#### Scenario: 展示已保存的自定义提示词

- **WHEN** 用户打开已配置自定义提示词的快速行为研判设置
- **THEN** 合并编辑器 MUST 显示已保存的自定义内容
- **AND** 界面 MUST 说明当前使用自定义提示词

#### Scenario: 展示可用变量

- **WHEN** 用户查看快速研判提示词编辑器
- **THEN** 界面 MUST 列出摄像头、Review 开始时间、区域、人数、帧时间和首选语言等可用变量
- **AND** MUST 说明未知变量会保持原样

#### Scenario: 模板内容体现危险行为或现象识别

- **WHEN** 用户查看内置提示词内容
- **THEN** 模板 MUST 说明只报告危险行为或现象，不限于固定分类
- **AND** 模板中的示例 MUST 明确为非穷尽参考，例如翻越围栏、逃票、打架、摔倒、人群聚集骚乱、着火、爆炸
- **AND** 模板 MUST 说明正常行走、站立、交谈、排队、正常车辆通行等正常活动不得报告
- **AND** 模板 MUST 要求直接、具体的标题并禁止模糊标题前缀

#### Scenario: 模板加载中

- **WHEN** 内置提示词请求尚未完成
- **THEN** 界面 MUST 显示加载状态
- **AND** 已保存的自定义提示词 MUST 仍可显示和编辑
- **AND** MUST NOT 把空模板误显示为内置提示词为空

#### Scenario: 模板加载失败

- **WHEN** 内置提示词请求失败
- **THEN** 界面 MUST 显示可读错误和重试操作
- **AND** 用户仍 MUST 能编辑和保存自定义提示词及其他快速研判配置
- **AND** MUST NOT 因加载失败而阻止保存

### Requirement: 快速研判自定义提示词编辑

配置界面 SHALL 通过同一个合并编辑器编辑快速研判提示词，保存时写入 `review.genai.fast_triage.prompt`。用户 SHALL 能直接修改当前显示的内置或自定义内容并保存；恢复按钮 MUST 清除自定义覆盖并重新显示内置模板。编辑、恢复和清空 MUST 只修改表单，MUST NOT 自动保存；保存后 MUST 只影响后续研判尝试。界面 MUST 说明快速研判弹窗只展示标题、描述、评分和风险等级，自定义提示词仍需保留危险行为识别、正常活动排除、清晰标题和可见依据等约束。

#### Scenario: 以内置提示词为起点

- **WHEN** 用户打开尚未配置自定义提示词的快速行为研判设置
- **THEN** 合并编辑器 MUST 已经以内置模板作为可编辑起点
- **AND** 用户 MUST 能直接修改并保存
- **AND** MUST NOT 需要额外点击复制按钮

#### Scenario: 直接编辑内置内容并保存

- **WHEN** 用户在没有自定义提示词时修改合并编辑器中的内置内容并保存
- **THEN** 表单 MUST 把修改后的完整文本写入 `review.genai.fast_triage.prompt`
- **AND** 后续研判 MUST 使用该自定义文本
- **AND** 界面 MUST 说明当前使用自定义提示词

#### Scenario: 编辑并保存自定义提示词

- **WHEN** 用户修改已有的自定义提示词并保存配置
- **THEN** 表单 MUST 把完整文本写入 `review.genai.fast_triage.prompt`
- **AND** 其他快速研判字段和 Review GenAI 配置 MUST 保持不变

#### Scenario: 自定义提示词替换提示

- **WHEN** 用户填写自定义提示词
- **THEN** 界面 MUST 说明该内容会完整替换内置提示词
- **AND** MUST 说明快速研判弹窗只展示标题、描述、评分和风险等级，`behaviors` 不作为独立字段展示
- **AND** SHOULD 提醒用户自行保留“仅报告危险行为或现象”“正常活动不报告”、清晰标题、可见依据和需要人工复核等说明
- **AND** 系统 MUST NOT 在发送时静默追加内置规则

#### Scenario: 恢复系统原始内置提示词

- **WHEN** 用户点击“恢复系统原始内置提示词”
- **THEN** 合并编辑器 MUST 重新显示内置模板
- **AND** 表单中的自定义提示词 MUST 被清除
- **AND** 界面 MUST 说明当前使用内置提示词
- **AND** MUST NOT 自动保存配置

#### Scenario: 恢复后保存

- **WHEN** 用户点击恢复按钮并保存配置
- **THEN** `review.genai.fast_triage.prompt` MUST 保存为空值或未设置
- **AND** 后续研判 MUST 使用内置提示词

#### Scenario: 清空恢复内置提示词

- **WHEN** 用户清空编辑器内容并保存
- **THEN** 配置 MUST 保存为空值或未设置
- **AND** 后续研判 MUST 使用内置提示词
- **AND** 界面 MUST 重新说明当前使用内置提示词

#### Scenario: 保存后不重跑当前 Review

- **WHEN** 用户保存新的自定义提示词
- **THEN** 界面 MUST NOT 自动重新研判已有 Review
- **AND** 新提示词 MUST 从后续尝试开始生效

#### Scenario: 文案国际化

- **WHEN** 用户切换界面语言
- **THEN** 提示词展示、编辑、恢复、翻译、变量说明和错误提示 MUST 使用对应语言
- **AND** MUST NOT 回退为硬编码英文或原始配置键名

### Requirement: 快速研判提示词校验

配置界面 SHALL 校验自定义提示词：去除首尾空白后为空时按使用内置提示词处理；长度 MUST NOT 超过 20000 个字符。校验失败时 MUST 显示可读错误并阻止保存该字段，但 MUST NOT 阻止用户修正后继续编辑。

#### Scenario: 仅含空白

- **WHEN** 用户只输入空格、换行或制表符并保存
- **THEN** 界面 MUST 把该值视为空
- **AND** 后续研判 MUST 使用内置提示词

#### Scenario: 超过长度上限

- **WHEN** 自定义提示词超过 20000 个字符
- **THEN** 界面 MUST 显示长度校验错误
- **AND** MUST NOT 保存该无效值
- **AND** 用户 MUST 能继续编辑并缩短内容

#### Scenario: 修正后保存

- **WHEN** 用户把超长或无效内容修改为合法内容
- **THEN** 校验错误 MUST 消失
- **AND** 用户 MUST 能正常保存配置

### Requirement: 快速研判提示词本地化翻译

配置界面 SHALL 在快速研判提示词编辑器中提供“转换成本地语言”操作。点击后 MUST 使用已配置的 chat 角色模型，把当前编辑器内容翻译为当前界面语言，并保留变量、结构、阈值和规则。结果 MUST 先显示为预览，用户确认后才写入编辑器，且 MUST NOT 自动保存。请求中 MUST 禁用按钮并防止重复提交；空内容、未配置 chat 角色、结果缺少变量、超过 20000 字符、超时或失败 MUST 给出可读提示并保持原内容。

#### Scenario: 翻译成功并应用

- **WHEN** 用户点击“转换成本地语言”且编辑器包含提示词
- **THEN** 系统 MUST 使用 chat 角色模型翻译当前编辑器内容
- **AND** 界面 MUST 先显示翻译结果预览
- **AND** 用户确认后编辑器 MUST 使用翻译结果，并标记表单已修改
- **AND** MUST NOT 自动保存配置

#### Scenario: 跟随界面语言

- **WHEN** 用户把界面语言从简体中文切换为英文后点击翻译
- **THEN** 翻译目标 MUST 从中文变为英文
- **AND** MUST NOT 依赖 Review 的首选语言配置

#### Scenario: 保留变量

- **WHEN** 翻译结果包含摄像头、Review 开始时间、区域、人数、帧时间或首选语言变量
- **THEN** 每个变量 MUST 保持原有名称和 `$` 前缀
- **AND** MUST NOT 翻译变量名或把变量替换成具体值

#### Scenario: 翻译结果缺少变量

- **WHEN** 翻译结果缺少源文本中的任一变量
- **THEN** 系统 MUST NOT 把结果写入编辑器
- **AND** 界面 MUST 显示可读错误
- **AND** 编辑器内容 MUST 保持不变

#### Scenario: 内容为空

- **WHEN** 用户点击翻译但编辑器没有内容
- **THEN** 系统 MUST NOT 发送请求
- **AND** 界面 MUST 提示先填写提示词

#### Scenario: 未配置 chat 角色

- **WHEN** 没有为 chat 角色分配模型
- **THEN** 系统 MUST NOT 发送请求
- **AND** 界面 MUST 显示可读提示
- **AND** 用户仍 MUST 能手动编辑和保存提示词

#### Scenario: 请求失败或超时

- **WHEN** 翻译请求失败或超时
- **THEN** 界面 MUST 显示可读错误
- **AND** 编辑器内容 MUST 保持不变
- **AND** 用户 MUST 能重试或继续手动编辑

#### Scenario: 翻译结果超过长度上限

- **WHEN** 翻译结果超过 20000 个字符
- **THEN** 系统 MUST NOT 把结果写入编辑器
- **AND** 界面 MUST 显示长度错误
- **AND** 用户 MUST 能继续编辑原内容

#### Scenario: 请求进行中防止重复提交

- **WHEN** 翻译请求正在进行
- **THEN** 翻译按钮 MUST 显示处理中状态并禁用
- **AND** 系统 MUST NOT 发送重复请求

#### Scenario: 翻译后继续编辑并保存

- **WHEN** 用户应用翻译结果后继续修改并保存配置
- **THEN** 表单 MUST 把修改后的完整文本写入 `review.genai.fast_triage.prompt`
- **AND** 翻译操作本身 MUST NOT 已经保存过配置

### Requirement: 快速研判提示词操作按钮仅显示图标

快速研判提示词编辑器中的操作按钮 SHALL 只显示图标，MUST NOT 显示可见文字标题。适用操作包括翻译、恢复系统内置提示词、模板加载失败重试，以及翻译预览的应用和取消。每个图标按钮 MUST 提供可访问名称和悬停提示，说明对应操作；按钮的启用、禁用、处理中和错误行为 MUST 与文字按钮版本一致。图标 MUST 使用项目现有图标库并保持足够点击区域。

#### Scenario: 翻译和恢复仅显示图标

- **WHEN** 用户查看快速研判提示词编辑器操作区
- **THEN** 翻译和恢复按钮 MUST 只显示图标
- **AND** MUST NOT 包含可见文字节点
- **AND** 每个按钮 MUST 提供可访问名称和悬停提示

#### Scenario: 重试仅显示图标

- **WHEN** 内置模板加载失败
- **THEN** 重试按钮 MUST 只显示图标
- **AND** MUST 提供可访问名称和悬停提示
- **AND** 点击后 MUST 重新加载内置模板

#### Scenario: 预览操作仅显示图标

- **WHEN** 翻译结果预览显示
- **THEN** 应用和取消按钮 MUST 只显示图标
- **AND** MUST 分别提供可访问名称和悬停提示
- **AND** 点击行为 MUST 与应用或取消文字按钮版本一致

#### Scenario: 处理中和禁用状态

- **WHEN** 翻译请求进行中或按钮不可用
- **THEN** 图标按钮 MUST 显示处理中或禁用状态
- **AND** MUST NOT 显示文字加载文案
- **AND** MUST 保留可访问名称

#### Scenario: 键盘和屏幕阅读器可访问

- **WHEN** 用户使用键盘或屏幕阅读器操作编辑器
- **THEN** 每个图标按钮 MUST 可获得焦点
- **AND** MUST 播报可访问名称
- **AND** 聚焦或悬停时 MUST 显示对应操作提示

#### Scenario: 图标按钮功能不变

- **WHEN** 用户通过图标按钮执行翻译、恢复、重试、应用或取消
- **THEN** 行为 MUST 与文字按钮版本一致
- **AND** MUST NOT 自动保存配置

### Requirement: 已保存 GenAI 条目加载后保持洁净

GenAI 配置分区加载已保存的提供方条目时，表单 SHALL 以保存值为基线。可选字段由 schema 补齐默认值本身 MUST NOT 使分区显示未保存更改，延迟到达的活动场景目录也 MUST NOT 在用户未操作时自动改写空白提示词并触发未保存状态。当前提供方能力无法确认的已保存角色 MUST 保持选中且 MUST NOT 在加载时被自动删除，只有用户实际修改字段后才进入未保存状态。

#### Scenario: 加载无法确认角色的已保存条目

- **GIVEN** 配置中已保存一个提供方条目，包含该提供方能力无法确认的角色
- **WHEN** 用户打开 GenAI 配置分区
- **THEN** 该已保存角色 MUST 保持选中
- **AND** 分区 MUST NOT 显示未保存更改提示

#### Scenario: 空白活动提示词加载后保持空白

- **GIVEN** 配置中已保存活动场景且活动上下文提示词为空
- **WHEN** 用户打开 Review 的 GenAI 配置分区并等待活动场景目录返回
- **THEN** 活动上下文提示词 MUST 保持空白
- **AND** 分区 MUST NOT 显示未保存更改提示

#### Scenario: 实际修改后才标记未保存

- **GIVEN** GenAI 配置分区已加载已保存条目且处于洁净状态
- **WHEN** 用户修改任一字段
- **THEN** 分区 MUST 显示未保存更改提示

### Requirement: 配置下拉选项在桌面端与移动端可稳定选择

配置界面中基于下拉选择的选项 SHALL 在展开后停止移动并可被点击选择，覆盖长选项列表与异步加载选项的场景。异步加载目录完成后，选项 MUST 出现在移动端视口可点击区域；选择结果 MUST 正确写入配置表单。

#### Scenario: 长语言列表选择语言

- **GIVEN** 用户打开首选语言下拉，列表包含多种界面语言
- **WHEN** 用户选择目标语言选项
- **THEN** 选项 MUST 可被点击选择
- **AND** 表单 MUST 写入该语言的英文名称

#### Scenario: 移动端选择延迟加载的活动场景

- **GIVEN** 移动端视口打开活动场景下拉，目录请求尚未返回
- **WHEN** 目录返回后用户选择其中一个场景
- **THEN** 该选项 MUST 位于可点击的视口区域内
- **AND** 选择结果 MUST 正确写入活动场景字段
