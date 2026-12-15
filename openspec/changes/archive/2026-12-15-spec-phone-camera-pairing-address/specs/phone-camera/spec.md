# Spec Delta

## ADDED Requirements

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
