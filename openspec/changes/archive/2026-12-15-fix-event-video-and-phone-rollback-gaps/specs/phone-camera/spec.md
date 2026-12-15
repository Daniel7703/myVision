# Spec Delta

## ADDED Requirements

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
