# Spec Delta

## MODIFIED Requirements

### Requirement: 选择活动场景后填充提示词

配置界面 SHALL 在用户选定活动场景后，把该场景解析出的提示词正文填入「活动上下文提示词」文本框，使用户可以直接编辑或使用。场景正文 MUST 来自后端模板定义或当前表单中的自定义场景条目，前端 MUST NOT 复制或改写正文。

#### Scenario: 选中内置场景后填充提示词

- **WHEN** 用户在下拉中选择任一内置活动场景，且提示词文本框为空
- **THEN** 提示词文本框 MUST 立即填入该场景的提示词正文
- **AND** 填入内容 MUST 与 `myVision/activity_contexts.py` 中该场景的正文一致
- **AND** 用户 MUST 能在保存前直接修改填入内容

#### Scenario: 选中自定义场景后填充提示词

- **WHEN** 用户选择 `activity_context_templates` 中定义的自定义场景名，且提示词文本框为空
- **THEN** 提示词文本框 MUST 填入该自定义条目填写的提示词正文

#### Scenario: 提示词文本框已有内容时先确认

- **WHEN** 用户改选另一个活动场景，且提示词文本框已有非空内容
- **THEN** 界面 MUST 先弹出确认对话框，说明将用新场景的提示词覆盖当前内容
- **AND** 用户确认后 MUST 覆盖文本框内容
- **AND** 用户取消后文本框内容 MUST 保持不变，活动场景取值 MUST 回退为改选前的场景

#### Scenario: 选中的场景没有可用提示词

- **WHEN** 选中的场景名既不是内置场景，也不在当前自定义场景中
- **THEN** 提示词文本框 MUST 保持原值不被清空
- **AND** 界面 MUST 提示该场景尚未定义提示词

#### Scenario: 填充只改动表单数据

- **WHEN** 用户选中场景并接受填充
- **THEN** 改动 MUST 只写入当前表单的 `activity_context_prompt` 字段
- **AND** MUST NOT 自动保存配置，也 MUST NOT 改写 `activity_context_templates` 中的场景正文

#### Scenario: 相机级与全局行为一致

- **WHEN** 用户在相机级 review 配置中选择活动场景
- **THEN** 填充行为 MUST 与全局配置一致
- **AND** 只影响该相机的表单数据
