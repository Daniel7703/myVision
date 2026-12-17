# genai-behavior-fast-triage Specification

## Purpose

为已配置的相机在事件早期提供有界、低帧数的行为研判，尽早提示可能发生的摔倒、打架或翻越围栏，并明确要求人工复核。该能力复用现有 GenAI 提供方和 preview 帧，不替代 Review 结束后的完整摘要。

## Requirements

### Requirement: 快速行为研判按相机启用

快速行为研判 SHALL 由相机级配置单独控制，默认关闭。只有配置启用且存在可用的 descriptions 模型时，系统才可以发起快速研判请求；启用快速研判 MUST NOT 依赖完整 Review 摘要开关，也不得在未配置模型时静默调用。

#### Scenario: 默认关闭

- **WHEN** 相机配置没有启用快速行为研判
- **THEN** 系统 MUST NOT 为该相机发起快速研判请求
- **AND** Review 和完整摘要行为 MUST 保持不变

#### Scenario: 启用且模型可用

- **WHEN** 相机启用快速行为研判且存在 descriptions 模型
- **THEN** 系统 SHALL 按触发条件评估该相机的 Review
- **AND** 即使完整 Review 摘要开关关闭，快速研判仍可独立运行

#### Scenario: 未配置模型

- **WHEN** 相机启用快速行为研判但没有可用的 descriptions 模型
- **THEN** 系统 MUST 把结果状态记录为不可用
- **AND** MUST NOT 发起模型请求或阻塞 Review

### Requirement: 自定义快速研判提示词

快速行为研判 SHALL 支持相机级可选的自定义提示词模板。模板非空时 MUST 完整替换内置提示词，仅保留结构化输出 schema、请求超时、关闭 thinking 和禁用 SDK 自动重试等运行时约束；模板为空或仅含空白时 MUST 使用内置提示词。自定义模板 SHALL 支持内置模板相同的变量替换，未知变量 MUST 保持原样，且自定义提示词 MUST 只影响保存后的后续尝试。

#### Scenario: 自定义模板完整替换内置模板

- **WHEN** 相机配置了非空的自定义快速研判提示词
- **THEN** 系统 MUST 只把该模板作为本次请求的提示词内容
- **AND** MUST NOT 再追加内置行为定义、内置规则或内置序列说明

#### Scenario: 变量替换

- **WHEN** 自定义模板包含摄像头、Review 开始时间、区域、人数、帧时间或首选语言变量
- **THEN** 系统 MUST 在发送前用当前 Review 的实际值替换这些变量
- **AND** 未识别的变量 MUST 保持原样，不得导致请求失败

#### Scenario: 空值回退内置提示词

- **WHEN** 自定义提示词为空、仅含空白或未配置
- **THEN** 系统 MUST 使用内置快速研判提示词
- **AND** 本次请求的行为 MUST 与未引入自定义提示词时一致

#### Scenario: 结构化输出仍然强制

- **WHEN** 自定义提示词没有要求 JSON 输出或遗漏标题、行为列表或依据说明
- **THEN** 系统 MUST 继续发送包含标题、行为列表和摘要的结构化输出 schema
- **AND** 模型返回不符合 schema 时 MUST 按非法响应处理，不得展示部分结果

#### Scenario: 只影响后续尝试

- **WHEN** 用户在 Review 已有快速研判结果后修改并保存自定义提示词
- **THEN** 已有结果 MUST 保持不变
- **AND** 系统 MUST NOT 自动重跑当前 Review

#### Scenario: 调试保存使用实际提示词

- **WHEN** 相机启用调试保存且本次请求使用自定义提示词
- **THEN** 保存的提示词文件 MUST 包含变量替换后的实际发送内容
- **AND** MUST NOT 保存未使用的内置模板

### Requirement: 内置快速研判提示词模板可读取

系统 SHALL 提供只读接口返回内置快速研判提示词模板和受支持变量列表，供配置界面展示。接口 MUST 只返回静态模板和变量说明，MUST NOT 返回相机配置、Review 数据、模型凭据或其他敏感信息。接口返回的模板 MUST 与后端实际使用的内置模板一致，模板内容 MUST 要求危险行为或现象识别，明确正常活动不报告，并把示例说明为非穷尽参考。

#### Scenario: 已认证用户读取模板

- **WHEN** 已认证用户请求内置快速研判提示词
- **THEN** 系统 MUST 返回模板文本和受支持变量列表
- **AND** 返回的模板 MUST 与后端内置模板完全一致

#### Scenario: 未认证请求被拒绝

- **WHEN** 未认证用户请求内置快速研判提示词
- **THEN** 系统 MUST 拒绝请求
- **AND** MUST NOT 返回模板内容

#### Scenario: 模板不包含运行时数据

- **WHEN** 接口返回内置模板
- **THEN** 响应 MUST NOT 包含任何具体相机名、Review 时间、区域、人数或帧数据
- **AND** 动态内容 MUST 只以变量形式出现

#### Scenario: 模板体现危险行为或现象识别

- **WHEN** 配置界面展示内置模板
- **THEN** 模板 MUST 说明只报告危险行为或现象，不限于固定分类
- **AND** 模板 MUST 把翻越围栏、逃票、打架、摔倒、人群聚集骚乱、着火、爆炸等说明为非穷尽示例
- **AND** 模板 MUST 说明正常行走、站立、交谈、排队、正常车辆通行等正常活动不得报告
- **AND** 模板 MUST 要求直接、具体的标题并禁止模糊标题前缀

### Requirement: 早期触发不等待 Review 结束

系统 SHALL 在 Review 的 new 或 update 阶段评估快速研判触发条件，不得等待 Review 的告警或检测 cutoff。触发条件 MUST 要求至少一个活跃的人物跟踪，并满足以下任一条件：配置的限制区域与 Review 区域相交，或同时存在至少两个人物跟踪。系统 MUST 在至少 4 张 preview 帧可用后发起尝试；等待窗口内帧数不足时 MUST 放弃本次尝试，并在仍有剩余尝试次数时按重试策略调度下一次尝试。

#### Scenario: 人物进入限制区域

- **WHEN** Review 中包含人物，且人物所在区域与配置的限制区域相交
- **THEN** 系统 SHALL 在 Review 尚未结束时评估快速研判
- **AND** MUST NOT 等待 Review 结束

#### Scenario: 两人同时出现

- **WHEN** Review 中同时存在至少两个人物跟踪
- **THEN** 系统 SHALL 把该 Review 视为可触发
- **AND** 两个人物跟踪作为两人互动的低成本近似，不要求额外的距离模型

#### Scenario: 帧数不足

- **WHEN** 触发条件满足但在等待窗口内不足 4 张 preview 帧
- **THEN** 系统 MUST 放弃本次尝试
- **AND** MUST 记录可读的状态，不得使用不足的帧发起请求
- **AND** 若仍有剩余尝试次数，MUST 按配置的 `interval` 调度下一次尝试

#### Scenario: 没有人物或区域不匹配

- **WHEN** Review 中没有人物跟踪，或配置了限制区域但 Review 区域不相交
- **THEN** 系统 MUST NOT 发起快速研判

### Requirement: 有界 preview 帧输入

快速研判 SHALL 只读取 Review 开始时间到当前时间之间最近的 4 到 6 张 preview 帧，按时间顺序发送，帧高约 180p。系统 MUST NOT 为快速研判执行录像抽帧、读取 recordings 或触发 ffmpeg，也不得让帧读取阻塞 Review 维护循环。

#### Scenario: 使用最近 preview 帧

- **WHEN** 快速研判获得足够 preview 帧
- **THEN** 系统 MUST 只选择最近的 4 到 6 张
- **AND** 帧 MUST 按时间顺序排列

#### Scenario: 不读取录像

- **WHEN** 快速研判运行
- **THEN** 系统 MUST NOT 调用录像抽帧或读取 recordings
- **AND** MUST NOT 持有完整摘要使用的抽帧锁

#### Scenario: 没有 preview 帧

- **WHEN** 等待窗口结束时没有任何可用 preview 帧
- **THEN** 系统 MUST 跳过本次请求并记录状态
- **AND** MUST NOT 回退到录像抽帧

### Requirement: 快速研判时延约束

系统 SHALL 在后台执行快速研判，并按固定的取帧等待上限和相机配置的模型超时结束；取帧等待上限 MUST 为 4 秒，模型超时默认 MUST 为 10 秒且允许在 1 到 60 秒内配置。系统 MUST 为模型调用设置硬超时；超时后 MUST 记录超时状态并丢弃迟到的模型结果。快速研判 MUST NOT 延长 Review 生命周期或延迟完整摘要，且 MUST NOT 要求额外配置总预算。

#### Scenario: 正常返回

- **WHEN** 模型在配置的模型超时内返回合法结果
- **THEN** 系统 MUST 保存快速研判结果
- **AND** 实际耗时 MUST 记录在结果中

#### Scenario: 模型超时

- **WHEN** 模型在配置的模型超时内没有返回结果
- **THEN** 系统 MUST 把状态记录为超时
- **AND** 迟到的响应 MUST NOT 覆盖该状态或触发通知

#### Scenario: 使用相机配置的模型超时

- **WHEN** 相机配置了自定义的模型超时
- **THEN** 系统 MUST 使用该相机的模型超时限制本次模型调用
- **AND** 取帧阶段 MUST 继续最多等待 4 秒
- **AND** 系统 MUST NOT 要求额外配置总预算

#### Scenario: 不阻塞 Review

- **WHEN** 快速研判正在等待帧或模型响应
- **THEN** Review 维护、结束和完整摘要 MUST 继续独立运行

### Requirement: 危险行为或现象输出语义

快速研判结果 SHALL 包含清晰总体标题 `title`、危险行为或现象列表 `behaviors`、简短 `summary`、0 到 1 的总体分值 `score` 和 0 到 2 的风险等级 `risk_level`。`risk_level` MUST 使用 0 无风险、1 可疑行为/现象、2 严重行为/现象；0 MUST 仅在 `behaviors` 为空时使用，非空时为 1 或 2。`behaviors` MUST NOT 被限制为预定义分类，但 MUST 只包含可能造成人身伤害、财产损失、运营安全风险，或明显违反通行/票务规则的行为或现象；正常活动 MUST NOT 被报告。每个条目 MUST 包含清晰标题、0 到 1 的置信度和简短可见依据；标题 MUST 直接描述可见动作或现象及相关人员、车辆、物体或位置，MUST NOT 使用模糊措辞。`needs_review` MUST 由 `behaviors` 是否非空推导。

#### Scenario: 识别预定义分类以外的危险行为或现象

- **WHEN** 模型在帧中观察到不属于任何内置分类的危险行为或现象，例如追赶、投掷物品、破坏设施、进入限制区域、人群聚集骚乱、着火或爆炸
- **THEN** 结果 MUST 包含该行为或现象的清晰标题、置信度和可见依据
- **AND** MUST NOT 因不在预定义列表而丢弃该行为或现象
- **AND** MUST NOT 把它改写为“疑似异常行为”等模糊描述

#### Scenario: 报告危险现象

- **WHEN** 帧中出现人群聚集骚乱、着火、爆炸等非单一人物动作的危险现象，且有可见证据
- **THEN** 行为列表 MUST 包含该现象的清晰标题、置信度和可见依据
- **AND** 标题 MUST 描述可见现象及位置或涉及对象
- **AND** MUST NOT 要求该现象对应预定义人物动作

#### Scenario: 正常行为不报告

- **WHEN** 帧中只有正常行走、站立、交谈、排队或正常车辆通行等活动
- **THEN** `behaviors` MUST 为空列表
- **AND** MUST NOT 把这些活动报告为危险行为或现象
- **AND** `needs_review` MUST 为假
- **AND** `score` MUST 为 0
- **AND** `risk_level` MUST 为 0

#### Scenario: 风险等级使用三档语义

- **WHEN** 模型输出 `risk_level`
- **THEN** 0 MUST 表示无风险，1 MUST 表示可疑行为/现象，2 MUST 表示严重行为/现象
- **AND** 0 MUST 仅在 `behaviors` 为空时使用
- **AND** 内置模板列举的行为或现象一旦被识别 MUST 使用 2
- **AND** 未列入内置模板严重示例清单、但有可见证据且需要人工复核的较低严重度危险行为或现象 MUST 使用 1

#### Scenario: 标题清晰直接

- **WHEN** 结果包含总体标题或条目标题
- **THEN** 标题 MUST 描述可见动作或现象及相关人员、车辆、物体或位置
- **AND** 标题 MUST NOT 使用 `possible`、`suspected`、`abnormal`、`anomaly`、`unusual`、`疑似`、`异常`、`可疑` 等模糊前缀或空洞分类
- **AND** 标题 MUST NOT 断言身份、动机或法律责任

#### Scenario: 多个危险行为或现象

- **WHEN** 帧中同时存在多个有可见证据的危险行为或现象
- **THEN** 行为列表 MUST 包含每个达到报告条件的危险行为或现象
- **AND** 每个条目 MUST 分别包含标题、置信度和依据
- **AND** MUST NOT 为凑数报告没有可见证据或属于正常活动的条目

#### Scenario: 危险结果包含分值与风险等级

- **WHEN** 快速研判成功且至少有一个危险行为或现象
- **THEN** `score` MUST 在 0 到 1 之间并反映总体判断的可信度
- **AND** `risk_level` MUST 为 1 或 2
- **AND** `risk_level` MUST 与行为严重程度一致，MUST NOT 把需要复核的结果标为无风险
- **AND** 内置模板列举的行为或现象 MUST 使用 2

#### Scenario: 成功结果持久化分值与风险等级

- **WHEN** 快速研判成功且模型返回合法的 `score` 和 `risk_level`
- **THEN** 存储的快速研判结果 MUST 包含 `score` 和 `risk_level`
- **AND** 存储值 MUST 与模型返回并校验通过的值一致
- **AND** `behaviors` 为空时 MUST 存储 `score` 0 和 `risk_level` 0

#### Scenario: 可疑行为使用较低等级

- **WHEN** 模型报告一个未列入内置模板严重示例清单、但有可见证据且需要人工复核的较低严重度危险行为或现象
- **THEN** `risk_level` MUST 为 1
- **AND** MUST NOT 把它标为 0

#### Scenario: 没有危险行为或现象

- **WHEN** 帧中没有危险行为或现象，或只有正常活动
- **THEN** `behaviors` MUST 为空列表
- **AND** `needs_review` MUST 为假
- **AND** 总体标题 MUST 明确表示未观察到危险行为或现象
- **AND** MUST NOT 产生快速研判警报、通知或视频顶部标题
- **AND** MUST NOT 伪造行为或夸大风险

#### Scenario: 非法或矛盾输出

- **WHEN** 模型输出缺少标题、行为列表、摘要、分值或风险等级，标题为空，置信度或分值越界，风险等级不在 0 到 2 之间，行为缺少依据，或风险等级与行为列表矛盾
- **THEN** 系统 MUST 把结果按非法响应处理
- **AND** MUST NOT 展示部分行为结果

### Requirement: 快速结果独立于完整摘要

快速研判结果 SHALL 写入 Review 数据的独立字段，与完整摘要的 `metadata` 分离。写入快速结果时 MUST 保留已有 `metadata`、对象、区域和其他 Review 数据。快速研判 MUST NOT 修改 Review severity、增加告警标签、创建告警或替代完整摘要。

#### Scenario: 快速结果与完整摘要共存

- **WHEN** 同一 Review 先有快速结果，之后完整摘要完成
- **THEN** 两者 MUST 同时保留在 Review 数据中
- **AND** 完整摘要 MUST NOT 覆盖快速结果

#### Scenario: 不改变严重级别

- **WHEN** 快速研判发现可疑行为
- **THEN** Review 的 severity MUST 保持不变
- **AND** MUST NOT 新增告警标签或单独创建告警

#### Scenario: 快速研判结束后写入

- **WHEN** 快速研判结果在 Review 结束后才完成
- **THEN** 系统 MAY 把结果合并到该 Review 的数据
- **AND** MUST NOT 重新打开 Review 或改变其结束时间

### Requirement: 去重与冷却

系统 SHALL 保证同一相机同一时刻最多有一个在途快速研判请求，并保证同一相机任意两次快速研判启动之间至少间隔相机配置的 `interval`（默认 5 秒）。同一 Review 最多进行 `max_attempts` 次尝试（默认 5 次），每次尝试结束后按 `interval` 调度后续尝试，直到出现 `needs_review=true`、达到最大次数或 Review 结束。同一 Review 的行为通知 MUST 只发送一次，最新一次尝试的结果 MUST 覆盖旧结果。

#### Scenario: 相机已有在途请求

- **WHEN** 同一相机已有快速研判在等待帧或等待模型
- **THEN** 新的触发 MUST 被忽略或合并
- **AND** MUST NOT 启动第二个并发模型请求

#### Scenario: 周期重试

- **WHEN** 一次尝试以超时、失败、跳过或无行为结论结束，且仍有剩余尝试次数
- **THEN** 系统 MUST 在配置的 `interval` 后再次评估该 Review
- **AND** 每次重试 MUST 使用最新的 Review 数据和当前相机配置

#### Scenario: 命中后停止

- **WHEN** 某次尝试返回 `needs_review=true`
- **THEN** 系统 MUST 停止为该 Review 调度新的尝试
- **AND** MUST 保留该次结果

#### Scenario: 达到最大次数

- **WHEN** 同一 Review 的尝试次数达到 `max_attempts`
- **THEN** 系统 MUST 停止重试
- **AND** MUST 保留最后一次结果和状态

#### Scenario: 冷却窗口内再次触发

- **WHEN** 同一相机在上一次快速研判启动后的 `interval` 内再次满足触发条件
- **THEN** 系统 MUST NOT 发起新的快速研判
- **AND** 已有结果 MUST 保持可用
- **AND** 在该 `interval` 结束后 MUST 按最新配置和 Review 数据重新评估

#### Scenario: 同一 Review 重复更新

- **WHEN** 同一 Review 因对象或区域变化收到多次 update
- **THEN** 系统 MUST 合并最新数据，且 MUST NOT 启动并发的第二请求
- **AND** 最终 MUST 只保留最新一次尝试的快速研判结果

#### Scenario: 重试后通知去重

- **WHEN** 同一 Review 的多次尝试中只有一次返回 `needs_review=true`
- **THEN** 系统 MUST 只发送一次快速研判通知
- **AND** 后续尝试 MUST NOT 重复通知

### Requirement: 失败隔离与状态

快速研判 SHALL 使用明确的状态区分成功、超时、失败、不可用和跳过。失败或超时 MUST NOT 返回部分候选或影响 Review 的其余处理；下一次符合条件且已超过同一相机 `interval` 的 Review MUST 可以重新尝试。

#### Scenario: 模型请求失败

- **WHEN** 模型请求返回错误或网络异常
- **THEN** 系统 MUST 把状态记录为失败
- **AND** MUST NOT 写入部分行为结果

#### Scenario: 后续 Review 重试

- **WHEN** 一次快速研判失败且距离该相机上次启动已超过 `interval`
- **THEN** 后续满足触发条件的 Review MUST 可以发起新的请求

#### Scenario: 失败不影响完整摘要

- **WHEN** 快速研判失败或超时
- **THEN** Review 结束后的完整摘要路径 MUST 继续正常工作
- **AND** 不得因为快速研判失败而取消完整摘要

### Requirement: 快速结果展示与通知

系统 SHALL 在 Review 时间线和详情中展示快速研判的清晰标题和危险行为或现象列表，使用需要人工复核的文案，并与已确认事件和完整摘要区分。正常活动 MUST NOT 产生快速研判警报、通知、需要复核状态或视频顶部标题。通知 SHALL 为可选功能，仅在相机启用快速研判通知、Review severity 为 alert 且 `needs_review` 为真时发送；通知 MUST 复用现有通知渠道和冷却规则，标题 MUST 使用快速研判总体标题，MUST NOT 拼接固定行为名称或使用 `Possible ... detected` 模板。

#### Scenario: 时间线和详情展示

- **WHEN** Review 存在成功的快速研判结果
- **THEN** 时间线和详情 MUST 显示其清晰标题和危险行为或现象列表
- **AND** 每个条目 MUST 显示标题、置信度和依据
- **AND** 文案 MUST 明确需要人工复核

#### Scenario: 正常行为不产生警报

- **WHEN** 快速研判成功且只有正常活动，`behaviors` 为空列表
- **THEN** 系统 MUST NOT 发送快速研判通知、展示视频顶部标题或把 Review 标记为需要复核
- **AND** MAY 在时间线或详情中展示未观察到危险行为或现象的说明，但 MUST NOT 使用告警样式
- **AND** Review 的严重级别、核查状态和列表数量 MUST 保持不变

#### Scenario: 需要复核时通知

- **WHEN** 相机启用快速研判通知，severity 为 alert 且 `needs_review` 为真
- **THEN** 系统 MUST 发送一次快速研判通知
- **AND** 通知标题 MUST 使用快速研判总体标题
- **AND** 通知 MUST 链接到对应 Review

#### Scenario: 历史结果通知回退

- **WHEN** 需要发送通知的快速研判结果缺少总体标题
- **THEN** 通知 MUST 使用摘要或首个已检测行为的本地化标题作为回退
- **AND** MUST NOT 因缺少标题而发送失败或发送空标题

#### Scenario: 不需要复核或未启用通知

- **WHEN** `needs_review` 为假、severity 不是 alert，或相机未启用快速研判通知
- **THEN** 系统 MUST NOT 发送快速研判通知

### Requirement: 核查卡片展示快速研判标题

Review 卡片对应成功的快速研判结果且存在可用标题时，缩略图下方 MUST 显示该快速研判标题，MUST NOT 继续显示固定的“需要复核”文案。没有可用标题时 MUST 回退为“需要复核”，再回退为现有状态文案。正常无行为或非成功结果 MUST NOT 使用告警样式。点击标题 MUST 打开快速研判弹窗，展示 MUST NOT 改变 Review 的严重级别、核查状态或列表数量。完整 GenAI 摘要标题存在时 MUST 保持其现有展示，且 MUST NOT 阻止快速研判标题显示。

#### Scenario: 缩略图下方显示分析标题

- **WHEN** Review 卡片对应成功快速研判且结果包含标题
- **THEN** 缩略图下方 MUST 显示该标题
- **AND** MUST NOT 显示固定的“需要复核”文案
- **AND** 标题 MUST 使用与快速研判结果一致的本地化文本

#### Scenario: 缺少标题时回退

- **WHEN** 成功快速研判结果没有可用标题
- **THEN** 缩略图下方 MUST 显示“需要复核”
- **AND** MUST NOT 显示空白或伪造标题

#### Scenario: 正常行为不显示告警标题

- **WHEN** 快速研判成功且没有危险行为或现象
- **THEN** 缩略图下方 MUST 使用现有“未观察到危险行为”文案
- **AND** MUST NOT 显示快速研判标题或告警样式

#### Scenario: 点击打开弹窗

- **WHEN** 用户点击缩略图下方的快速研判标题
- **THEN** 桌面端 MUST 打开快速研判对话框
- **AND** 移动端 MUST 打开快速研判抽屉
- **AND** 弹窗内容 MUST 与通过快速研判徽标打开时一致

#### Scenario: 与完整摘要标题共存

- **WHEN** 同一 Review 同时存在完整 GenAI 摘要标题和快速研判标题
- **THEN** 两个标题 MUST 按各自现有位置展示
- **AND** MUST NOT 因完整摘要标题存在而隐藏快速研判标题

### Requirement: 快速研判弹窗与 GenAI 摘要弹窗一致

快速行为研判结果弹窗 SHALL 采用与 GenAI 摘要弹窗相同的容器选择、内容间距、标题层级和标签/值排版；桌面端使用对话框，移动端使用抽屉。成功结果 MUST 展示标题、描述、分值和风险等级，分别对应快速研判标题、摘要、`score` 百分比和 `risk_level` 本地化文案；有效 `generated_at` MUST 额外展示精确到秒（含时、分、秒）的本地化分析完成时间，并保留当前界面语言、配置或浏览器时区与 12/24 小时格式。风险等级文案 MUST 使用与核查 AI 分析弹窗和核查列表一致的 0 无、1 可疑、2 严重本地化文案，MUST NOT 使用“无风险 / 可疑行为或现象 / 严重行为或现象”或“正常 / 需要复核 / 安全隐患”等旧文案。描述或分值缺失时 MUST 使用兼容回退。非成功结果 MUST 展示状态和可读说明，存在已知原因时 MUST 展示原因。弹窗 MUST NOT 展示早期提示、不改变严重级别或完整摘要仍会运行的范围提示；MAY 在字段之外保留帧信息。弹窗 MUST NOT 改变 Review 的严重级别、未核查计数或列表数量。

#### Scenario: 桌面端布局一致

- **WHEN** 桌面用户打开快速研判结果弹窗
- **THEN** 弹窗 MUST 使用与 GenAI 摘要弹窗相同的对话框容器、圆角、内边距和内容间距
- **AND** 标题和标签 MUST 使用相同的字号与颜色层级
- **AND** 标签值 MUST 以相同的标签在上、值在下的方式呈现

#### Scenario: 移动端布局一致

- **WHEN** 移动用户打开快速研判结果弹窗
- **THEN** 弹窗 MUST 使用与 GenAI 摘要弹窗相同的抽屉容器和移动端内边距
- **AND** 内容 MUST 不因屏幕变窄而溢出或遮挡

#### Scenario: 成功结果完整展示

- **WHEN** 快速研判结果为成功
- **THEN** 弹窗 MUST 展示标题、描述、分值和风险等级
- **AND** 标题 MUST 使用快速研判总体标题
- **AND** 描述 MUST 使用快速研判摘要
- **AND** 分值 MUST 按百分比展示
- **AND** 风险等级 MUST 使用当前界面语言的无、可疑或严重文案
- **AND** 结果包含有效 `generated_at` 时 MUST 展示精确到秒的分析完成时间
- **AND** MUST NOT 把状态、行为列表或证据渲染为额外字段

#### Scenario: 风险等级文案与 AI 分析一致

- **WHEN** 快速研判结果的风险等级为 0、1 或 2
- **THEN** 弹窗 MUST 显示与核查 AI 分析弹窗和核查列表相同的本地化文案
- **AND** MUST 分别显示无、可疑或严重

#### Scenario: 分值格式

- **WHEN** 成功结果显示分值
- **THEN** 分值 MUST 以 `score * 100` 四舍五入后的整数百分比展示
- **AND** `score` 为 0 时 MUST 显示 `0%`

#### Scenario: 没有危险行为或现象

- **WHEN** 快速研判成功且危险行为或现象列表为空
- **THEN** 弹窗 MUST 展示表示未观察到危险行为或现象的标题和描述
- **AND** 分值 MUST 显示 `0%`
- **AND** 风险等级 MUST 显示无
- **AND** MUST NOT 使用告警样式

#### Scenario: 不展示范围提示

- **WHEN** 用户打开快速研判结果弹窗
- **THEN** 弹窗 MUST NOT 展示早期提示、不改变警报严重级别或完整摘要仍会运行的范围提示
- **AND** 弹窗 MAY 继续展示已分析的预览帧数量

#### Scenario: 失败结果完整展示

- **WHEN** 快速研判结果为超时、失败、不可用或跳过
- **THEN** 弹窗 MUST 展示对应状态和可读说明
- **AND** 存在已知原因时 MUST 展示原因
- **AND** 结果包含有效 `generated_at` 时 MUST 展示精确到秒的分析完成时间
- **AND** 弹窗 MUST 不展示部分字段或伪造分值

#### Scenario: 完成时间存在时展示

- **WHEN** 快速研判结果包含有效的 `generated_at`
- **THEN** 弹窗 MUST 按当前界面语言和配置或浏览器时区展示分析完成时间
- **AND** 完成时间 MUST 精确到秒，包含时、分、秒，MUST NOT 省略秒
- **AND** 完成时间 MUST 遵循当前 12/24 小时时间格式
- **AND** MUST NOT 直接显示原始 Unix 秒值
- **AND** 完成时间 MUST NOT 改变标题、描述、分值、风险等级或状态的含义

#### Scenario: 历史结果缺少完成时间时隐藏

- **WHEN** 快速研判结果缺少 `generated_at` 或该值不是有限数值
- **THEN** 弹窗 MUST NOT 展示分析完成时间
- **AND** 其他可用字段 MUST 保持正常展示

#### Scenario: 打开弹窗不改变 Review

- **WHEN** 用户打开并关闭快速研判结果弹窗
- **THEN** Review 的严重级别、核查状态和列表数量 MUST 保持不变
- **AND** MUST NOT 发送标记已核查请求

### Requirement: 快速研判标题展示

当核查页面播放器或警报视频对应的 Review 存在成功的快速研判结果、结果 `needs_review` 为真且包含可展示标题时，系统 SHALL 在视频顶部以与完整 GenAI 摘要标题一致的定位、尺寸、圆角和配色展示该标题。存在完整摘要标题时 MUST 只展示完整摘要标题，MUST NOT 同时展示两个顶部标题。标题 MUST 可点击并打开快速研判弹窗。失败、超时、不可用、跳过、没有可用标题或 `needs_review` 为假的结果 MUST NOT 展示顶部标题。展示标题 MUST NOT 改变 Review 的严重级别、核查状态、列表数量或播放位置。

#### Scenario: 核查页面播放器展示标题

- **WHEN** 用户在核查页面打开存在成功快速研判结果且包含总体标题的视频
- **THEN** 视频窗口顶部中间 MUST 展示该标题
- **AND** 定位、尺寸、圆角和配色 MUST 与普通核查视频的完整 GenAI 摘要标题一致

#### Scenario: 成功结果展示标题

- **WHEN** 用户打开存在成功快速研判结果且包含总体标题的警报视频
- **THEN** 视频顶部 MUST 展示该总体标题
- **AND** 标题的定位、尺寸、圆角和配色 MUST 与完整 GenAI 摘要标题一致
- **AND** 标题 MUST 直接描述识别出的危险行为或现象，不得使用模糊标题前缀

#### Scenario: 正常行为不展示标题

- **WHEN** 快速研判成功且 `needs_review` 为假，例如只有正常活动
- **THEN** 视频顶部 MUST NOT 展示快速研判标题
- **AND** MUST NOT 产生快速研判通知或警报

#### Scenario: 完整摘要标题优先

- **WHEN** 同一 Review 同时存在完整摘要标题和快速研判标题
- **THEN** 视频顶部 MUST 只展示完整摘要标题
- **AND** MUST NOT 同时显示两个标题或让标题重叠

#### Scenario: 失败状态不展示标题

- **WHEN** 快速研判结果为超时、失败、不可用或跳过
- **THEN** 视频顶部 MUST NOT 展示快速研判标题
- **AND** 其他完整摘要标题和视频控件 MUST 保持正常

#### Scenario: 点击标题打开弹窗

- **WHEN** 用户点击视频顶部的快速研判标题
- **THEN** 桌面端 MUST 打开快速研判对话框
- **AND** 移动端 MUST 打开快速研判抽屉
- **AND** 弹窗内容 MUST 与通过快速研判徽标打开时一致

#### Scenario: 历史结果标题回退

- **WHEN** 历史快速研判结果缺少总体标题但包含摘要或已检测行为
- **THEN** 视频顶部 MAY 使用摘要或首个已检测行为的本地化标题作为回退
- **AND** 没有可用标题时 MUST NOT 展示顶部标题

#### Scenario: 展示不改变 Review

- **WHEN** 视频顶部展示快速研判标题
- **THEN** Review 的严重级别、核查状态、列表数量和当前播放位置 MUST 保持不变

### Requirement: 完整 Review 摘要保留

快速行为研判 MUST NOT 替代、缩短或取消 Review 结束后的完整 GenAI 摘要。完整摘要 SHALL 继续使用现有的 recordings、annotated_frames、帧上限和配置开关，并在快速研判成功、失败或超时后都按原路径生成。

#### Scenario: 快速成功后仍生成完整摘要

- **WHEN** Review 结束且完整摘要已启用
- **THEN** 系统 MUST 继续生成完整摘要
- **AND** 完整摘要 MUST 保留原有的观察、场景和威胁等级字段

#### Scenario: 快速失败后仍生成完整摘要

- **WHEN** Review 结束且快速研判失败或超时
- **THEN** 系统 MUST 继续生成完整摘要
- **AND** 快速研判状态 MUST 单独保留

### Requirement: 历史快速研判结果兼容展示

前端 SHALL 同时兼容包含 `behaviors`、`score` 和 `risk_level` 的新结果与已存储的四字段结果（`possible_fall`、`possible_fight`、`possible_climb`、`possible_fare_evasion`）。读取旧结果时 MUST 把每个 `detected` 为真的字段转换为行为条目；缺失 `score` MUST 回退为已检测行为的最高置信度，缺失 `risk_level` MUST 回退为有已检测行为时 1、否则 0。缺失字段 MUST 按未检测处理，MUST NOT 报错或推断行为发生。旧结果缺少总体 `title` 时 MUST 使用 `summary`、`reason` 或首个已检测行为标题作为回退；没有可用标题时 MUST NOT 展示顶部标题或卡片标题。

#### Scenario: 展示旧四字段结果

- **WHEN** Review 中的快速研判结果只包含 `possible_fall`、`possible_fight`、`possible_climb`、`possible_fare_evasion` 四字段
- **THEN** 弹窗 MUST 正常展示标题、描述、分值和风险等级
- **AND** 分值 MUST 使用已检测行为的最高置信度
- **AND** 风险等级 MUST 为需要复核
- **AND** 缺失字段 MUST 按未检测处理
- **AND** 页面 MUST NOT 抛出错误

#### Scenario: 旧结果全部未检测

- **WHEN** 旧四字段结果中所有 `detected` 都为假
- **THEN** 弹窗 MUST 展示未观察到危险行为或现象的说明
- **AND** `score` MUST 按 0 处理
- **AND** `risk_level` MUST 按 0 处理
- **AND** `needs_review` MUST 按假处理
- **AND** MUST NOT 产生快速研判通知、警报或视频顶部标题

#### Scenario: 新结果使用危险行为或现象列表

- **WHEN** 快速研判成功并保存新结果
- **THEN** 结果 MUST 包含总体标题、危险行为或现象列表、摘要、分值和风险等级
- **AND** 前端 MUST 使用这些字段展示标题、描述、分值和风险等级
- **AND** MUST NOT 假定行为名称来自固定四字段

#### Scenario: 新结果缺少可选兼容字段

- **WHEN** 新结果包含 `behaviors` 但缺少 `score` 或 `risk_level`
- **THEN** 前端 MUST 使用已检测行为的最高置信度作为分值
- **AND** MUST 使用有行为时 1、否则 0 作为风险等级
- **AND** MUST NOT 因字段缺失而报错

#### Scenario: 旧结果标题回退

- **WHEN** 旧四字段结果缺少总体标题
- **THEN** 前端 MUST 使用摘要、原因或首个已检测行为标题作为回退标题
- **AND** 没有可用标题时 MUST NOT 展示视频顶部标题或缩略图标题

### Requirement: 快速研判请求级关闭 thinking

快速研判请求 MUST 显式以 `enable_thinking=false` 调用 descriptions 模型。OpenAI provider MUST 把该值合并到请求的 `extra_body`，并 MUST 保留运行时配置中的其他字段。该设置 MUST 只作用于快速研判，不得改变 chat 或完整 Review 描述的 thinking 行为。

#### Scenario: 快速研判请求携带关闭 thinking

- **WHEN** 系统发起快速研判模型请求
- **THEN** 请求 MUST 包含 `enable_thinking=false`
- **AND** 该值 MUST 通过 OpenAI 请求的 `extra_body` 发送

#### Scenario: 聊天与完整描述不受影响

- **WHEN** 系统发起 chat 或完整 Review 描述请求
- **THEN** 这些请求的 thinking 行为 MUST 保持原有配置或默认值
- **AND** MUST NOT 被快速研判的请求级设置强制覆盖

### Requirement: 快速研判禁用 SDK 自动重试

快速研判的模型调用 MUST 禁用 OpenAI SDK 的自动重试（`max_retries=0`），使一次尝试在自身超时后尽快释放 worker。除快速研判外的 GenAI 调用 MUST 保持现有重试策略。

#### Scenario: 快速研判超时后不重试

- **WHEN** 快速研判的模型请求超时
- **THEN** OpenAI SDK MUST NOT 自动重试
- **AND** 系统 MUST 尽快记录超时状态并释放该次尝试占用的 worker

#### Scenario: 其他调用保留重试

- **WHEN** 完整 Review 描述或 chat 请求超时
- **THEN** 这些调用 MUST 继续使用现有的 SDK 重试策略

### Requirement: 长时间 Review 周期性重新研判

系统 SHALL 在 Review 持续期间周期性重新评估快速研判，而不是只在首次 new 或 update 时尝试。每次重试 MUST 使用该 Review 的最新数据和当前相机配置；Review 结束后 MUST 停止调度，且 MUST NOT 为该 Review 启动新的尝试。

#### Scenario: 长时间 Review 后续出现行为

- **WHEN** 一条 Review 持续超过配置的 `interval`，且后续帧出现可疑行为
- **THEN** 系统 MUST 在后续尝试中重新读取最新 preview 帧并研判
- **AND** 结果 MUST 写入该 Review 的快速研判数据

#### Scenario: Review 结束

- **WHEN** Review 进入结束状态
- **THEN** 系统 MUST 取消尚未触发的重试
- **AND** MUST NOT 为该 Review 启动新的尝试

#### Scenario: 配置变更

- **WHEN** 相机在 Review 期间修改了快速研判配置
- **THEN** 后续重试 MUST 使用当前的启用状态、`interval`、最大次数和模型超时
- **AND** 关闭快速研判后 MUST 停止调度新尝试

#### Scenario: 新 update 到达

- **WHEN** 重试计划已存在时同一 Review 又收到 update
- **THEN** 系统 MUST 更新该 Review 的最新数据
- **AND** MUST NOT 启动并发的第二请求

### Requirement: 快速研判尝试结果一致性

每次快速研判尝试 MUST 使用唯一标识。只有当前尝试的结果可以写入 Review；旧尝试的迟到结果 MUST 被丢弃。新结果 MUST 覆盖同一 Review 的旧快速研判数据，同时 MUST 保留已有 `metadata`、对象、区域和其他 Review 数据。

#### Scenario: 旧尝试迟到

- **WHEN** 旧尝试在更新的一次尝试开始后才返回
- **THEN** 系统 MUST 丢弃旧尝试的结果
- **AND** MUST NOT 覆盖当前尝试的状态或结果

#### Scenario: 新结果覆盖旧结果

- **WHEN** 同一 Review 的后续尝试成功返回
- **THEN** 新的快速研判结果 MUST 覆盖旧结果
- **AND** MUST 更新状态、时间、耗时和行为数据

#### Scenario: 保留其他 Review 数据

- **WHEN** 系统写入新的快速研判结果
- **THEN** 已有完整摘要 `metadata`、对象、区域和其他 Review 数据 MUST 保持不变

### Requirement: 快速研判 worker 不阻塞进程关闭

快速研判的模型调用 SHALL 在固定 2 个后台 worker 中执行，worker MUST NOT 阻止进程退出。正常运行期间，快速研判的触发、取帧、超时、重试、启动间隔限制、单飞和输出语义 MUST 保持不变。进程关闭时，系统 MUST 停止接受新的快速研判任务、取消尚未开始的任务，并释放对应 Review 的 in-flight 状态；正在执行的模型调用 MUST 在既有模型超时或固定关闭等待时间后放弃等待。系统 MUST NOT 因为 provider 不响应超时而无限阻塞进程退出。

#### Scenario: 关闭时取消排队任务

- **WHEN** 维护进程开始关闭且 fast triage 队列中仍有待处理任务
- **THEN** 系统 MUST 取消这些任务并释放对应 Review 的 in-flight 状态
- **AND** MUST NOT 启动新的快速研判

#### Scenario: 关闭时已有模型调用

- **WHEN** 维护进程关闭时已有快速研判模型调用在执行且 provider 不响应超时
- **THEN** 系统 MUST 在固定关闭等待时间后停止等待
- **AND** 进程退出 MUST NOT 被该 worker 无限阻塞

#### Scenario: 正常运行

- **WHEN** 系统未关闭
- **THEN** 快速研判 MUST 继续使用固定的 2 个 worker
- **AND** 既有触发、重试、启动间隔限制、超时和输出行为 MUST 保持不变

### Requirement: 快速研判运行指标采集

系统 SHALL 在快速研判成功返回有效结果后采集该次模型请求的运行指标，并通过 `GET /api/stats` 的 `embeddings` 对象暴露 `fast_triage_speed`（毫秒）和 `fast_triage_events_per_second`（次/秒）。指标 MUST 只统计状态为 `success` 的结果，`timeout`、`failed`、`unavailable` 和 `skipped` MUST NOT 计入。平均耗时 MUST 只包含提交模型请求到返回有效结果的时长，MUST NOT 包含等待 preview 帧或加载帧的时间。指标 MUST 在首次成功样本前省略，MUST 在进程重启后从零开始，且 MUST NOT 改变快速研判结果、Review 数据或既有统计字段。

#### Scenario: 成功结果更新指标

- **WHEN** 一次快速研判成功返回有效结果
- **THEN** 系统 MUST 用本次模型请求耗时更新平均推理时间
- **AND** MUST 增加一次成功完成计数并更新每秒完成次数
- **AND** `GET /api/stats` MUST 返回 `embeddings.fast_triage_speed` 和 `embeddings.fast_triage_events_per_second`

#### Scenario: 非成功结果不计入

- **WHEN** 快速研判以 `timeout`、`failed`、`unavailable` 或 `skipped` 结束
- **THEN** 系统 MUST NOT 更新平均推理时间
- **AND** MUST NOT 增加每秒完成次数

#### Scenario: 耗时不含帧准备

- **WHEN** 快速研判等待 preview 帧或加载帧后才提交模型请求
- **THEN** 记录的平均推理时间 MUST 从提交模型请求时开始计算
- **AND** MUST NOT 包含等待或加载 preview 帧的耗时

#### Scenario: 首次成功前不输出指标

- **WHEN** 当前进程还没有任何成功的快速研判结果
- **THEN** `GET /api/stats` 的 `embeddings` 对象 MUST NOT 包含快速研判统计字段
- **AND** 既有增强功能统计字段 MUST 保持原有行为

### Requirement: 增强功能展示快速研判统计

“设置 -> 运行健康状况 -> 增强功能”统计区域 SHALL 在 `GET /api/stats` 返回快速研判指标后展示“快速行为分析”卡片。卡片 MUST 使用与“核查总结”和“目标描述”一致的两个维度：平均推理时间和每秒推理次数；平均推理时间 MUST 以毫秒数据换算为秒展示，每秒次数 MUST 以次/秒展示。卡片 MUST 复用现有增强功能卡片的阈值图、折线图、更新时间、布局和实时刷新行为。没有快速研判指标时 MUST NOT 显示零值占位卡片，且 MUST NOT 改变其他增强功能卡片或标签页的现有显示条件。

#### Scenario: 有指标时显示两张图

- **WHEN** `GET /api/stats` 返回 `embeddings.fast_triage_speed` 和 `embeddings.fast_triage_events_per_second`
- **THEN** 增强功能统计区域 MUST 显示“快速行为分析”卡片
- **AND** MUST 显示平均推理时间图，单位 MUST 为秒
- **AND** MUST 显示每秒推理次数图，单位 MUST 为次/秒

#### Scenario: 无指标时不显示

- **WHEN** `GET /api/stats` 没有返回快速研判统计字段
- **THEN** 增强功能统计区域 MUST NOT 显示“快速行为分析”卡片
- **AND** MUST NOT 显示零值占位图

#### Scenario: 指标随统计历史更新

- **WHEN** 统计历史或实时统计中出现新的快速研判样本
- **THEN** 卡片 MUST 按现有更新时间刷新两张图
- **AND** MUST 与其他增强功能卡片使用相同的刷新和阈值展示逻辑

#### Scenario: 本地化文案

- **WHEN** 界面语言为英文或简体中文
- **THEN** 卡片标题和两个指标名称 MUST 使用对应语言的本地化文案
- **AND** MUST NOT 显示未翻译的原始统计键名

#### Scenario: 不影响其他增强功能统计

- **WHEN** 快速研判统计卡片显示或隐藏
- **THEN** 语义搜索、人脸识别、车牌识别、核查总结和目标描述卡片 MUST 保持现有显示与数据行为
- **AND** 增强功能标签页的现有可见性条件 MUST 保持不变

### Requirement: 内置快速研判提示词保持精简

内置快速研判提示词 SHALL 在不改变输出 schema 和运行约束的前提下保持紧凑。模板正文 MUST 不超过 2000 个字符，MUST 避免与输出 schema 重复的逐字段校验说明，MUST 保留 `$camera`、`$review_start`、`$zones`、`$people_tracked`、`$frame_times` 和 `$preferred_language` 六个变量，并 MUST 继续要求模型只输出符合 schema 的 JSON。

#### Scenario: 模板长度受限

- **WHEN** 读取内置快速研判提示词模板
- **THEN** 模板正文 MUST 不超过 2000 个字符
- **AND** MUST 仍包含全部六个受支持变量

#### Scenario: 精简后仍保留必要约束

- **WHEN** 检查内置模板内容
- **THEN** 模板 MUST 说明只报告有可见证据的危险行为或现象
- **AND** MUST 说明正常活动不报告
- **AND** MUST 说明输出必须符合结构化 schema
- **AND** MUST 说明 `risk_level` 的 0 无风险、1 可疑行为/现象、2 严重行为/现象三档语义
- **AND** MUST 说明内置模板列举的行为或现象识别后使用 2
- **AND** MUST 避免重复列出仅由 schema 校验的字段规则

#### Scenario: 自定义提示词语义不变

- **WHEN** 相机配置了非空自定义提示词
- **THEN** 系统 MUST 继续完整替换内置模板
- **AND** MUST NOT 因内置模板精简而改变自定义提示词的替换、变量或运行时语义

### Requirement: 内置快速研判提示词与 UI 字段对齐

内置模板 SHALL 明确输出字段在 Review UI 中的用途：`title` 用作核查卡片和告警视频标题，`summary` 用作快速研判弹窗描述，`score` 表示整体紧急程度，`risk_level` 对应 0 无风险、1 可疑行为或现象、2 严重行为或现象。`title` MUST 自包含且不重复 `summary`，`summary` MUST 只补充标题未覆盖的关键信息；`behaviors` MUST 仅作为是否需要人工复核的判定信号和可见证据摘要，合并同类项、按重要性排序，通常 1 到 3 条，确有多个独立危险行为时最多 8 条。内置模板列举的严重行为或现象一旦被识别，`risk_level` MUST 为 2；1 MUST 仅用于未列入该清单、但有可见证据且需要复核的较低严重度危险行为或现象。

#### Scenario: 标题可直接用于 UI

- **WHEN** 模型生成总体标题
- **THEN** 标题 MUST 是可直接展示的完整描述
- **AND** MUST NOT 依赖摘要才能理解
- **AND** MUST NOT 与摘要表达同一信息

#### Scenario: 摘要补充标题

- **WHEN** 模型生成摘要
- **THEN** 摘要 MUST 用一句话补充标题未覆盖的关键信息
- **AND** MUST NOT 逐字重复标题或罗列行为列表

#### Scenario: 风险等级与 UI 标签一致

- **WHEN** 模型输出 `risk_level`
- **THEN** 0 MUST 表示无风险，1 MUST 表示可疑行为/现象，2 MUST 表示严重行为/现象
- **AND** `risk_level` MUST 与 `behaviors` 是否为空及严重程度一致

#### Scenario: 列举行为使用严重等级

- **WHEN** 模型识别出内置模板列举的翻越围栏/闸机、逃票、打斗、摔倒、人群聚集骚乱、着火/烟雾/爆炸、追赶/投掷/破坏或进入限制区域等行为或现象
- **THEN** `risk_level` MUST 为 2
- **AND** MUST NOT 把这行为或现象降为 1 或 0

#### Scenario: 行为列表保持精简

- **WHEN** 帧中存在多个同类或重复的危险行为
- **THEN** 结果 MUST 合并同类项并按重要性排序
- **AND** 行为条目通常为 1 到 3 条
- **AND** 所有达到报告条件的独立危险行为 MUST 保留，且总数 MUST NOT 超过 8 条
- **AND** 每条证据 MUST 简短且只描述可见内容
