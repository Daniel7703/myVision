# phone-camera Specification

## Purpose

定义手机摄像头通过 C+ 架构接入 Frigate 的完整行为，包括配对、受限发布、浏览器前台采集约束、go2rtc restream、状态管理和撤销。

## Requirements

### Requirement: 手机摄像头配对

系统 SHALL 允许管理员在 Frigate Web UI 创建手机摄像头，生成对应的 go2rtc stream、restream 输入和受限发布凭据，并向用户展示配对二维码或链接。配对页面 SHALL 允许未登录的手机浏览器使用一次性配对码换取发布凭据，但 MUST 限流，并拒绝无效、过期或重复使用的配对码。

#### Scenario: 创建配对

- **WHEN** 管理员选择 Phone Camera，输入唯一的摄像头名称并确认
- **THEN** 系统创建 camera 配置、空 go2rtc stream 和 scoped 发布凭据
- **AND** 页面展示可用的配对二维码或链接

#### Scenario: 名称冲突

- **WHEN** 管理员输入已存在的摄像头名称
- **THEN** 系统拒绝创建并显示明确的名称冲突错误
- **AND** 不留下部分写入的 camera 或 go2rtc 配置

#### Scenario: 非管理员创建

- **WHEN** 非管理员用户尝试创建手机摄像头
- **THEN** 系统返回 403，且不签发任何发布凭据

#### Scenario: 未登录配对

- **WHEN** 手机浏览器使用有效的一次性配对码调用配对接口
- **THEN** 系统返回该手机摄像头的发布凭据
- **AND** 配对码立即失效
- **AND** 手机不需要登录 Frigate UI

#### Scenario: 配对码滥用

- **WHEN** 请求使用无效、过期或已使用的配对码，或超过配对限流
- **THEN** 系统拒绝请求并返回明确错误
- **AND** 不签发发布凭据

### Requirement: 受限发布凭据

系统 SHALL 签发只能向指定手机摄像头 stream 发布媒体的短期凭据，凭据 MUST 支持过期和撤销，且 MUST NOT 授予管理权限。凭据 SHALL 通过 `X-Phone-Camera-Token` 请求头传递。

#### Scenario: 向指定 stream 发布

- **WHEN** 手机使用配对凭据向绑定的 stream 发起 WHIP 发布
- **THEN** 系统接受发布并建立媒体会话

#### Scenario: 向其他 stream 发布

- **WHEN** 手机使用某个摄像头的凭据向另一个 stream 发起发布
- **THEN** 系统拒绝请求，且不建立媒体会话

#### Scenario: 凭据过期或撤销

- **WHEN** 手机使用已过期或已撤销的凭据发起发布
- **THEN** 系统返回未授权错误
- **AND** 不向 go2rtc 写入任何媒体

#### Scenario: 凭据访问管理接口

- **WHEN** 手机使用配对凭据访问管理员 API
- **THEN** 系统拒绝请求，凭据不能提升为管理员权限

### Requirement: 前台采集与屏幕常亮

浏览器发布页 SHALL 仅在页面处于前台且用户可见时采集并发布摄像头画面，并 SHALL 在配对和推流界面明确提示不得锁屏或切后台。发布页 SHALL 在支持时请求屏幕 Wake Lock；不支持或请求失败时 SHALL 显示明确提示。

#### Scenario: 前台推流

- **WHEN** 浏览器发布页处于前台，用户确认开始推流
- **THEN** 页面采集摄像头并通过已配对通道发布
- **AND** 界面持续显示正在推流的可见状态

#### Scenario: 切后台或锁屏

- **WHEN** 页面进入后台、失去焦点、页面隐藏或屏幕被锁定
- **THEN** 页面停止采集和发布，并释放摄像头
- **AND** 不在用户不可见时继续采集

#### Scenario: 保持屏幕常亮

- **WHEN** 推流正在进行
- **THEN** 页面请求屏幕 Wake Lock，并允许用户随时停止推流
- **AND** 浏览器不支持或请求失败时，页面提示用户手动保持屏幕常亮

#### Scenario: 回到前台

- **WHEN** 页面从后台回到前台
- **THEN** 页面显示连接已中断，并要求用户确认后重新开始推流
- **AND** 不复用已被系统回收的采集会话

### Requirement: WHIP 发布与 go2rtc 接入

浏览器发布页 SHALL 通过 WHIP 将媒体发布到已配对的 go2rtc stream，go2rtc SHALL 将该 stream 以 RTSP 提供给 Frigate，供 detect 和 record 角色使用。

#### Scenario: 成功发布

- **WHEN** 发布页向 `/api/go2rtc/webrtc?dst=<stream>` 提交 SDP offer
- **THEN** go2rtc 返回 SDP answer 并建立发布会话
- **AND** Frigate 可以通过对应的 RTSP restream 进行检测和录像

#### Scenario: 目标 stream 不存在

- **WHEN** 发布页向未配置的 stream 发布
- **THEN** 系统拒绝发布并返回明确错误
- **AND** 不创建临时 stream

#### Scenario: 不支持的编码

- **WHEN** 发布页提供的媒体编码无法被 go2rtc 或 Frigate 消费
- **THEN** 系统拒绝会话并返回编码不支持错误
- **AND** 不留下半建立的流

#### Scenario: 网络中断后重连

- **WHEN** 推流期间网络中断后恢复
- **THEN** 页面显示连接状态并重新建立发布会话
- **AND** 旧会话被清理，不产生重复的媒体源

### Requirement: 手机摄像头状态与生命周期

系统 SHALL 展示每个手机摄像头的在线或离线状态和最后推流时间，并 SHALL 在删除或撤销时停止接收该 stream 并清理相关配置。

#### Scenario: 在线状态

- **WHEN** go2rtc 正在接收该手机摄像头的媒体
- **THEN** 管理界面显示在线状态
- **AND** 推流停止后状态变为离线

#### Scenario: 最后推流时间

- **WHEN** 管理员查看手机摄像头详情
- **THEN** 系统显示最后推流时间或从未推流的明确状态

#### Scenario: 删除手机摄像头

- **WHEN** 管理员删除手机摄像头
- **THEN** 系统撤销发布凭据、停止接收该 stream，并移除 camera 与 go2rtc 配置
- **AND** 不留下孤立的 stream 或 token

#### Scenario: 重新配对

- **WHEN** 管理员为已有手机摄像头生成新的配对凭据
- **THEN** 旧凭据立即失效，并展示新的二维码或链接

### Requirement: 多手机摄像头隔离

系统 SHALL 支持多个手机摄像头，并 MUST 保证每个摄像头的 stream、凭据和状态相互隔离。

#### Scenario: 两个手机同时推流

- **WHEN** 两个已配对的手机同时发布
- **THEN** 每个手机只向自己的 stream 发布
- **AND** Frigate 可以看到两路独立的摄像头

#### Scenario: 一个手机离线

- **WHEN** 其中一个手机停止推流
- **THEN** 另一个手机的推流、检测和录像不受影响

### Requirement: 编码与音频

系统 SHALL 以 H.264 视频作为手机发布的最低兼容编码，音频为可选；未启用音频时，检测和录像仍 SHALL 正常工作。浏览器发布页 MUST 优先协商 H.264，且 MUST NOT 在只能协商 VP8/VP9 时建立发布会话。

#### Scenario: 仅视频推流

- **WHEN** 发布页只发布 H.264 视频而不发布音频
- **THEN** Frigate 的检测和录像正常工作

#### Scenario: 音频不受支持

- **WHEN** 发布页提供当前链路不支持的音频编码
- **THEN** 视频继续推流，音频被省略，并向用户显示警告

#### Scenario: 分辨率与帧率

- **WHEN** 用户在发布页选择 720p 和 10 fps
- **THEN** 发布流的分辨率和帧率与选择一致，或在无法满足时给出明确提示

#### Scenario: 浏览器不支持 H.264

- **WHEN** 浏览器只能协商 VP8 或 VP9
- **THEN** 页面拒绝开始发布，并提示使用支持 H.264 的浏览器或改用手机 RTSP 方案
- **AND** 不建立发布会话

### Requirement: 配对界面与限制提示

Frigate Web UI SHALL 将添加摄像头向导中的 Phone Camera 来源作为创建和管理手机摄像头的唯一入口，MUST NOT 再提供独立的手机摄像头管理按钮或对话框。向导 SHALL 在创建页和配对页展示配对码、配对链接、过期时间、前台亮屏限制、网络要求和安全提示；已有手机摄像头 SHALL 可在同一来源中查看状态、重新配对、撤销凭据和删除。

#### Scenario: 创建入口

- **WHEN** 管理员打开 Add Camera
- **THEN** 可以选择 Phone Camera 来源
- **AND** 可以输入新的手机摄像头名称

#### Scenario: 管理已有手机摄像头

- **WHEN** 管理员选择 Phone Camera 来源
- **THEN** 向导列出已有的手机摄像头
- **AND** 每个条目显示在线或离线状态、配对状态和最后推流时间
- **AND** 管理员可以在向导内重新配对、撤销凭据或删除

#### Scenario: 独立入口移除

- **WHEN** 管理员打开摄像头管理页面
- **THEN** 页面不显示独立的手机摄像头管理按钮
- **AND** 不打开独立的手机摄像头对话框
- **AND** 所有手机摄像头创建、配对、重新配对、撤销和删除操作都在添加摄像头向导内完成

#### Scenario: 配对信息展示

- **WHEN** 手机摄像头创建或重新配对成功
- **THEN** 向导内展示配对码、配对链接和过期时间
- **AND** 提供复制配对码、复制配对链接和打开配对页的操作

#### Scenario: 手机浏览器配对

- **WHEN** 手机扫描或打开配对链接
- **THEN** 浏览器打开 Frigate 托管的发布页，并要求输入或确认一次性配对码
- **AND** 不要求登录 Frigate UI

#### Scenario: 前台限制提示

- **WHEN** 用户进入手机摄像头配对页或发布页
- **THEN** 页面明确提示手机必须保持浏览器页面前台和屏幕常亮
- **AND** 明确说明不支持锁屏、切后台或 7x24 无人值守

#### Scenario: 推流测试

- **WHEN** 用户在发布页开始推流
- **THEN** 页面显示连接状态、编码和可操作的错误原因
- **AND** 管理员详情页显示在线状态和最后推流时间

### Requirement: 手机摄像头创建与配对流程

管理员在添加摄像头向导选择 Phone Camera 来源后，SHALL 在向导内输入唯一的摄像头名称并继续。保存时系统 MUST 调用手机摄像头创建接口；成功后 MUST 在向导内展示配对码、配对链接、过期时间以及复制和打开配对页操作。创建失败时 MUST 留在向导内并显示可操作错误，MUST NOT 关闭向导或丢失已输入的名称。创建成功后 MUST 提供完成操作，关闭向导并刷新摄像头配置。

#### Scenario: 在向导内创建成功

- **WHEN** 管理员在 Phone Camera 来源输入唯一名称并保存
- **THEN** 系统调用手机摄像头创建接口
- **AND** 向导内展示配对码、配对链接和过期时间
- **AND** 关闭向导后摄像头列表包含新摄像头

#### Scenario: 名称冲突

- **WHEN** 管理员输入已存在的摄像头名称
- **THEN** 系统显示明确的名称冲突错误
- **AND** 保持在添加摄像头向导内
- **AND** 不签发配对码或发布凭据

#### Scenario: 创建失败

- **WHEN** 手机摄像头创建接口返回失败
- **THEN** 向导保持在当前步骤并显示失败原因
- **AND** 保留管理员已输入的名称
- **AND** 不显示配对码

#### Scenario: 复制和打开配对信息

- **WHEN** 向导展示配对码和配对链接
- **THEN** 管理员可以复制配对码
- **AND** 可以复制配对链接
- **AND** 可以在新页面打开配对页
- **AND** 页面显示配对码过期时间

#### Scenario: 完成创建

- **WHEN** 管理员在配对信息页选择完成
- **THEN** 向导关闭
- **AND** 摄像头配置和手机摄像头列表刷新
- **AND** 不留下重复的摄像头条目

#### Scenario: 非管理员创建

- **WHEN** 非管理员用户尝试通过接口创建手机摄像头
- **THEN** 系统返回 403
- **AND** 不签发配对码或发布凭据

### Requirement: 手机摄像头向导管理

Phone Camera 来源 SHALL 列出所有已有手机摄像头，并显示在线或离线状态、配对状态和最后推流时间。管理员 MUST 能在向导内重新配对、撤销凭据和删除；操作 MUST 使用现有手机摄像头接口，成功后 MUST 刷新列表和摄像头配置。删除或撤销失败时 MUST 显示错误并保留当前列表。

#### Scenario: 查看已有手机摄像头

- **WHEN** 管理员打开 Phone Camera 来源
- **THEN** 向导显示所有已有手机摄像头
- **AND** 每个条目显示在线或离线状态、是否已配对和最后推流时间
- **AND** 从未推流的摄像头显示明确的“从未推流”状态

#### Scenario: 在向导内重新配对

- **WHEN** 管理员选择已有手机摄像头并请求重新配对
- **THEN** 系统生成新的配对码
- **AND** 旧配对凭据立即失效
- **AND** 向导展示新的配对码、链接和过期时间

#### Scenario: 在向导内撤销凭据

- **WHEN** 管理员撤销已有手机摄像头的发布凭据
- **THEN** 系统撤销该凭据
- **AND** 向导刷新并显示摄像头已取消配对
- **AND** 不删除摄像头配置和源视频或流

#### Scenario: 在向导内删除

- **WHEN** 管理员在向导内删除手机摄像头
- **THEN** 系统删除摄像头配置、go2rtc stream 和相关凭据
- **AND** 向导刷新后不再显示该摄像头
- **AND** 不留下孤立的 stream 或 token

#### Scenario: 管理操作失败

- **WHEN** 重新配对、撤销或删除接口返回失败
- **THEN** 向导显示可操作的错误
- **AND** 保留当前摄像头列表
- **AND** 不把操作报告为成功

#### Scenario: 多个手机摄像头

- **WHEN** 部署中存在多个手机摄像头
- **THEN** 向导分别显示每个摄像头的状态和操作
- **AND** 对一个摄像头的操作不影响其他摄像头的配对、状态或配置

### Requirement: TLS 与网络可达性

系统 SHALL 要求手机通过 HTTPS 访问配对和发布接口，并 SHALL 在 WebRTC 媒体端口不可达时向用户显示明确的网络错误。生产部署 SHOULD 使用受信任证书；自签名证书仅用于测试，且 MUST NOT 静默降级为 HTTP。

#### Scenario: 非 HTTPS 访问

- **WHEN** 手机使用 HTTP 访问配对或发布接口
- **THEN** 系统拒绝或重定向到 HTTPS
- **AND** 不建立发布会话

#### Scenario: 媒体端口不可达

- **WHEN** WebRTC 的 8555 TCP/UDP 端口不可达
- **THEN** 页面显示连接失败，并提示检查端口、防火墙或 NAT 配置

#### Scenario: 自签名证书

- **WHEN** 手机不信任 Frigate 的 TLS 证书
- **THEN** 界面提示证书信任要求，且不静默降级为不安全的连接

### Requirement: 手机摄像头配置漂移恢复

当状态文件、`cameras` 配置和 `go2rtc.streams` 不一致时，系统 SHALL 在管理员重新配对时安全恢复缺失的手机摄像头配置。只有在名称已被非手机摄像头或非空 stream 占用时系统才 MUST 拒绝，并返回稳定错误码与可操作原因。

#### Scenario: 状态存在但 camera 配置缺失

- **WHEN** 状态文件存在该手机摄像头，`go2rtc.streams.<name>` 为空，但 `cameras.<name>` 缺失
- **THEN** 管理员重新配对时系统补齐手机摄像头配置
- **AND** 保留原有版本号和最后推流时间
- **AND** 返回新的配对码，并将该摄像头标记为已配置

#### Scenario: 状态存在但 camera 与 stream 都缺失

- **WHEN** 状态文件存在该手机摄像头，`cameras.<name>` 和 `go2rtc.streams.<name>` 都不存在
- **THEN** 管理员重新配对时系统重建 camera 配置和空的 go2rtc stream
- **AND** 重启 go2rtc 后返回新的配对码
- **AND** 不要求管理员先删除状态文件

#### Scenario: 名称被非手机摄像头占用

- **WHEN** `cameras.<name>` 已存在且来源不是手机摄像头，或 `go2rtc.streams.<name>` 含有非空来源
- **THEN** 系统拒绝修复并返回 409
- **AND** 响应包含 `code` 为 `phone_camera_conflict`
- **AND** 不覆盖已有 camera 或 stream 配置

#### Scenario: 修复失败不破坏现有配置

- **WHEN** 配置写入、配置解析或 go2rtc 重启失败
- **THEN** 系统恢复修改前的配置内容
- **AND** 返回失败状态和 `code` 为 `phone_camera_repair_failed`
- **AND** 其他摄像头和 stream 保持可用

#### Scenario: 列表标记配置缺失

- **WHEN** 管理接口返回状态文件中的手机摄像头
- **THEN** 缺少 camera 配置或 stream 的条目标记为未配置
- **AND** 界面不得把该条目显示为可正常配对

### Requirement: 孤儿 go2rtc stream 的创建恢复

当创建的手机摄像头名称只对应一个空的孤儿 go2rtc stream，且没有 camera 配置和状态时，系统 SHALL 复用或清理该 stream 并完成创建，而不是报告名称冲突。真实摄像头或非空 stream 仍 MUST 被视为冲突。

#### Scenario: 空孤儿 stream 上创建

- **WHEN** `go2rtc.streams.<name>` 存在但值为空，且 `cameras.<name>` 和状态都不存在
- **THEN** 创建接口复用该 stream 并写入手机摄像头配置和状态
- **AND** 返回配对码
- **AND** 不留下重复的 stream

#### Scenario: 创建失败后重试

- **WHEN** 上一次创建在写入 stream 后失败，未留下 camera 配置和状态
- **THEN** 使用相同名称重试可以成功
- **AND** 重试不会报告名称冲突

#### Scenario: 真实同名摄像头

- **WHEN** `cameras.<name>` 已存在，或 `go2rtc.streams.<name>` 含有非空来源
- **THEN** 创建接口返回 409 名称冲突
- **AND** 不覆盖已有配置

#### Scenario: 恢复不影响其他配置

- **WHEN** 系统复用孤儿 stream 或重建缺失配置
- **THEN** 其他摄像头、stream、检测和录像配置保持不变

### Requirement: 配置漂移的界面提示与操作

手机摄像头管理界面 SHALL 区分已配置和配置缺失的条目，并 MUST 为配置缺失条目提供“修复并重新配对”或删除操作。修复失败时 MUST 显示具体原因，不得只显示统一的“无法生成配对码”。

#### Scenario: 列表显示配置缺失

- **WHEN** 管理接口返回 `configured` 为 false 的手机摄像头
- **THEN** 列表和详情显示“配置缺失”状态
- **AND** 主操作显示为“修复并重新配对”
- **AND** 仍提供删除操作

#### Scenario: 修复并重新配对成功

- **WHEN** 管理员对配置缺失的条目选择“修复并重新配对”
- **THEN** 界面调用重新配对接口
- **AND** 成功后展示新的配对码、配对链接和过期时间
- **AND** 列表刷新后该条目显示为已配置

#### Scenario: 修复失败

- **WHEN** 修复接口返回冲突或服务错误
- **THEN** 界面显示“无法修复手机摄像头配置”及服务器返回的具体原因
- **AND** 保留当前列表和详情，不关闭向导
- **AND** 不把失败报告为配对成功

#### Scenario: 已配置摄像头保持原流程

- **WHEN** 摄像头已正常配置
- **THEN** 重新配对继续使用现有标签和流程
- **AND** 不显示配置缺失提示

### Requirement: 配对公网地址配置

系统 SHALL 支持通过 `phone_camera.public_url` 配置手机访问 myVision 使用的绝对地址。该值 MUST 是包含主机名的 `http` 或 `https` URL，MAY 包含路径前缀，MUST NOT 包含查询参数或片段；未配置、空字符串或纯空白 MUST 视为未配置；非法值 MUST 被配置校验拒绝并返回可读错误。

#### Scenario: 配置带路径前缀的 HTTPS 地址

- **WHEN** 用户将 `phone_camera.public_url` 配置为 `https://nvr.example.com:8971/vision/`
- **THEN** 配置校验 MUST 通过
- **AND** 生成的候选地址 MUST 保留 `/vision` 路径前缀

#### Scenario: 空白值视为未配置

- **WHEN** `phone_camera.public_url` 为空字符串或仅包含空白
- **THEN** 配置 MUST 将该值视为未配置
- **AND** MUST NOT 将该值加入配对地址候选

#### Scenario: 拒绝非法协议或缺少主机名

- **WHEN** `phone_camera.public_url` 不是绝对的 `http` 或 `https` URL，或缺少主机名
- **THEN** 配置校验 MUST 失败
- **AND** 错误信息 MUST 说明该字段必须是绝对的 `http` 或 `https` URL

#### Scenario: 拒绝查询参数或片段

- **WHEN** `phone_camera.public_url` 包含查询字符串或片段
- **THEN** 配置校验 MUST 失败
- **AND** 错误信息 MUST 说明该字段不得包含查询字符串或片段

### Requirement: 配对地址候选顺序

系统 SHALL 按固定顺序生成配对地址候选：先使用已配置的 `phone_camera.public_url`；再使用当前请求的非回环主机地址，并读取 `X-Forwarded-Proto`、`X-Forwarded-Host`、`Host`、`X-Ingress-Path` 和 `X-Forwarded-Prefix` 代理头；最后回退到服务器的非回环网络接口地址。每个候选 MUST 指向带 `camera` 和 `code` 查询参数的 `/phone-camera.html`，保留路径前缀，并按完整 URL 去重且保留首次出现的候选。

#### Scenario: 优先使用已配置公网地址

- **WHEN** 配置了 `phone_camera.public_url` 且请求同时包含其他可用主机地址
- **THEN** 首个候选 MUST 来自 `public_url`
- **AND** 其 `source` MUST 为 `public_url`

#### Scenario: 使用代理转发地址和入口路径

- **WHEN** 请求通过反向代理到达，且代理头提供 `https`、外部主机名和入口路径
- **THEN** 请求主机候选 MUST 使用代理协议、主机名和入口路径
- **AND** 生成的链接 MUST 指向 `/phone-camera.html` 并包含当前 `camera` 和 `code`

#### Scenario: 请求为回环地址时回退到局域网接口

- **WHEN** 请求的主机是回环地址且服务器存在可用的非回环网络接口地址
- **THEN** 系统 MUST 生成服务器接口候选
- **AND** MUST NOT 把回环请求主机作为候选

#### Scenario: 重复 URL 去重

- **WHEN** 不同来源生成完全相同的配对 URL
- **THEN** 结果 MUST 只保留首次出现的候选
- **AND** MUST NOT 打乱其余候选的顺序

### Requirement: 回环地址排除与 HTTPS 可用性

系统 SHALL 从请求和服务器接口候选中排除回环主机名、回环 IP、链路本地地址、组播地址、未指定地址、已关闭的接口以及虚拟网络接口。配置的 `public_url` 为回环地址时 MAY 保留在候选列表中，但 MUST 标记为不可用且 MUST NOT 被选为 `pairing_url`。只有非回环的 `https` 地址 MUST 标记为可用；非回环的 `http` 地址 MUST 同时标记 `secure=false` 和 `usable=false`。

#### Scenario: 回环 public_url 不可用

- **WHEN** `phone_camera.public_url` 指向回环主机名或回环 IP 地址
- **THEN** 该候选的 `usable` MUST 为 `false`
- **AND** `pairing_url` MUST NOT 选择该地址

#### Scenario: HTTP 候选标记为不安全

- **WHEN** 候选地址使用 `http` 协议且主机名非回环
- **THEN** 该候选的 `secure` 和 `usable` MUST 都为 `false`
- **AND** 系统 MUST NOT 把该地址作为可用的 `pairing_url`

#### Scenario: 过滤虚拟和不可用接口

- **WHEN** 服务器存在 Docker、veth、virbr、vmnet 或 cni 等虚拟接口，或接口处于关闭状态
- **THEN** 系统 MUST NOT 为这些接口生成配对地址候选
- **AND** 系统 MUST 排除链路本地、组播和未指定地址

### Requirement: 配对地址状态与响应字段

配对创建和重新配对响应 SHALL 包含 `pairing_url`、`pairing_url_status` 和 `pairing_url_options`。每个候选 MUST 包含 `url`、`source`、`interface`、`secure` 和 `usable`；`pairing_url` MUST 为首个 `usable=true` 的 URL，否则为 `null`；状态 MUST 为 `ready`（存在可用候选）、`insecure`（存在候选但无可用候选）或 `unavailable`（没有任何候选）。接口候选端口 MUST 优先使用浏览器实际端口，仅当该端口等于 API 监听端口或内部端口时 MUST 使用配置的外部端口。

#### Scenario: 存在可用候选时状态为 ready

- **WHEN** 候选列表中至少有一个 `usable=true` 的地址
- **THEN** `pairing_url_status` MUST 为 `ready`
- **AND** `pairing_url` MUST 为第一个 `usable=true` 的候选 URL

#### Scenario: 仅存在非安全候选时状态为 insecure

- **WHEN** 候选列表非空且所有候选的 `usable` 均为 `false`
- **THEN** `pairing_url_status` MUST 为 `insecure`
- **AND** `pairing_url` MUST 为 `null`

#### Scenario: 无候选地址时状态为 unavailable

- **WHEN** 没有任何可生成的配对地址候选
- **THEN** `pairing_url_status` MUST 为 `unavailable`
- **AND** `pairing_url_options` MUST 为空列表

#### Scenario: 接口候选端口选择

- **WHEN** 请求头中的端口等于 API 监听端口或内部监听端口
- **THEN** 服务器接口候选 MUST 使用 `networking.listen.external_port`
- **AND** 其他情况下 MUST 使用浏览器请求暴露的端口

### Requirement: 配对地址选择与手动输入

配对界面 SHALL 展示服务端返回的地址选择器（仅当存在多个候选时）、当前配对链接以及对应 `ready`、`insecure` 或 `unavailable` 状态的提示。只有 `https` 且主机名非回环的链接 MUST 允许复制和打开配对页面；不安全的 HTTP 地址 MAY 展示在候选中并预填到手动基础地址输入框，但复制和打开按钮 MUST 禁用。用户 MAY 手动输入非回环的 `https` 基础地址生成配对链接，非法地址 MUST 显示错误且 MUST NOT 启用复制或打开。

#### Scenario: 多候选时显示并切换地址

- **WHEN** `pairing_url_options` 包含多个候选地址
- **THEN** 界面 MUST 显示地址选择器并展示每个候选的来源和 URL
- **AND** 用户切换候选后 MUST 使用所选 URL 生成当前配对链接

#### Scenario: 非安全地址禁用复制和打开

- **WHEN** 当前配对链接为 `http` 地址或回环地址
- **THEN** 复制链接和打开配对页面按钮 MUST 处于禁用状态
- **AND** 界面 MUST 显示需要安全地址或不安全地址的提示

#### Scenario: 手动输入 HTTPS 基础地址

- **WHEN** 用户在手动基础地址输入框输入非回环的 `https` 地址并应用
- **THEN** 界面 MUST 使用该基础地址生成带当前相机和配对码的配对链接
- **AND** 复制链接和打开配对页面按钮 MUST 变为可用

#### Scenario: 拒绝手动输入非法地址

- **WHEN** 用户输入 `http` 地址或回环地址并应用
- **THEN** 界面 MUST 显示手动地址无效错误
- **AND** MUST NOT 使用该地址生成配对链接

### Requirement: 手机摄像头修复失败的回滚与并发保护

配对流程修复配置并重启 go2rtc 失败时，系统 SHALL 在配置 `FileLock` 内执行回滚。回滚前 MUST 检查当前配置是否仍等于本次修复结果，发现并发修改时 MUST NOT 覆盖并发写入。回滚写入失败或跳过时 MUST 向调用方显式返回错误，不得只记录日志或声称已恢复。成功回滚 MUST 还原原始配置快照且不得签发配对码。

#### Scenario: 重启失败后在锁内正常回滚

- **WHEN** 修复新增 stream 后 go2rtc 重启失败，且期间配置未被修改
- **THEN** 系统 MUST 在配置锁内恢复原始配置快照
- **AND** 响应 MUST 返回 503 且错误码为 `phone_camera_repair_failed`，不得签发配对码
- **AND** 本次修复新增的摄像头和 stream 修改 MUST 被撤销

#### Scenario: 并发修改阻止覆盖

- **WHEN** 修复完成到回滚之间，配置文件被其他流程修改
- **THEN** 回滚 MUST NOT 覆盖该并发修改
- **AND** 响应 MUST 明确说明回滚未执行或发生冲突，提示用户检查配置
- **AND** 不得签发配对码

#### Scenario: 回滚写入失败显式上报

- **WHEN** 在锁内写入原始配置快照失败
- **THEN** 响应 MUST 返回明确包含回滚失败含义的错误
- **AND** 不得仅记录日志后返回普通重启失败信息
- **AND** 不得签发配对码

#### Scenario: 未修改 stream 时不触发回滚

- **WHEN** 配置修复不需要新增 go2rtc stream
- **THEN** 系统 MUST NOT 调用 go2rtc 重启或配置回滚
- **AND** 配对流程保持现有成功与失败语义
