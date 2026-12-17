# Tasks

## 1. 规格同步与归档

- [x] 1.1 复核 `chat-agent-media-attachments` 的验证记录与主规格同步影响。
- [x] 1.2 在获得明确确认后归档该 change 并验证主 specs 新增 capability。
- [x] 1.3 为近期已实现的检测帧率默认 5、实时音频/字幕、Token Plan ASR、配置本地化、TrackingDetails 无录像等行为补充或关联规格记录。

## 2. 流程与检查

- [x] 2.1 定义并文档化已完成 change 归档条件与紧急修复追溯规则。
- [x] 2.2 增加可重复的 OpenSpec 状态/strict 校验命令或脚本。
- [x] 2.3 在贡献文档中说明 active change 与主规格不一致时的处理流程。

## 3. 验证

- [x] 3.1 运行所有相关 change 与主 specs 的 strict 校验。
- [x] 3.2 检查归档后 `openspec list --json` 与 `openspec list --specs --json` 状态。
- [x] 3.3 确认工作区未提交改动未被归档流程破坏。
