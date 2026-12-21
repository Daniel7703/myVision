# Spec Delta

## ADDED Requirements

### Requirement: 品牌来源连接信息展示

编辑弹窗 SHALL 把品牌摄像头显示为品牌来源，并展示 provider 身份、账号标识、绑定的设备标识和 Frigate 实际消费的输入地址。系统 MUST NOT 把品牌来源显示为自定义来源或网络摄像头。

#### Scenario: 查看品牌来源与 provider 身份

- **WHEN** 管理员打开一个品牌摄像头的编辑弹窗
- **THEN** 弹窗 MUST 显示来源类型为品牌云账号摄像头
- **AND** MUST 显示 provider 身份和账号标识
- **AND** MUST NOT 把该来源显示为自定义来源或网络摄像头

#### Scenario: 展示实际消费的输入地址

- **WHEN** 管理员查看品牌摄像头的连接信息
- **THEN** 弹窗 MUST 显示 Frigate 实际消费的输入地址
- **AND** MUST 显示对应的 go2rtc 流名和每个 ffmpeg 输入的角色
- **AND** 上游 MUST 展示为账号与设备绑定，MUST NOT 展示为可编辑的网络地址

### Requirement: 品牌来源上游绑定可编辑

品牌摄像头的上游绑定（账号与设备）SHALL 可在编辑弹窗内修改。修改 MUST 复用现有连接信息保存流程，MUST 保留原有输入角色，MUST NOT 允许直接编辑由 provider 解析出的上游地址。

#### Scenario: 更换绑定设备

- **WHEN** 管理员把品牌摄像头改为同一账号下的另一个设备
- **THEN** 系统 MUST 更新该摄像头的上游绑定
- **AND** MUST 保留摄像头对本地 restream 的引用
- **AND** 该输入原有的 detect、record 或其他角色 MUST 保持不变

#### Scenario: 账号或设备无效

- **WHEN** 管理员选择的账号不存在、凭据失效或设备不在该账号下
- **THEN** 系统 MUST 拒绝保存
- **AND** MUST 保留原连接配置
- **AND** MUST 显示可读原因

#### Scenario: 不提供任意上游地址输入

- **WHEN** 管理员打开品牌摄像头的编辑弹窗
- **THEN** 弹窗 MUST NOT 提供自由输入的上游地址字段
- **AND** MUST 只允许在已发现或已配置的账号与设备中选择

### Requirement: 品牌账号凭据打码与显式显示

品牌账号凭据 MUST 默认打码，管理员 MUST 能通过显式操作临时显示，显示状态 MUST 在弹窗关闭后重置。页面初始渲染、日志、错误消息和非管理员响应 MUST NOT 包含原始凭据。

#### Scenario: 默认打码显示

- **WHEN** 管理员打开包含品牌账号凭据的连接信息
- **THEN** 凭据字段 MUST 以打码形式显示
- **AND** 页面源代码和初始网络响应 MUST NOT 包含原始凭据

#### Scenario: 显式显示后关闭重置

- **WHEN** 管理员点击显示凭据并提供有效管理员会话
- **THEN** 弹窗 MUST 临时显示原始凭据
- **AND** 关闭弹窗或再次点击隐藏后 MUST 恢复打码
- **AND** 显示操作 MUST NOT 写入日志或持久化到本地存储

#### Scenario: 非管理员读取品牌连接信息

- **WHEN** 非管理员用户请求品牌摄像头的配置或连接详情
- **THEN** 系统 MUST 返回打码后的信息或 403
- **AND** MUST NOT 返回原始凭据或可逆的凭据编码

### Requirement: 品牌来源共享 go2rtc 流编辑保护

品牌摄像头使用的 go2rtc 流被其他摄像头引用时，弹窗 MUST 把该流标记为共享并列出引用摄像头，MUST 拒绝从单摄像头弹窗修改上游绑定。只有该摄像头独占的 go2rtc 流才允许修改上游绑定。

#### Scenario: 共享流拒绝修改

- **WHEN** 管理员打开一个使用共享 go2rtc 流的品牌摄像头编辑弹窗
- **THEN** 弹窗 MUST 把该流标记为共享
- **AND** MUST 列出引用该流的其他摄像头
- **AND** MUST 拒绝修改上游绑定
- **AND** 其他摄像头的连接信息 MUST 保持不变

#### Scenario: 独占流允许修改

- **WHEN** 管理员打开一个使用独占 go2rtc 流的品牌摄像头编辑弹窗
- **THEN** 弹窗 MUST 允许修改上游绑定
- **AND** 保存后只有该摄像头的上游绑定改变

## MODIFIED Requirements

### Requirement: 编辑弹窗展示关键连接信息

编辑摄像头弹窗 SHALL 展示该摄像头的来源类型、源地址、Frigate 实际消费的输入地址、ffmpeg 输入角色、go2rtc 流名、WebUI 地址和适用的 ONVIF 主机。来源类型 MUST 区分网络摄像头、本地视频文件、本地视频目录、服务器设备、手机摄像头、浏览器摄像头、品牌云账号摄像头和无法识别的自定义来源。对于通过 go2rtc restream 接入的摄像头，弹窗 MUST 同时展示上游源地址和本地 restream 地址，避免管理员把两者混淆。

来源类型和源地址 SHALL 优先来自持久化的来源元数据；旧配置没有元数据时，系统 MUST 根据 ffmpeg 输入路径、本地视频清单、go2rtc 流和手机摄像头状态推断。无法可靠推断时 MUST 显示“自定义来源”，MUST NOT 猜测并写入错误类型。弹窗中的凭据 MUST 默认打码，主机、端口、路径和角色保持可读。

#### Scenario: 查看网络摄像头连接信息

- **WHEN** 管理员打开一个网络摄像头的编辑弹窗
- **THEN** 弹窗 MUST 显示来源类型为网络摄像头
- **AND** MUST 显示上游源地址和 Frigate 实际消费的输入地址
- **AND** MUST 显示每个 ffmpeg 输入的角色
- **AND** 存在 go2rtc restream 时 MUST 显示流名

#### Scenario: 查看本地视频摄像头连接信息

- **WHEN** 管理员打开一个本地视频摄像头的编辑弹窗
- **THEN** 弹窗 MUST 显示来源类型是文件还是目录
- **AND** MUST 显示管理员选择的源文件或源目录
- **AND** MUST 显示 Frigate 实际消费的播放清单路径
- **AND** MUST 说明目录来源会按自然顺序循环播放

#### Scenario: 查看本机摄像头连接信息

- **WHEN** 管理员打开服务器设备或浏览器摄像头的编辑弹窗
- **THEN** 服务器设备摄像头 MUST 显示设备路径和 restream 地址
- **AND** 浏览器摄像头 MUST 显示 restream 地址、在线状态和最后发布时间
- **AND** 手机摄像头 MUST 显示配对状态、在线状态和最后推流时间

#### Scenario: 查看品牌摄像头连接信息

- **WHEN** 管理员打开一个品牌云账号摄像头的编辑弹窗
- **THEN** 弹窗 MUST 显示来源类型为品牌云账号摄像头
- **AND** MUST 显示 Frigate 实际消费的输入地址和 go2rtc 流名
- **AND** MUST NOT 因来源元数据缺失而把品牌摄像头显示为自定义来源

#### Scenario: 旧配置来源类型推断

- **WHEN** 摄像头配置没有持久化来源元数据
- **THEN** 系统 MUST 根据输入路径、本地视频清单或 go2rtc 流推断来源类型
- **AND** 无法可靠推断时 MUST 显示自定义来源
- **AND** MUST NOT 因推断失败而拒绝打开编辑弹窗
