# Spec Delta

## ADDED Requirements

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
