## ADDED Requirements

### Requirement: 活动上下文模板内容在配置界面可见

配置界面 MUST 在活动上下文选择器旁展示当前选中模板实际使用的提示词文本与默认关注事项。展示内容 MUST 来自后端模板定义，不得在前端复制或改写模板正文；切换选择时 MUST 立即更新，且无需先保存。预览为只读，MUST NOT 修改表单数据或已保存的配置。

#### Scenario: 选中内置模板后显示提示词

- **WHEN** 用户在配置界面选择任一内置活动上下文模板
- **THEN** 选择器下方显示该模板的名称、提示词正文与默认关注事项
- **AND** 显示内容与 `myVision/activity_contexts.py` 中该模板的常量一致

#### Scenario: 选中自定义模板后显示自定义提示词

- **WHEN** 用户选择 `activity_context_templates` 中定义的自定义模板名
- **THEN** 预览显示该自定义条目填写的提示词文本

#### Scenario: 引用未定义的自定义模板名

- **WHEN** 当前 `activity_context` 的取值既不是内置模板名，也不在 `activity_context_templates` 中
- **THEN** 预览提示该名字尚未定义提示词，而不是显示空白

#### Scenario: 自定义提示词覆盖模板正文

- **WHEN** `activity_context_prompt` 非空
- **THEN** 预览说明该自定义提示词优先生效，模板正文不会直接发送给生成式 AI
- **AND** 已保存的 `activity_context_prompt` 取值保持不变

#### Scenario: 切换模板实时更新

- **WHEN** 用户在下拉中改选另一个模板但尚未保存
- **THEN** 预览立即显示新模板的内容

#### Scenario: 未选择活动上下文

- **WHEN** `activity_context` 为空
- **THEN** 预览不展示模板内容

#### Scenario: 读取模板目录需要身份认证

- **WHEN** 未认证的客户端请求 `GET /api/genai/activity_contexts`
- **THEN** 请求被拒绝，不返回模板内容
