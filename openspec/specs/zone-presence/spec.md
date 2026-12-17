# zone-presence Specification

## Purpose

让区域成员判定可按目标框的多个锚点及任一或全部条件配置，同时保持现有默认区域行为的完全兼容；该规格覆盖配置校验、成员判定、现有区域行为联动，以及配置界面与文档同步要求。

## Requirements

### Requirement: 区域锚点配置

系统 SHALL 在区域配置中支持 `anchors` 列表与 `require_all_anchors` 布尔值，并 MUST 拒绝非法锚点名称、空列表、重复锚点及错误类型。

#### Scenario: 默认锚点

- **WHEN** 区域配置未提供 `anchors` 或提供了空配置字段
- **THEN** 系统 MUST 使用仅包含 `bottom_center` 的默认锚点列表
- **AND** `require_all_anchors` MUST 默认为 `false`

#### Scenario: 配置多个锚点

- **WHEN** 用户配置 `anchors` 包含 `bottom_center`、`center` 和 `top_center`
- **THEN** 配置加载 MUST 成功并保留锚点集合
- **AND** 系统 MUST 支持使用任一锚点或全部锚点进行区域成员判定

#### Scenario: 支持全部锚点枚举

- **WHEN** 用户分别配置 `bottom_center`、`center`、`top_center`、`bottom_left`、`bottom_right`、`top_left` 或 `top_right`
- **THEN** 每个合法锚点名称 MUST 被接受
- **AND** 系统 MUST 根据目标框坐标计算出对应锚点位置

#### Scenario: 拒绝非法配置

- **WHEN** 区域配置包含未知锚点名、空锚点列表、重复锚点或非字符串锚点
- **THEN** 配置校验 MUST 失败并返回可定位到该字段的错误
- **AND** 系统 MUST NOT 回退为默认锚点

### Requirement: 任一与全部锚点判定

系统 SHALL 使用区域多边形与目标锚点的位置关系判定成员身份，`require_all_anchors` 为假时任一锚点位于多边形内即满足，`require_all_anchors` 为真时所有锚点都必须位于多边形内。

#### Scenario: 任一锚点在内

- **WHEN** `require_all_anchors` 为假且目标至少一个所选锚点位于区域多边形内或边界上
- **THEN** 目标 MUST 被视为位于该区域内

#### Scenario: 任一锚点均不在内

- **WHEN** `require_all_anchors` 为假且目标所有所选锚点都在区域多边形外
- **THEN** 目标 MUST 不被视为位于该区域内

#### Scenario: 全部锚点在内

- **WHEN** `require_all_anchors` 为真且目标所有所选锚点都位于区域多边形内或边界上
- **THEN** 目标 MUST 被视为位于该区域内

#### Scenario: 部分锚点在内

- **WHEN** `require_all_anchors` 为真且部分锚点在内、部分锚点在外
- **THEN** 目标 MUST 不被视为位于该区域内

### Requirement: 区域行为与默认兼容

区域锚点判定 SHALL 继续驱动现有区域成员状态、事件字段、过滤条件、速度计算、停留时间和调试占用显示，默认配置 MUST 保持与原底边中点判定一致。

#### Scenario: 默认配置行为不变

- **WHEN** 现有区域配置未显式设置新字段
- **THEN** 区域成员判定 MUST 等价于只使用目标框底边中点的原有判定
- **AND** `current_zones`、`entered_zones`、惯性、停留时间和区域过滤结果 MUST 保持兼容

#### Scenario: 多锚点驱动现有区域行为

- **WHEN** 区域配置了多个锚点且目标满足成员条件
- **THEN** 满足条件的区域 MUST 进入现有区域状态计算流程
- **AND** 进入区域、停留计时、速度区域、区域过滤和事件区域字段 MUST 使用同一判定结果

#### Scenario: 调试占用显示

- **WHEN** 调试画面渲染区域占用状态
- **THEN** 区域是否显示为占用 MUST 反映当前锚点判定结果
- **AND** 区域轮廓的现有颜色、线宽和绘制方式 MUST 保持不变

### Requirement: 配置界面与文档同步

系统 SHALL 在区域配置界面、配置类型定义、生成翻译和中英文文档中提供新锚点字段的编辑与说明。

#### Scenario: 配置界面编辑

- **WHEN** 用户编辑区域配置
- **THEN** 界面 MUST 提供锚点多选与 `require_all_anchors` 开关
- **AND** 界面默认值和校验行为 MUST 与后端配置模型一致
- **AND** 所有用户可见文案 MUST 通过国际化键提供英文和中文翻译

#### Scenario: 配置翻译生成

- **WHEN** 执行配置翻译生成脚本
- **THEN** 英文配置翻译 MUST 包含 `anchors` 和 `require_all_anchors` 的标签与说明
- **AND** 中文配置翻译 MUST 提供对应文案

#### Scenario: 区域文档说明

- **WHEN** 用户查阅区域配置文档
- **THEN** 文档 MUST 说明支持的锚点名称、默认值、任一与全部锚点语义及配置示例
