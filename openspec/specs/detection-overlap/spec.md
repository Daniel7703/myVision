# detection-overlap Specification

## Purpose

统一项目内检测框重叠度量与后处理语义，为按需检测和区域框合并提供可验证、确定性且边界清晰的共享工具。

## Requirements

### Requirement: 框重叠度量

系统 SHALL 提供向量化的成对框重叠计算，支持 IoU 和 IoS 两种度量，并对空集合、退化框和非有限坐标返回定义明确的结果。

#### Scenario: 计算 IoU 与 IoS

- **WHEN** 调用方提供两组同格式的 xyxy 框
- **THEN** 系统 MUST 返回形状为第一组数量乘以第二组数量的重叠矩阵
- **AND** IoU MUST 按交集面积除以并集面积计算
- **AND** IoS MUST 按交集面积除以两个框中较小的面积计算

#### Scenario: 无交集或接触边界

- **WHEN** 两个框不相交或仅边或角接触
- **THEN** 交集面积 MUST 为零
- **AND** IoU 与 IoS MUST 返回零

#### Scenario: 退化框与非有限输入

- **WHEN** 输入包含宽高为零的框、坐标顺序颠倒的框或 NaN、Inf 坐标
- **THEN** 系统 MUST 将其视为非法或退化输入并返回零重叠
- **AND** 系统 MUST NOT 产生非有限的重叠值

#### Scenario: 空输入

- **WHEN** 任一组框为空
- **THEN** 系统 MUST 返回维度正确的空矩阵
- **AND** 系统 MUST NOT 抛出索引错误

### Requirement: 确定性去重与融合策略

系统 SHALL 提供硬 NMS、NMS-free 合并和加权框融合三种后处理策略，并支持类别感知、类别无关、重叠度量选择及得分阈值。

#### Scenario: 硬 NMS 抑制作用

- **WHEN** 两个同类别框的重叠超过指定阈值且得分不同
- **THEN** 系统 MUST 保留得分较高的框并抑制得分较低的框
- **AND** 当重叠不超过阈值时两个框 MUST 都保留

#### Scenario: 类别感知与类别无关

- **WHEN** 两个不同类别的框完全重叠
- **THEN** 类别感知 NMS MUST 保留两个框
- **AND** 类别无关 NMS MUST 抑制得分较低的框

#### Scenario: 得分并列的确定性

- **WHEN** 两个待处理框得分相同且相互重叠
- **THEN** 系统 MUST 按稳定的框坐标和输入索引规则选择保留项
- **AND** 同一输入重复执行 MUST 返回相同结果顺序

#### Scenario: 合并与加权融合

- **WHEN** 一组重叠框启用 NMS-free 合并或加权框融合
- **THEN** 合并策略 MUST 输出吸收组内框的联合外框并保留最高得分
- **AND** 加权融合策略 MUST 按框得分对组内坐标加权平均并保留最高得分
- **AND** 未参与合并的框 MUST 输出为独立结果

#### Scenario: 得分阈值与非法框

- **WHEN** 调用方设置最低得分阈值或输入包含非有限得分及坐标
- **THEN** 低于阈值的框 MUST 不参与输出
- **AND** 非有限得分或非法框 MUST 按显式校验规则被拒绝或过滤，不得参与配对

### Requirement: 现有调用方兼容迁移

系统 SHALL 将按需宿主检测的分块去重和区域框合并迁移到共享重叠工具，同时保持迁移前的外部行为与像素面积约定兼容。

#### Scenario: 按需宿主检测去重

- **WHEN** 按需宿主检测收集多个分块的宿主候选框
- **THEN** 系统 MUST 按标签类别使用共享 NMS 逻辑进行去重
- **AND** 重复候选的保留与抑制结果 MUST 与迁移前阈值 0.5 的语义一致
- **AND** 检测坐标映射和返回对象结构 MUST 保持不变

#### Scenario: 区域框合并

- **WHEN** 调用方使用 `reduce_boxes` 合并重叠区域框
- **THEN** 系统 MUST 保持簇内并集外框结果和阈值语义不变
- **AND** 内部实现 MUST 改用共享合并逻辑而非独立重复实现

#### Scenario: 像素面积约定显式化

- **WHEN** 调用方使用包含端点像素面积约定的 IoU 与使用半开框约定的共享重叠工具相互转换
- **THEN** 调用方 MUST 通过显式参数声明所用面积约定
- **AND** 边界接触框的计算结果 MUST 与调用方声明一致

#### Scenario: 核心检测器路径不变

- **WHEN** 核心检测器插件执行批量后处理
- **THEN** 系统 MUST 继续使用其现有 `cv2.dnn.NMSBoxes` 路径
- **AND** 共享重叠工具 MUST NOT 强制替换检测器插件的批量 NMS
