# detection-model-manager Specification

## Purpose

提供独立的检测模型管理能力，让管理员导入、校验、查看和删除检测模型，为全局默认与每路相机分配模型，同时保留现有配置表单和回滚路径。

## Requirements

### Requirement: 独立模型管理页

系统 SHALL 在 Settings > System > Detection models 提供独立管理页，包含 Manage 和 Advanced 两个视图；Manage 提供模型目录、导入和相机分配，Advanced 保留现有 `models` 配置表单。

#### Scenario: 打开模型管理页

- **WHEN** 已认证用户进入 Settings > System > Detection models
- **THEN** 页面显示 Manage 和 Advanced 两个视图
- **AND** Manage 视图显示当前模型目录和相机分配入口

#### Scenario: 使用高级配置

- **WHEN** 用户切换到 Advanced 视图
- **THEN** 页面显示现有 `models` 配置表单
- **AND** 现有字段、校验、保存和重启提示保持可用

### Requirement: 模型目录与状态

系统 SHALL 在 Manage 视图列出每个已配置模型的 scene、模型文件、硬件设备、使用该模型的相机、加载状态、最近推理速度和运行时状态。运行时状态 SHALL 为 running、starting、stopping、stopped、error 之一；状态不可用时 SHALL 显示明确的未知状态，而不是错误值。已停止模型 SHALL 不再显示旧的推理速度或 PID。条目 SHALL 同时显示优化产物的后端、格式、来源与回退原因。

#### Scenario: 查看多个模型

- **WHEN** 配置中存在多个模型 scene
- **THEN** 每个 scene 显示为独立条目
- **AND** 条目列出对应文件、设备和引用它的相机

#### Scenario: 状态不可用

- **WHEN** 检测器尚未上报推理速度或加载状态
- **THEN** 对应字段显示未知状态
- **AND** 页面其余内容仍然可用

#### Scenario: 查看已停止模型

- **WHEN** 管理员停止某个模型
- **THEN** 该模型行显示 stopped
- **AND** 推理速度显示为不可用
- **AND** 不再显示停止前的 PID 或旧速度

#### Scenario: 查看优化产物信息

- **WHEN** 管理员查看某个已加载模型的条目
- **THEN** 条目显示优化状态与所选后端
- **AND** 显示产物格式、来源以及回退或降级原因

#### Scenario: 优化信息不可用

- **WHEN** 检测器尚未上报优化状态
- **THEN** 优化字段显示明确的未知状态
- **AND** 条目其余字段仍然可用

### Requirement: 模型导入

系统 SHALL 允许管理员通过文件上传或 HTTPS URL 导入 ONNX 模型、OpenVINO IR（`.xml` 与同名 `.bin`）以及配套 labelmap，并将文件保存到 `model_cache`，不得写入版本控制目录。

#### Scenario: 上传 ONNX 模型

- **WHEN** 管理员上传 `.onnx` 文件和匹配的 labelmap
- **THEN** 系统保存文件并返回可用的模型标识
- **AND** 导入结果包含输入尺寸、布局、像素格式、数据类型和输出形状

#### Scenario: 从 URL 导入

- **WHEN** 管理员提交一个 HTTPS 模型 URL
- **THEN** 系统下载文件到临时位置并在校验通过后原子保存
- **AND** 导入结果记录来源 URL 和文件摘要

#### Scenario: OpenVINO 文件不完整

- **WHEN** 管理员只上传 OpenVINO `.xml` 而缺少同名 `.bin`
- **THEN** 系统拒绝导入
- **AND** 返回缺失文件的明确错误

### Requirement: 模型校验与兼容性

系统 SHALL 在导入和保存前校验模型输入输出、labelmap 类别数和 Frigate 后处理兼容性；SHALL 拒绝路径穿越、错误扩展名、超大文件、非 4D 或动态空间维度输入、缺少输出的模型，以及端到端 `(1, 300, 6)` 输出头。

#### Scenario: 校验 YOLO26n 默认导出

- **WHEN** 管理员导入使用默认 one-to-many 头的 YOLO26n 模型并提供 COCO-80 labelmap
- **THEN** 系统识别输入为 `1x3x640x640`、输出为 `1x84x8400`
- **AND** 校验通过并套用 `yolo-generic`、NCHW、RGB、float 预设

#### Scenario: 拒绝端到端输出头

- **WHEN** 模型输出形状为 `(1, 300, 6)`
- **THEN** 系统拒绝该模型
- **AND** 错误信息说明当前后处理不支持端到端输出头

#### Scenario: labelmap 类别数不匹配

- **WHEN** labelmap 的类别数与模型输出类别数不一致
- **THEN** 系统拒绝导入或保存
- **AND** 返回期望类别数与实际类别数

#### Scenario: 非法路径或扩展名

- **WHEN** 导入请求包含路径穿越、非白名单扩展名或超过大小限制的文件
- **THEN** 系统拒绝请求
- **AND** 不写入 `model_cache` 之外的任何路径

### Requirement: 模型分配与重启

系统 SHALL 支持将任一已校验模型设为全局 `default`，并允许每路相机通过 `detect.scene` 选择模型；未设置 scene 的相机 SHALL 使用全局 `default`。保存分配后 SHALL 明确提示需要重启检测进程。

#### Scenario: 设置全局默认

- **WHEN** 管理员把一个模型设为全局 default
- **THEN** 配置中的 `default` scene 指向该模型
- **AND** 未单独指定 scene 的相机使用该模型

#### Scenario: 为单路相机分配

- **WHEN** 管理员为某路相机选择另一个模型 scene
- **THEN** 该相机的 `detect.scene` 更新为所选 scene
- **AND** 其他相机的分配不受影响

#### Scenario: 批量应用与重启提示

- **WHEN** 管理员把同一模型批量应用到多路相机并保存
- **THEN** 所有选中相机的 `detect.scene` 更新
- **AND** 保存结果提示必须重启检测进程才能生效

### Requirement: 模型删除与回滚

系统 SHALL 允许管理员删除由模型管理页导入的模型及其文件；SHALL 拒绝删除 Frigate+ 模型、系统自带模型或 `model_cache` 之外的路径。删除被相机引用的模型时 SHALL 要求先重新分配或确认回退到 `default`。

#### Scenario: 删除导入模型

- **WHEN** 管理员删除一个未被相机引用的导入模型
- **THEN** 系统删除对应导入目录和元数据
- **AND** 模型不再出现在目录中

#### Scenario: 删除被引用的模型

- **WHEN** 管理员删除仍被某路相机使用的模型
- **THEN** 系统阻止删除或要求先重新分配
- **AND** 不会留下指向不存在模型的 scene

#### Scenario: 回滚到 MobileDet

- **WHEN** 管理员把相机 scene 改回 `default` 或删除 YOLO26n 分配
- **THEN** 相机继续使用原有 MobileDet 默认模型
- **AND** 不需要修改手写 YAML 或重新导入权重

### Requirement: 安全、许可与兼容性

模型导入、校验和删除 API SHALL 仅允许管理员调用；系统 SHALL 对 URL 导入拒绝 loopback、私网、链路本地地址和跳转到这些地址的重定向，并 SHALL 在导入界面显示 YOLO26 的 AGPL-3.0 许可提示。现有 `models` 字段、Frigate+、profiles/overrides 和手写 YAML SHALL 保持兼容。

#### Scenario: 非管理员调用

- **WHEN** 非管理员用户请求模型导入、校验或删除
- **THEN** API 返回 403
- **AND** 不创建、修改或删除任何模型文件

#### Scenario: 拒绝内网 URL

- **WHEN** 管理员提交指向 localhost、私网或链路本地地址的模型 URL
- **THEN** 系统拒绝下载
- **AND** 返回 URL 不允许的错误

#### Scenario: 保留现有配置能力

- **WHEN** 用户继续使用现有 `models` 表单、Frigate+ 模型、profiles/overrides 或手写 YAML
- **THEN** 原有配置和保存流程继续工作
- **AND** 模型管理页不会覆盖或删除这些模型

### Requirement: 模型运行时启停

系统 SHALL 允许管理员在模型目录对每个已配置模型执行 Start 和 Stop。Stop SHALL 结束该模型全部 detector 进程并释放其设备资源；Start SHALL 按原设备重建进程，并在模型加载完成后恢复运行。同一模型的多个 detector 进程 SHALL 作为一个整体启停。

#### Scenario: 停止运行中的模型

- **WHEN** 管理员确认停止一个 running 模型
- **THEN** 系统将该模型状态置为 stopping
- **AND** 结束该模型的全部 detector 进程
- **AND** 清空该 scene 的检测队列
- **AND** 状态最终变为 stopped

#### Scenario: 启动已停止的模型

- **WHEN** 管理员对 stopped 模型点击 Start
- **THEN** 状态变为 starting
- **AND** 系统按原设备创建 detector 进程
- **AND** 全部 detector 就绪后状态变为 running

#### Scenario: 启动失败回滚

- **WHEN** 任一 detector 在启动超时前未就绪或进程提前退出
- **THEN** 系统停止本次已经启动的进程
- **AND** 模型状态变为 error
- **AND** 使用该模型的相机保持暂停目标检测

#### Scenario: 多设备整体启停

- **WHEN** 模型配置了多个设备
- **THEN** 所有设备进程同时进入 stopping 或 starting
- **AND** 不会出现部分设备运行、部分设备停止的稳定状态

#### Scenario: 转换中的重复操作

- **WHEN** 模型处于 starting 或 stopping
- **THEN** 新的 Start 或 Stop 请求返回冲突
- **AND** 当前转换继续执行

#### Scenario: 非管理员操作

- **WHEN** 非管理员调用 Start 或 Stop API
- **THEN** 请求被拒绝
- **AND** 模型状态不变

### Requirement: 相机暂停与恢复

系统 SHALL 在停止被相机引用的模型时暂停这些相机的目标检测，并在模型成功启动后自动恢复。暂停期间 SHALL 保留运动检测、录像和相机运行；SHALL NOT 向已停止模型的检测队列提交推理请求。停止确认 SHALL 列出受影响相机，并建议先把相机分配到其他模型。

#### Scenario: 停止被相机引用的模型

- **WHEN** 管理员停止一个被多路相机使用的模型
- **THEN** 确认框列出受影响相机
- **AND** 确认后这些相机暂停目标检测
- **AND** 录像、运动检测和相机本身继续运行

#### Scenario: 启动后恢复

- **WHEN** 已停止模型成功启动并进入 running
- **THEN** 使用该模型的相机自动恢复目标检测
- **AND** 不需要重启 Frigate 或相机进程

#### Scenario: 停止默认模型

- **WHEN** 管理员停止 scene 为 default 的模型
- **THEN** 确认框说明所有未单独指定 scene 的相机都会暂停
- **AND** 允许管理员继续停止

#### Scenario: 停止无相机引用的模型

- **WHEN** 管理员停止一个没有相机使用的模型
- **THEN** 不暂停任何相机
- **AND** 该模型的 detector 进程仍被停止

### Requirement: 停止状态持久化

系统 SHALL 将管理员主动停止的模型状态持久化到 config 目录的运行时状态文件，并在 Frigate 重启后恢复停止状态和相关相机的暂停状态。持久化条目 SHALL 包含模型配置指纹；当模型路径、设备或输入参数变化导致指纹不匹配时，系统 SHALL 忽略旧条目并按当前自动启动策略处理该模型。Start 请求 SHALL 清除对应停止条目；启动失败产生的 error SHALL NOT 持久化为停止。任何自动启动策略下，管理员主动停止的模型 MUST NOT 被自动启动。

#### Scenario: 重启后保持停止

- **WHEN** 管理员停止模型后重启 Frigate
- **THEN** 该模型不会自动启动
- **AND** 模型状态显示为 stopped
- **AND** 使用该模型的相机从启动开始暂停目标检测
- **AND** 任何自动启动策略下该模型都不会被自动启动

#### Scenario: 启动后清除持久化

- **WHEN** 管理员启动一个已持久化停止的模型
- **THEN** 系统清除该 scene 的停止条目
- **AND** 后续重启按当前自动启动策略决定是否启动该模型

#### Scenario: 配置变化使旧状态失效

- **WHEN** 停止模型的 path、devices 或输入参数被修改后重启 Frigate
- **THEN** 旧停止条目的指纹不匹配
- **AND** 系统忽略该条目并按当前自动启动策略处理新配置

#### Scenario: 状态文件损坏

- **WHEN** 状态文件缺失或 JSON 损坏
- **THEN** 系统按未停止处理并遵循当前自动启动策略
- **AND** 记录错误但不阻止 Frigate 启动

### Requirement: 生命周期状态与故障处理

系统 SHALL 在 stats 中暴露每个 detector 的运行时状态，并让 watchdog 只检查 running 模型。starting、stopping、stopped、error 状态 SHALL 跳过 watchdog 的自动重启；running 模型的意外退出 SHALL 保持现有 watchdog 行为。停止后 SHALL 清除旧 PID、推理速度和 detection_start。

#### Scenario: watchdog 跳过主动停止

- **WHEN** 模型处于 stopped 状态
- **THEN** watchdog 不会因为该模型进程不存在而重启 Frigate

#### Scenario: 启动失败不触发重启循环

- **WHEN** 运行时 Start 失败并进入 error
- **THEN** 相机保持暂停
- **AND** watchdog 不会反复重启 Frigate
- **AND** 管理员可以再次点击 Start

#### Scenario: stats 反映停止状态

- **WHEN** 模型被停止
- **THEN** stats 中该 detector 的 state 为 stopped
- **AND** pid 为空
- **AND** inference_speed 为 0

#### Scenario: 运行中意外退出

- **WHEN** running 模型的 detector 进程意外退出
- **THEN** watchdog 保持现有的 Frigate 重启行为
- **AND** 不会把意外退出误判为管理员主动停止

### Requirement: 训练产物的来源标识

模型目录 SHALL 为每个条目显示来源；由本系统训练产生的模型 MUST 标记为系统内训练，并 MUST 显示其基础模型、数据集版本与训练任务标识，其余目录字段与运行时状态显示规则保持不变。

#### Scenario: 训练产物显示来源与训练信息

- **WHEN** 管理员在 Manage 视图查看一个由本系统训练产生的模型
- **THEN** 条目 MUST 标记来源为系统内训练
- **AND** 条目 MUST 显示基础模型、数据集版本与训练任务标识

#### Scenario: 页面导入模型来源不变

- **WHEN** 管理员查看由模型管理页导入的模型
- **THEN** 条目 MUST 保持原有来源显示
- **AND** 训练信息字段 MUST 不出现在该条目上

#### Scenario: 训练信息缺失

- **WHEN** 某个训练产物的训练信息无法读取
- **THEN** 对应字段 MUST 显示明确的未知状态
- **AND** 页面其余内容仍然可用

### Requirement: 训练产物入库校验

训练产物进入模型目录前 MUST 通过与页面导入模型相同的输入输出、labelmap 类别数与后处理兼容性校验；校验不通过的产物 MUST NOT 进入模型目录，也 MUST NOT 成为可分配的场景。

#### Scenario: 校验通过后进入目录

- **WHEN** 训练产物通过与导入模型相同的校验
- **THEN** 产物 MUST 出现在模型目录中
- **AND** 产物 MUST 可以被分配给相机或设为全局默认

#### Scenario: 输出头不兼容被拒绝

- **WHEN** 训练产物的输出形状不被当前后处理支持
- **THEN** 系统 MUST 拒绝该产物进入模型目录
- **AND** 错误信息 MUST 说明不兼容的原因

#### Scenario: 类别数不匹配被拒绝

- **WHEN** 训练产物附带的类别定义与模型输出类别数不一致
- **THEN** 系统 MUST 拒绝该产物进入模型目录
- **AND** 错误信息 MUST 返回期望类别数与实际类别数

#### Scenario: 拒绝时不留下部分文件

- **WHEN** 训练产物校验失败
- **THEN** 系统 MUST NOT 在模型目录中留下该产物的任何文件
- **AND** 现有模型条目 MUST 保持不变

### Requirement: 训练产物的删除与引用保护

训练产物 MUST 沿用页面导入模型的删除与引用保护规则：仍被场景或相机引用时 MUST 拒绝删除或要求先重新分配，删除 MUST 只移除受控目录中该产物的文件，MUST NOT 删除数据集、训练任务记录或其他模型。

#### Scenario: 删除未被引用的训练产物

- **WHEN** 管理员删除一个未被任何场景或相机引用的训练产物
- **THEN** 系统 MUST 删除该产物在受控目录中的文件与元数据
- **AND** 该产物 MUST 不再出现在模型目录中

#### Scenario: 删除被引用的训练产物

- **WHEN** 管理员删除一个仍被某路相机或某个场景使用的训练产物
- **THEN** 系统 MUST 阻止删除或要求先重新分配
- **AND** MUST NOT 留下指向不存在模型的场景

#### Scenario: 删除不影响数据集与任务记录

- **WHEN** 管理员删除一个训练产物
- **THEN** 训练任务记录与数据集版本 MUST 保持不变
- **AND** 其他模型及其文件 MUST 保持不变

#### Scenario: 拒绝删除受控目录之外的路径

- **WHEN** 删除请求指向受控目录之外的路径或系统自带模型
- **THEN** 系统 MUST 拒绝该请求
- **AND** MUST NOT 删除任何文件

### Requirement: 训练产物的场景分配

训练产物的分配 MUST 复用现有全局 default 与每路相机 detect.scene 机制；保存分配后 MUST 提示需要重启检测进程，且 MUST NOT 引入独立的分配通道。

#### Scenario: 设为全局默认

- **WHEN** 管理员把一个训练产物设为全局 default
- **THEN** 配置中的 default 场景 MUST 指向该模型
- **AND** 未单独指定场景的相机 MUST 使用该模型

#### Scenario: 分配给单路相机

- **WHEN** 管理员为某路相机选择训练产物的场景
- **THEN** 该相机的 detect.scene MUST 更新为所选场景
- **AND** 其他相机的分配 MUST 不受影响

#### Scenario: 保存后提示重启

- **WHEN** 管理员保存包含训练产物的分配
- **THEN** 保存结果 MUST 提示必须重启检测进程才能生效
- **AND** 重启前当前生效的检测行为 MUST 保持不变

### Requirement: 训练产物的许可提示

训练产物 MUST 沿用导入界面的许可提示：条目 MUST 显示其基础模型的许可标识，许可信息缺失时 MUST 显示为未声明，而不是省略该字段。

#### Scenario: 显示基础模型许可

- **WHEN** 管理员查看一个训练产物
- **THEN** 条目 MUST 显示该产物基础模型的许可标识
- **AND** 许可标识 MUST 与基础模型记录一致

#### Scenario: 许可未声明

- **WHEN** 训练产物的基础模型没有许可信息
- **THEN** 条目 MUST 显示许可为未声明
- **AND** MUST NOT 省略许可字段

#### Scenario: 许可随产物保留

- **WHEN** 训练产物上线后被查看或被删除前确认
- **THEN** 许可标识 MUST 始终可见
- **AND** 许可标识 MUST NOT 因上线操作而改变

### Requirement: 模型自动启动策略

系统 SHALL 提供模型自动启动策略，取值为按持久化状态恢复或显式不自动启动，默认 MUST 为按持久化状态恢复。无论策略取值如何，管理员主动停止的模型 MUST NOT 被自动启动。

#### Scenario: 默认策略按持久化状态恢复

- **GIVEN** 未显式配置自动启动策略
- **WHEN** Frigate 重启
- **THEN** 未被持久化停止的模型按配置启动
- **AND** 被持久化停止的模型保持 stopped

#### Scenario: 显式不自动启动

- **GIVEN** 自动启动策略为显式不自动启动
- **WHEN** Frigate 重启
- **THEN** 所有模型保持 stopped 且不启动 detector 进程
- **AND** 使用这些模型的相机暂停目标检测

#### Scenario: 策略不覆盖手动停止

- **GIVEN** 某模型由管理员主动停止并已持久化
- **WHEN** 在任何自动启动策略下重启 Frigate
- **THEN** 该模型 MUST NOT 被自动启动
- **AND** 使用该模型的相机保持暂停目标检测

#### Scenario: 非法策略值被拒绝

- **WHEN** 管理员提交未定义的自动启动策略值
- **THEN** 配置校验失败
- **AND** 提示列出允许的策略取值

### Requirement: 手动启停优先于自动启动策略

系统 SHALL 在任何自动启动策略下保持现有手动 Start 与 Stop 语义：手动 Start MUST 启动模型并清除持久化停止条目，手动 Stop MUST 停止模型并持久化停止状态。策略变更 MUST NOT 在运行中启动或停止任何模型。

#### Scenario: 不自动启动策略下手动启动

- **GIVEN** 自动启动策略为显式不自动启动
- **AND** 某模型处于 stopped
- **WHEN** 管理员对该模型点击 Start
- **THEN** 模型状态变为 starting
- **AND** 全部 detector 就绪后状态变为 running
- **AND** 使用该模型的相机恢复目标检测

#### Scenario: 手动停止后保持停止

- **GIVEN** 自动启动策略为按持久化状态恢复
- **WHEN** 管理员停止模型后重启 Frigate
- **THEN** 该模型保持 stopped
- **AND** 使用该模型的相机从启动开始暂停目标检测

#### Scenario: 策略变更不影响运行中模型

- **GIVEN** 某模型处于 running
- **WHEN** 管理员修改自动启动策略
- **THEN** 该模型状态保持 running
- **AND** 新策略在下次重启后生效

### Requirement: 治理状态纳入模型运行时统计

系统 SHALL 在模型运行时状态与统计中包含治理状态：治理启用标记、按相机分别给出的当前档位与上限及丢弃计数，以及每个 detector 的 p50、p95、p99 分位耗时。这些字段 MUST 随现有统计接口暴露，且 MUST NOT 改变现有 state、pid、inference_speed 与 detection_start 的语义。

#### Scenario: 运行中模型暴露治理状态

- **GIVEN** 模型处于 running 且治理已启用
- **WHEN** 读取现有统计接口
- **THEN** 该模型条目包含治理启用标记
- **AND** 按相机分别给出当前档位、上限与丢弃计数
- **AND** 每个 detector 的 p50、p95、p99 可见

#### Scenario: 治理未启用

- **GIVEN** 治理未启用
- **WHEN** 读取现有统计接口
- **THEN** 治理启用标记为关闭
- **AND** 档位与上限标记为不可用
- **AND** 现有统计字段照常返回

#### Scenario: 分位耗时无样本

- **GIVEN** 统计窗口内没有完成的推理
- **WHEN** 读取现有统计接口
- **THEN** 分位耗时标记为不可用
- **AND** 不返回 0 或停止前的旧值

#### Scenario: 现有字段语义不变

- **WHEN** 现有消费者读取 state、pid、inference_speed 与 detection_start
- **THEN** 取值语义与治理引入前一致
- **AND** 治理字段不影响这些字段的取值

### Requirement: 停止与故障模型的治理状态

系统 SHALL 在模型处于 starting、stopping、stopped 或 error 时清除其旧治理数值并标记为不可用，MUST NOT 在统计或模型管理页显示停止前的档位、丢弃计数或分位耗时。

#### Scenario: 停止后不显示旧治理数值

- **WHEN** 管理员停止某个模型
- **THEN** 统计中该模型的治理数值被清除并标记为不可用
- **AND** 不显示停止前的分位耗时或丢弃计数

#### Scenario: 启动失败后的治理状态

- **GIVEN** 运行时 Start 失败并进入 error
- **WHEN** 读取现有统计接口
- **THEN** 治理数值标记为不可用
- **AND** 使用该模型的相机保持暂停目标检测

#### Scenario: 重新启动后重新累计

- **WHEN** 模型重新启动并进入 running
- **THEN** 治理数值从空窗口重新累计
- **AND** 不沿用停止前的计数与分位值

### Requirement: 模型管理页展示治理状态

系统 SHALL 在模型管理页的模型条目显示治理状态：治理是否启用、绑定相机各自的当前档位与上限及丢弃计数，以及该模型的分位耗时；数值不可用时 SHALL 显示明确的未知状态。

#### Scenario: 显示治理状态

- **WHEN** 管理员打开模型管理页
- **THEN** 每个模型条目显示治理启用状态
- **AND** 列出绑定相机各自的档位、上限与丢弃计数
- **AND** 显示该模型的分位耗时

#### Scenario: 治理数值不可用

- **GIVEN** 某模型的治理数值不可用
- **WHEN** 管理员查看该条目
- **THEN** 对应字段显示明确的未知状态
- **AND** 条目其余字段仍然可用

#### Scenario: 已停止模型不显示旧值

- **GIVEN** 某模型处于 stopped
- **WHEN** 管理员查看该条目
- **THEN** 不显示停止前的治理数值
- **AND** 治理字段显示为不可用

### Requirement: 优化产物存储位置与导入校验

系统 SHALL 把优化产物保存在 `model_cache` 内的模型目录中，并沿用现有的导入校验与路径规则。系统 MUST 拒绝指向 `model_cache` 之外的优化产物路径、路径穿越和错误扩展名，MUST NOT 覆盖或替换用户导入的原始模型文件。

#### Scenario: 产物写入模型缓存目录

- **WHEN** 系统为某个模型生成优化产物
- **THEN** 产物 SHALL 位于该模型在 `model_cache` 内的目录
- **AND** MUST NOT 写入版本控制目录或其他路径

#### Scenario: 拒绝缓存目录外的产物路径

- **WHEN** 管理员提交指向 `model_cache` 之外或包含路径穿越的优化产物路径
- **THEN** 系统 SHALL 拒绝该请求
- **AND** 不读取或写入该路径

#### Scenario: 产物沿用导入校验

- **WHEN** 优化产物被登记为模型可用产物
- **THEN** 系统 SHALL 按现有导入校验规则校验其输入输出与 labelmap 兼容性
- **AND** 校验不通过的产物 MUST NOT 被加载

#### Scenario: 不替换原始模型

- **WHEN** 系统生成或清理优化产物
- **THEN** 用户导入的原始模型文件 SHALL 保持不变
- **AND** 模型标识与相机分配关系保持不变

### Requirement: 优化产物的删除与引用保护

系统 SHALL 让优化产物继承现有的删除与引用保护：删除模型时 SHALL 一并清理其优化产物；被相机引用的模型 SHALL 先完成重新分配或确认回退。系统 MUST 拒绝删除 Frigate+ 模型、系统自带模型或 `model_cache` 之外的路径，删除后 MUST NOT 留下指向不存在产物的引用。

#### Scenario: 删除模型连带清理产物

- **WHEN** 管理员删除一个未被相机引用的导入模型
- **THEN** 系统 SHALL 同时删除该模型的优化产物与元数据
- **AND** 模型不再出现在目录中

#### Scenario: 删除被引用模型的产物

- **WHEN** 管理员尝试删除仍被某路相机使用的模型
- **THEN** 系统 SHALL 阻止删除或要求先重新分配
- **AND** 不会留下指向不存在模型的 scene

#### Scenario: 拒绝受保护路径

- **WHEN** 删除请求指向 Frigate+ 模型、系统自带模型或 `model_cache` 之外的路径
- **THEN** 系统 SHALL 拒绝该请求
- **AND** 不删除任何文件

### Requirement: 优化产物的权限与许可提示

优化产物的生成、删除和自动优化开关 SHALL 仅允许管理员触发，模型目录中的优化状态信息 SHALL 沿用现有目录的可见性规则。系统 SHALL 在优化产物相关界面继续显示现有许可提示，并沿用现有 URL 导入限制，继续拒绝 loopback、私网、链路本地地址以及跳转到这些地址的重定向。

#### Scenario: 非管理员触发产物变更

- **WHEN** 非管理员用户请求生成优化产物、删除优化产物或修改自动优化开关
- **THEN** API 返回 403
- **AND** 不创建、修改或删除任何产物文件

#### Scenario: 目录可见性不变

- **WHEN** 已认证用户查看模型目录
- **THEN** 优化状态信息随目录条目一起显示
- **AND** 现有目录的可见性规则保持不变

#### Scenario: 许可提示保持可见

- **WHEN** 管理员在模型管理页查看带许可约束的模型及其优化产物
- **THEN** 页面 SHALL 显示现有许可提示
- **AND** 优化产物 MUST NOT 隐藏或替换该提示

#### Scenario: URL 导入限制不变

- **WHEN** 管理员提交指向 localhost、私网或链路本地地址的产物 URL
- **THEN** 系统 SHALL 拒绝下载
- **AND** 返回 URL 不允许的错误

### Requirement: 停止模型不触发优化

已停止的模型 SHALL NOT 启动新的优化导出，也 MUST NOT 收到推理请求。优化产物的生成、失效或清理 SHALL NOT 改变管理员持久化的停止状态，也 MUST NOT 使已持久化的停止条目失效。

#### Scenario: 停止期间不导出

- **WHEN** 模型处于 stopped 或 stopping
- **THEN** 系统 MUST NOT 为该模型启动新的优化导出
- **AND** MUST NOT 向该模型的检测队列提交推理请求

#### Scenario: 优化不解除停止状态

- **WHEN** 管理员停止模型后系统生成了优化产物或已有产物失效
- **THEN** 该模型 SHALL 保持停止状态
- **AND** 重启后不会自动启动

#### Scenario: 启动时复用已有产物

- **WHEN** 管理员对 stopped 模型点击 Start 且存在有效优化产物
- **THEN** 系统 SHALL 在启动过程中加载或生成优化产物
- **AND** 全部 detector 就绪后状态变为 running
