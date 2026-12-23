# activity-context-profiles Specification

## Purpose

规定 GenAI review 分析所使用的活动上下文如何按场景命名、选择与解析，使同一套部署可以针对住宅室外、室内办公、室内家居、零售、停车场、仓库等不同场景使用各自贴合的活动判定口径，同时保留用自由文本覆盖的能力。
## Requirements
### Requirement: 活动上下文可按名字选择

系统 SHALL 提供一组内置场景模板，并允许配置用模板名选择其中之一，用于生成 review 分析的活动上下文。

#### Scenario: 选择内置模板

- **WHEN** 配置中把活动上下文设为某个内置模板名，例如 `indoor_office`
- **THEN** 该相机的 review 分析 MUST 使用室内办公模板的正文作为活动上下文
- **AND** 运行时配置接口返回的取值 MUST 是模板名而不是展开后的长文本

#### Scenario: 未选择模板

- **WHEN** 配置中没有设置活动上下文
- **THEN** 系统 MUST 使用住宅室外模板
- **AND** 注入 prompt 的正文 MUST 与引入模板库之前的默认文本完全一致

#### Scenario: 每个内置模板都可用

- **WHEN** 配置依次选用 `residential_exterior`、`indoor_office`、`indoor_home`、`retail`、`parking_lot`、`warehouse`、`generic`
- **THEN** 每次加载 MUST 成功
- **AND** 每个模板的正文 MUST 非空

### Requirement: 自由文本覆盖优先于模板

系统 SHALL 允许直接用自由文本指定活动上下文，并在两者同时存在时以自由文本为准。

#### Scenario: 同时配置模板与自由文本

- **WHEN** 活动上下文模板设为 `indoor_office`，同时提供了自由文本
- **THEN** review 分析 MUST 使用自由文本
- **AND** 模板取值 MUST 被忽略

#### Scenario: 仅提供自由文本

- **WHEN** 只提供了自由文本而没有选择模板
- **THEN** review 分析 MUST 使用该自由文本
- **AND** 系统 MUST NOT 回退到任何内置模板

### Requirement: 自定义模板可注册

系统 SHALL 允许在配置中定义自定义模板，并以与内置模板相同的方式按名字选用。

#### Scenario: 使用自定义模板

- **WHEN** 配置中定义了名为 `workshop` 的自定义模板，并把活动上下文设为 `workshop`
- **THEN** review 分析 MUST 使用该自定义模板的正文

#### Scenario: 自定义模板与内置模板重名

- **WHEN** 自定义模板使用了某个内置模板的名字
- **THEN** 内置模板 MUST 优先生效
- **AND** 该自定义模板 MUST NOT 覆盖内置内容

### Requirement: 无法解析的模板名在启动时报错

系统 SHALL 在配置加载阶段拒绝无法解析的活动上下文名字，并在错误信息中列出可用模板名。

#### Scenario: 拼错的模板名

- **WHEN** 活动上下文被设为 `indoor_offce` 且既不是内置模板也不是已注册的自定义模板
- **THEN** 配置加载 MUST 失败
- **AND** 错误信息 MUST 包含该名字与可用模板名列表

#### Scenario: 自由文本不受校验限制

- **WHEN** 活动上下文以自由文本提供
- **THEN** 系统 MUST NOT 对该文本做模板名校验
- **AND** 配置加载 MUST 成功

### Requirement: 模板默认关注点按需生效

系统 SHALL 为各场景模板提供默认关注点，并仅在用户未显式配置关注点时使用。

#### Scenario: 用户未配置关注点

- **WHEN** 选择的模板带有默认关注点且用户没有配置任何关注点
- **THEN** review 分析 MUST 使用该模板的默认关注点
- **AND** 结构化输出 MUST 包含用于报告这些关注点的字段

#### Scenario: 用户已配置关注点

- **WHEN** 用户显式配置了关注点
- **THEN** review 分析 MUST 只使用用户配置的关注点
- **AND** MUST NOT 追加模板的默认关注点

#### Scenario: 模板没有默认关注点

- **WHEN** 所选模板的默认关注点为空且用户也没有配置关注点
- **THEN** 结构化输出 MUST NOT 包含用于报告关注点的字段
- **AND** 其余分析字段 MUST 保持可用

### Requirement: 地铁站场景模板可用

系统 SHALL 提供名为 `subway_station` 的内置活动上下文模板，其正文与默认关注点覆盖站台和轨道相关的风险维度。

#### Scenario: 选择地铁站模板

- **WHEN** 配置 `activity_context: subway_station`
- **THEN** 注入 prompt 的正文 MUST 包含站台候车、站台边缘或轨道侵入、闭站后滞留等地铁站判定维度
- **AND** 运行时配置接口 MUST 返回模板名 `subway_station` 而不是展开后的长文本

#### Scenario: 地铁站模板的默认关注点

- **WHEN** 该场景未配置 `additional_concerns`
- **THEN** 结构化输出 MUST 能够报告额外关注点
- **AND** 默认关注点 MUST 覆盖轨道侵入、闭站滞留、遗留物、进入限制区域四类

#### Scenario: 模板库包含全部场景

- **WHEN** 列举可用模板名
- **THEN** 结果 MUST 同时包含 `residential_exterior`、`indoor_office`、`indoor_home`、`retail`、`parking_lot`、`warehouse`、`subway_station`、`generic`

#### Scenario: 其他模板不受影响

- **WHEN** 未显式选择活动上下文
- **THEN** 系统 MUST 继续使用 `residential_exterior`
- **AND** 注入正文 MUST 与引入地铁站模板之前完全一致

### Requirement: 活动上下文以列表选择方式配置

系统 SHALL 在配置界面把活动上下文呈现为单选列表，选项由内置模板、当前表单中已定义的自定义模板（包括尚未保存的名字）以及当前已保存的取值组成。

#### Scenario: 内置模板可直接选择

- **WHEN** 用户打开 review 的 GenAI 配置分区
- **THEN** 活动上下文字段 MUST 以下拉列表呈现
- **AND** 选项 MUST 包含全部内置模板
- **AND** MUST NOT 出现先选类型再填值的组合控件，也 MUST NOT 提供自由文本输入

#### Scenario: 新增自定义模板名立即出现在选项中

- **WHEN** 用户在活动上下文模板字段中新增名为 `lobby` 的条目，且尚未保存该分区
- **THEN** 活动上下文下拉的选项 MUST 立即包含 `lobby`
- **AND** 用户 MUST 能在保存前选中 `lobby`
- **AND** 随后保存 MUST 成功，且 MUST NOT 报"取值不在允许范围内"

#### Scenario: 删除自定义模板名后从选项中移除

- **WHEN** 用户删除一个尚未保存的模板条目
- **THEN** 该名字 MUST 从下拉选项中移除
- **AND** 如果它仍是当前取值，则 MUST 继续作为选项保留，以免表单显示空白

#### Scenario: 自定义模板保存后仍然可选

- **WHEN** 用户保存了包含 `lobby` 模板的分区并重新打开
- **THEN** 活动上下文选项 MUST 仍包含 `lobby`
- **AND** 选择 `lobby` 并保存 MUST 成功

#### Scenario: 保留既有取值

- **WHEN** 已保存的活动上下文是一个当前模板列表中没有的名字
- **THEN** 该值 MUST 仍然出现在选项中
- **AND** 表单 MUST NOT 静默改写该值

#### Scenario: 没有自定义模板

- **WHEN** 配置里没有定义任何自定义模板
- **THEN** 选项 MUST 只包含内置模板与当前已保存的取值
- **AND** 当前值对应的选项 MUST 处于选中状态

#### Scenario: 相机级配置与全局一致

- **WHEN** 用户在某个相机的 review 配置中打开活动上下文字段
- **THEN** 选项 MUST 包含内置模板与该相机可见的自定义模板
- **AND** 选择结果 MUST 只影响该相机的配置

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

### Requirement: 活动场景目录的加载与失败状态

配置界面 SHALL 区分活动场景目录的加载中、加载失败和场景确实不存在三种状态。目录尚未完成或请求失败时，界面不得把内置场景判为不存在，并 SHALL 在目录可用后为当前已选场景补填提示词。

#### Scenario: 目录加载中不误报场景不存在

- **WHEN** 用户在 `/genai/activity_contexts` 返回前选择了一个内置场景
- **THEN** 界面显示目录正在加载，不显示“模板不存在”警告
- **AND** 请求成功后，当前选择对应的提示词自动填充

#### Scenario: 目录加载失败后重试

- **WHEN** `/genai/activity_contexts` 请求失败
- **THEN** 界面显示目录不可用与重试入口，不把场景判为不存在
- **AND** 重试成功后，当前已选场景的提示词自动填充

#### Scenario: 场景确实不存在

- **WHEN** 目录已经成功加载，用户选择的场景不在内置或自定义场景中
- **THEN** 界面继续显示现有的“模板不存在”警告，并且不填充提示词

### Requirement: 空白自定义提示词按未设置处理

配置校验 SHALL 按去除首尾空白后的内容判断 `activity_context_prompt` 是否为空。仅包含空白的值 SHALL 被视为未设置，并继续按所选活动场景解析提示词。

#### Scenario: 纯空白提示词不覆盖场景

- **WHEN** `review.genai.activity_context_prompt` 只包含空格、制表符或换行
- **THEN** 配置校验将其视为未设置
- **AND** 使用所选活动场景的提示词，不把空白字符串发送给模型

### Requirement: 广场场景模板可用

系统 SHALL 提供名为 `plaza` 的内置活动上下文模板，其正文与默认关注点覆盖开放广场的人流与公共安全风险。

#### Scenario: 选择广场模板

- **WHEN** 配置 `activity_context: plaza`
- **THEN** 注入 prompt 的正文 MUST 包含人群聚集、无人看管物品、翻越围栏或进入封闭区域、人群冲突等广场判定维度
- **AND** 运行时配置接口 MUST 返回模板名 `plaza` 而不是展开后的长文本

#### Scenario: 广场模板的默认关注点

- **WHEN** 该场景未配置 `additional_concerns`
- **THEN** 结构化输出 MUST 能够报告额外关注点
- **AND** 默认关注点 MUST 覆盖无人看管物品、翻越围栏或进入限制区域、人群冲突三类

### Requirement: 公路车流场景模板可用

系统 SHALL 提供名为 `road_traffic` 的内置活动上下文模板，其正文与默认关注点覆盖公路车流的交通与安全风险。

#### Scenario: 选择公路车流模板

- **WHEN** 配置 `activity_context: road_traffic`
- **THEN** 注入 prompt 的正文 MUST 包含持续车流、车辆长时间停在车道或路肩、行人走上公路、路面障碍或事故等判定维度
- **AND** 运行时配置接口 MUST 返回模板名 `road_traffic` 而不是展开后的长文本

#### Scenario: 公路车流模板的默认关注点

- **WHEN** 该场景未配置 `additional_concerns`
- **THEN** 结构化输出 MUST 能够报告额外关注点
- **AND** 默认关注点 MUST 覆盖车辆长时间停留、行人走上公路、路面障碍或事故三类

#### Scenario: 模板库包含全部场景

- **WHEN** 列举可用模板名
- **THEN** 结果 MUST 同时包含 `residential_exterior`、`indoor_office`、`indoor_home`、`retail`、`parking_lot`、`warehouse`、`subway_station`、`plaza`、`road_traffic`、`generic`

#### Scenario: 其他模板不受影响

- **WHEN** 未显式选择活动上下文
- **THEN** 系统 MUST 继续使用 `residential_exterior`
- **AND** 注入正文 MUST 与引入这两个模板之前完全一致

