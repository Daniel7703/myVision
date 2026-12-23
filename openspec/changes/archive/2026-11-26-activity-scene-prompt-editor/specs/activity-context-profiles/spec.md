## ADDED Requirements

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

### Requirement: 提示词支持模型润色

配置界面 SHALL 在「活动上下文提示词」字段和每条自定义活动场景提示词字段的标题行右端提供「润色」图标按钮（仅图标，配可访问名称和悬停提示）。点击后 MUST 调用已配置的 chat 角色模型，按当前界面语言把提示词改写为结构化的 markdown，并把结果显示为只读预览，用户确认后才写入对应文本框。

#### Scenario: 润色按钮位置

- **WHEN** 用户查看「活动上下文提示词」或任一自定义活动场景的提示词字段
- **THEN** 该字段标题行右端 MUST 显示仅含图标的「润色」按钮
- **AND** 按钮 MUST 与字段标题垂直居中对齐
- **AND** 按钮 MUST 提供可访问名称和悬停提示
- **AND** 按钮 MUST 与该文本框一一对应，点击只处理所在文本框的内容

#### Scenario: 生成润色预览

- **WHEN** 用户点击「润色」且文本框内容非空
- **THEN** 系统 MUST 调用 chat 角色的模型
- **AND** 结果 MUST 以 markdown 渲染成只读预览显示在文本框下方
- **AND** 预览 MUST NOT 在用户确认前修改文本框内容

#### Scenario: 应用润色结果

- **WHEN** 用户在润色预览中选择应用
- **THEN** 文本框内容 MUST 替换为润色结果
- **AND** 改动 MUST 只写入当前表单字段，不自动保存

#### Scenario: 取消润色结果

- **WHEN** 用户在润色预览中选择取消
- **THEN** 文本框内容 MUST 保持不变
- **AND** 预览 MUST 被关闭

#### Scenario: 按界面语言生成

- **WHEN** 界面语言为简体中文
- **THEN** 润色结果 MUST 使用简体中文书写
- **AND** 界面语言为英文时结果 MUST 使用英文

#### Scenario: 文本框为空

- **WHEN** 用户点击「润色」且文本框没有内容
- **THEN** 系统 MUST NOT 发送请求
- **AND** 界面 MUST 提示先填写提示词

#### Scenario: 未配置 chat 角色或请求失败

- **WHEN** 没有配置 chat 角色的 GenAI 提供方，或请求失败
- **THEN** 界面 MUST 显示可读的失败提示
- **AND** 文本框内容 MUST 保持不变
- **AND** 请求进行中按钮 MUST 显示处理中状态并防止重复提交

### Requirement: 提示词文本框布局

配置界面 SHALL 让「活动上下文提示词」的文本框整宽显示并紧邻其字段标题下方，仅含图标的润色按钮位于字段标题行右端并与之垂直居中对齐，润色预览跟随该文本框排布，避免与字段说明或相邻字段错位。

#### Scenario: 提示词文本框紧邻标题

- **WHEN** 用户查看「活动上下文提示词」字段
- **THEN** 文本框 MUST 直接位于字段标题与说明之后
- **AND** 文本框 MUST 占满字段可用宽度
- **AND** 润色按钮 MUST 与字段标题同一行并垂直居中对齐

#### Scenario: 润色区域不挤压其他字段

- **WHEN** 润色预览出现或关闭
- **THEN** 预览 MUST 位于文本框下方并与其同宽
- **AND** MUST NOT 遮挡或横向挤压其他字段

## MODIFIED Requirements

### Requirement: 活动上下文相关文案随界面语言本地化

系统 SHALL 通过配置翻译机制提供「活动场景」「自定义活动场景」「活动上下文提示词」三个字段的标签和描述，以及自定义条目中「场景名」「上下文提示词」「润色」按钮的文案，并在配置界面按当前界面语言显示。

#### Scenario: 中文界面显示中文文案

- **WHEN** 界面语言为简体中文
- **THEN** 三个字段的标签与描述 MUST 显示为中文
- **AND** 自定义条目的输入标签与润色按钮 MUST 显示为中文
- **AND** MUST NOT 回退成英文

#### Scenario: 英文界面文案不固化模板清单

- **WHEN** 界面语言为英文
- **THEN** 三个字段的文案 MUST 来自英文翻译文件
- **AND** 描述 MUST NOT 枚举模板名清单，以免模板库变化后文案与实际选项不一致

#### Scenario: 内置模板名本地化

- **WHEN** 界面语言为简体中文
- **THEN** 列表中的每个内置模板名 MUST 显示对应的中文名称

#### Scenario: 自定义模板名原样显示

- **WHEN** 列表中的选项来自用户定义的自定义模板
- **THEN** 该项 MUST 显示用户定义的原名
- **AND** MUST NOT 显示缺失翻译时的占位文案

### Requirement: 配置界面用场景术语命名活动场景字段

配置界面 SHALL 把 `review.genai.activity_context` 显示为「活动场景」，把 `review.genai.activity_context_templates` 显示为「自定义活动场景」，把 `review.genai.activity_context_prompt` 显示为「活动上下文提示词」，并把自定义条目中的名称输入与提示词输入分别标注为「场景名」与「上下文提示词」。这些改动只影响界面文案，SHALL NOT 改变配置键、取值格式、校验规则或已保存的配置。

#### Scenario: 中文界面显示新的字段名

- **WHEN** 界面语言为简体中文并打开 review 的 GenAI 配置分区
- **THEN** `activity_context` 字段的标签 MUST 显示为「活动场景」
- **AND** `activity_context_templates` 字段的标签 MUST 显示为「自定义活动场景」
- **AND** `activity_context_prompt` 字段的标签 MUST 显示为「活动上下文提示词」
- **AND** MUST NOT 再显示「活动上下文」或「活动上下文模板」作为前两个字段的标签

#### Scenario: 自定义条目标注场景名与提示词

- **WHEN** 用户查看「自定义活动场景」中的任意一个条目
- **THEN** 名称输入的标签 MUST 显示为「场景名」
- **AND** 提示词输入的标签 MUST 显示为「上下文提示词」
- **AND** MUST NOT 显示通用的「键」或「值」作为这两个输入的标签

#### Scenario: 英文界面显示对应英文文案

- **WHEN** 界面语言为英文
- **THEN** 两个字段的标签 MUST 显示为 "Activity scene" 与 "Custom activity scenes"
- **AND** 提示词字段的标签 MUST 保持 "Activity context prompt"
- **AND** 自定义条目的标签 MUST 显示为 "Scene name" 与 "Context prompt"

#### Scenario: 配置键保持不变

- **WHEN** 用户在界面中保存 review 的 GenAI 配置
- **THEN** 写入配置的键 MUST 仍为 `activity_context`、`activity_context_templates`、`activity_context_prompt`
- **AND** MUST NOT 因为显示名改动而写入新的配置键

### Requirement: 自定义活动场景编辑器按卡片排版

配置界面 SHALL 把每个自定义活动场景渲染为独立的竖排卡片：场景名输入在上，上下文提示词文本框在下；提示词文本框 MUST 占满卡片宽度且默认高度不低于 8 行，卡片 MUST 与分区内其他提示词卡片使用一致的背景、圆角与内边距，以便长提示词可以完整阅读和编辑。

#### Scenario: 单条场景按竖排卡片呈现

- **WHEN** 用户查看「自定义活动场景」中的一个条目
- **THEN** 该条目 MUST 渲染为单独卡片，场景名在上、上下文提示词在下
- **AND** 场景名输入 MUST NOT 与提示词文本框左右并排

#### Scenario: 提示词文本框占满整行且为 8 行

- **WHEN** 用户查看或编辑任意一条自定义活动场景的提示词
- **THEN** 该文本框的宽度 MUST 占满卡片内容区
- **AND** 其初始可见高度 MUST 为 8 行文本

#### Scenario: 卡片外观与分区内提示词卡片一致

- **WHEN** 用户浏览 GenAI 配置分区中的自定义活动场景卡片
- **THEN** 卡片容器 MUST 使用该分区统一的卡片背景、圆角与内边距
- **AND** 提示词区域 MUST 使用整宽布局

#### Scenario: 多条场景互不影响

- **WHEN** 配置中存在多条自定义活动场景
- **THEN** 每条 MUST 渲染为各自独立的卡片
- **AND** 编辑其中一条的提示词 MUST NOT 改动其他条目的内容

#### Scenario: 新增与删除条目

- **WHEN** 用户新增或删除一条自定义活动场景
- **THEN** 界面 MUST 分别为该条目增加或移除一整张卡片
- **AND** 其余条目的内容 MUST 保持原样

### Requirement: GenAI 配置字段按场景阅读顺序排列

配置界面 SHALL 把 GenAI 字段按「活动场景」「活动上下文提示词」「额外关注事项」排列，并把「自定义活动场景」放在分区最底部，同时保持其他字段原有的相对顺序。

#### Scenario: 提示词紧跟活动场景

- **WHEN** 用户打开 review 的 GenAI 配置分区
- **THEN** 「活动上下文提示词」字段 MUST 紧跟在「活动场景」字段之后
- **AND** 页面 MUST NOT 在两者之间展示只读的提示词预览卡片

#### Scenario: 自定义活动场景位于最底部

- **WHEN** 用户浏览 GenAI 配置分区
- **THEN** 「自定义活动场景」字段 MUST 排在所有其他 GenAI 字段之后
- **AND** 其他字段 MUST 保持改动前的相对顺序

#### Scenario: 全局与相机配置顺序一致

- **WHEN** 用户分别打开全局配置与某个相机的 review 配置
- **THEN** 两个层级的 GenAI 字段 MUST 使用同一排列顺序

## REMOVED Requirements

### Requirement: 活动上下文模板内容在配置界面可见

**Reason**: 选择活动场景后提示词会直接填入「活动上下文提示词」文本框，只读预览卡片成为重复信息，同时打断字段阅读顺序。

**Migration**: 无配置迁移。模板正文仍由 `GET /api/genai/activity_contexts` 提供，仅改为在选择场景时填入提示词字段；已保存的 `activity_context_prompt` 保持不变。
