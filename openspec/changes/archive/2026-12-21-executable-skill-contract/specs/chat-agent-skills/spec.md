# Spec Delta

## ADDED Requirements

### Requirement: 可选清单扩展字段

`SKILL.md` front matter MAY 额外声明 `version`、`parameters` 与 `capabilities`。未声明这些字段的 skill MUST 保持现有加载、渐进披露与按名字启用的行为，front matter 校验 MUST NOT 因缺少这些字段而失败。

#### Scenario: 只含 name 与 description 的 skill 仍然有效

- **WHEN** 一个 skill 的 front matter 只有 `name` 与 `description`
- **THEN** 系统 MUST 照常发现并加载该 skill
- **AND** MUST NOT 把它报告为失败 skill

#### Scenario: 声明扩展字段的 skill 被接受

- **WHEN** 一个 skill 的 front matter 额外声明 `version`、`parameters` 或 `capabilities`
- **THEN** 系统 MUST 接受这些字段并按声明解析
- **AND** MUST NOT 要求其他 skill 也声明这些字段

#### Scenario: 未知字段不影响加载

- **WHEN** 一个 skill 的 front matter 含有系统不认识的额外字段
- **THEN** 系统 MUST 继续加载该 skill
- **AND** MUST NOT 因未知字段把该 skill 报告为失败

### Requirement: 技能类型由能力声明决定

声明了运行期能力（`capabilities`）的 skill MUST 被识别为进程型技能并交给可执行技能运行时承载。未声明运行期能力的 skill MUST 继续按提示词型处理，名称与描述常驻上下文、正文按需加载的行为 MUST 保持不变。

#### Scenario: 声明运行期能力

- **WHEN** 一个 skill 的 front matter 声明了运行期能力
- **THEN** 系统 MUST 把它识别为进程型技能
- **AND** MUST NOT 把它的正文常驻上下文

#### Scenario: 未声明运行期能力

- **WHEN** 一个 skill 的 front matter 没有声明运行期能力
- **THEN** 系统 MUST 按提示词型 skill 处理它
- **AND** 渐进披露与按名字启用的现有行为 MUST 保持不变

### Requirement: 类型化参数声明校验

声明了 `parameters` 的 skill MUST 为每个参数给出名称、类型与是否必填，并 MAY 给出默认值与取值约束。系统 MUST 校验参数声明本身，声明不合法时 MUST 给出可读原因，MUST NOT 让其他 skill 的加载失败。

#### Scenario: 合法参数声明

- **WHEN** 一个 skill 声明的每个参数都含名称、类型与是否必填
- **THEN** 系统 MUST 接受该声明
- **AND** MUST 保留声明中的默认值与取值约束

#### Scenario: 缺少名称或类型

- **WHEN** 一个 skill 声明的参数缺少名称或类型
- **THEN** 系统 MUST 判定该参数声明不合法
- **AND** MUST 给出指出字段的可读原因

#### Scenario: 重复名称或未知类型

- **WHEN** 一个 skill 声明的参数出现重复名称或不受支持的类型
- **THEN** 系统 MUST 判定该参数声明不合法
- **AND** MUST 给出可读原因

### Requirement: 无效可选元数据报告为失败 skill

`version`、`parameters` 或 `capabilities` 声明不合法时，系统 MUST 把该 skill 列入加载失败项并给出可读原因，MUST NOT 中断其他 skill 的加载，也 MUST NOT 让发现结果或管理列表整体失败。

#### Scenario: 无效版本声明

- **WHEN** 一个 skill 的 `version` 不是合法版本标识
- **THEN** 系统 MUST 把该 skill 报告为失败并给出可读原因
- **AND** 其他有效 skill MUST 继续返回

#### Scenario: 无效能力声明

- **WHEN** 一个 skill 的 `capabilities` 不是非空字符串列表
- **THEN** 系统 MUST 把该 skill 报告为失败并给出可读原因
- **AND** MUST NOT 让该 skill 出现在可启用列表中

#### Scenario: 失败原因不泄露内容

- **WHEN** 系统报告一个因元数据无效而失败的 skill
- **THEN** 失败原因 MUST 只包含可读问题描述与相关字段名
- **AND** MUST NOT 包含 `SKILL.md` 正文、脚本内容或配置根内容

### Requirement: 参数在管理接口与界面中类型化暴露

系统 SHALL 在管理员只读接口与技能管理界面中，为声明了 `parameters` 的 skill 展示每个参数的名称、类型、是否必填、默认值与取值约束，并按声明渲染为类型化输入字段。管理员提交参数值时系统 MUST 按声明校验，非法值 MUST 被拒绝并给出可读错误。

#### Scenario: 展示类型化参数

- **WHEN** 管理员查看一个声明了 `parameters` 的 skill
- **THEN** 接口与界面 MUST 返回每个参数的名称、类型、是否必填、默认值与取值约束
- **AND** 界面 MUST 按声明的类型渲染输入字段

#### Scenario: 非法参数值被拒绝

- **WHEN** 管理员提交不符合声明类型或取值约束的参数值
- **THEN** 系统 MUST 拒绝该值并给出可读错误
- **AND** MUST NOT 让该值生效

#### Scenario: 未声明参数的 skill 不显示参数

- **WHEN** 管理员查看一个没有声明 `parameters` 的 skill
- **THEN** 接口与界面 MUST NOT 为它返回或显示参数
- **AND** 该 skill 的现有展示 MUST 保持不变

#### Scenario: 不暴露 skill 内容

- **WHEN** 管理员读取带参数的 skill 信息
- **THEN** 响应 MUST NOT 包含 `SKILL.md` 正文、脚本内容、密钥或数据库信息

### Requirement: 技能注册信息只读可见

系统 SHALL 在管理员只读接口与技能管理界面中展示每个有效 skill 的注册信息：来源、状态、声明的版本、声明的能力、平台与依赖要求提示，以及该技能可解锁的界面项。注册信息 MUST 只读展示，MUST NOT 提供修改入口。

#### Scenario: 展示注册信息

- **WHEN** 管理员查看技能列表
- **THEN** 每个有效 skill MUST 包含来源、状态、声明的版本与声明的能力
- **AND** MUST 包含平台与依赖要求提示以及可解锁的界面项

#### Scenario: 注册信息只读

- **WHEN** 管理员在技能管理界面查看注册信息
- **THEN** 界面 MUST NOT 提供修改来源、状态、版本或能力的入口
- **AND** 启用集合的现有保存行为 MUST 保持不变

#### Scenario: 失败 skill 不展示注册信息

- **WHEN** 一个 skill 因元数据无效而加载失败
- **THEN** 列表 MUST 只显示它的名称与可读失败原因
- **AND** MUST NOT 把它当作可启用项

### Requirement: 智能体写工具不创建进程型技能

`create_skill` 与 `update_skill` MUST 只生成或替换提示词型 `SKILL.md`，MUST NOT 写入运行期能力声明、可执行文件或进程入口。通过写工具创建的 skill MUST 保持提示词型，现有写入、校验、原子替换与审计行为 MUST 保持不变。

#### Scenario: 创建的 skill 保持提示词型

- **WHEN** 管理员通过 `create_skill` 创建一个 skill
- **THEN** 生成的 `SKILL.md` MUST NOT 包含运行期能力声明
- **AND** 该 skill MUST 按提示词型 skill 加载

#### Scenario: 拒绝写入可执行内容

- **WHEN** 请求试图通过写工具写入可执行文件、进程入口或运行期能力声明
- **THEN** 请求 MUST 被拒绝并给出可读错误
- **AND** 磁盘 MUST NOT 产生变化
