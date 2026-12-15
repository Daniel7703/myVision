# live-debug-flow-overlay Specification

## Purpose
规定实时调试界面的流量统计开关、计数线与方向叠加、当前小时分类计数展示、调试接口参数、新增文案本地化和不改变既有计数行为。

## Requirements
### Requirement: 调试界面提供流量统计开关

系统 SHALL 在实时监控调试界面的选项面板中提供「流量统计」开关，与边界框、区域、画面变动等现有调试选项并列。

#### Scenario: 开关默认关闭

- **WHEN** 用户首次打开某摄像头的调试界面
- **THEN** 「流量统计」开关 MUST 默认处于关闭状态
- **AND** 调试画面 MUST NOT 绘制计数线
- **AND** 界面 MUST NOT 请求该摄像头的流量计数

#### Scenario: 按摄像头记忆开关状态

- **WHEN** 用户为摄像头 `activity` 打开「流量统计」开关并刷新页面
- **THEN** 该摄像头的开关 MUST 保持开启
- **AND** 切换到其他摄像头时 MUST 使用该摄像头自己的开关状态

#### Scenario: 关闭开关

- **WHEN** 用户关闭「流量统计」开关
- **THEN** 后续调试画面 MUST NOT 包含计数线叠加
- **AND** 计数面板 MUST 隐藏

### Requirement: 调试画面叠加计数线与方向

当「流量统计」开关开启时，系统 SHALL 在调试画面中绘制该摄像头所有启用的计数线，并标出每条线的正向。

#### Scenario: 绘制启用计数线

- **WHEN** 摄像头配置了计数线 `mid` 且该线启用
- **THEN** 调试画面 MUST 按相对坐标在对应位置绘制 `mid`
- **AND** 画面 MUST 显示该计数线的名称

#### Scenario: 标出正向

- **WHEN** 计数线配置的正向名称为 `in`
- **THEN** 调试画面 MUST 在计数线上显示指向正向的箭头或等效方向标记
- **AND** 方向标记 MUST 与计数判定使用的正向一致

#### Scenario: 跳过停用的计数线

- **WHEN** 摄像头配置了多条计数线，其中部分计数线 `enabled` 为 false
- **THEN** 调试画面 MUST NOT 绘制停用的计数线

#### Scenario: 没有可用计数线

- **WHEN** 摄像头没有启用的计数线
- **THEN** 调试画面 MUST 只显示原始画面与其他已开启的调试叠加
- **AND** 计数面板 MUST 显示没有可用计数线的空状态

#### Scenario: 调试叠加不影响识别绘制

- **WHEN** 同时开启边界框、区域与流量统计
- **THEN** 所有叠加 MUST 同时出现在调试画面中
- **AND** 计数线叠加 MUST NOT 遮挡或移除既有叠加内容

### Requirement: 展示当前小时分类计数

当「流量统计」开关开启且存在启用的计数线时，系统 SHALL 展示该摄像头当前小时各计数线、各方向的计数。

#### Scenario: 按线与方向展示计数

- **WHEN** 当前小时内计数线 `mid` 记录到正向 `in` 三次、反向 `out` 一次
- **THEN** 计数面板 MUST 分别显示 `mid` 的 `in` 为 3、`out` 为 1
- **AND** 面板 MUST 标明统计时间范围为当前小时

#### Scenario: 计数实时更新

- **WHEN** 调试界面保持打开且产生新的跨越计数
- **THEN** 计数面板 MUST 在固定刷新间隔内更新为最新计数
- **AND** 更新 MUST NOT 需要刷新整个页面

#### Scenario: 当前小时没有计数

- **WHEN** 当前小时内没有发生任何跨越
- **THEN** 每条启用的计数线 MUST 显示计数 0
- **AND** 面板 MUST NOT 隐藏计数线

#### Scenario: 流量统计未启用

- **WHEN** 摄像头的 `flow_counting.enabled` 为 false
- **THEN** 计数面板 MUST 显示流量统计未启用的提示
- **AND** 已配置的计数线仍 MAY 作为调线参考显示在画面上

#### Scenario: 计数请求失败

- **WHEN** 查询当前小时计数失败
- **THEN** 计数面板 MUST 显示可重试的错误状态
- **AND** 调试画面与计数线叠加 MUST 继续正常工作

### Requirement: 调试接口支持计数线叠加参数

系统 SHALL 允许调试画面请求通过可选参数控制是否绘制计数线，并保持现有相机权限检查不变。

#### Scenario: 请求绘制计数线

- **WHEN** 客户端请求最新帧或 MJPEG 调试流并带上 `flow=1`
- **THEN** 返回的画面 MUST 包含启用计数线的叠加
- **AND** 请求 MUST 继续受该摄像头的访问权限约束

#### Scenario: 未请求绘制计数线

- **WHEN** 客户端未提供 `flow` 参数或提供 `flow=0`
- **THEN** 返回的画面 MUST NOT 包含计数线叠加
- **AND** 其他调试参数的行为 MUST 保持不变

#### Scenario: 未配置流量统计

- **WHEN** 开启 `flow=1` 但摄像头没有启用的计数线
- **THEN** 接口 MUST 正常返回画面
- **AND** 画面中 MUST NOT 出现计数线或错误标记

### Requirement: 新增界面文案完成本地化

系统 SHALL 为调试界面新增的开关、计数面板和空状态提供中英文文案，并复用现有界面语言。

#### Scenario: 中文界面

- **WHEN** 界面语言为简体中文
- **THEN** 开关、方向名称、时间范围、空状态与错误提示 MUST 显示中文
- **AND** 界面 MUST NOT 出现硬编码的英文文案

#### Scenario: 英文界面

- **WHEN** 界面语言为英文
- **THEN** 上述新增文案 MUST 显示英文

### Requirement: 调试叠加不改变计数与既有行为

系统 SHALL 将调试叠加限制为只读展示，不得改变流量统计、事件、核查或录制结果。

#### Scenario: 打开调试开关不产生计数

- **WHEN** 用户开启或关闭调试界面的流量统计开关
- **THEN** 系统 MUST NOT 新增、删除或修改任何 `FlowCount` 记录
- **AND** 跨越判定与计数写入 MUST 保持不变

#### Scenario: 默认行为不变

- **WHEN** 用户从未开启调试界面的流量统计开关
- **THEN** 调试界面 MUST 维持现有默认画面与选项
- **AND** 系统 MUST NOT 发起额外的流量统计查询

