# Proposal

## Why

本项目已内置 go2rtc 并支持手机摄像头、本机摄像头与小米摄像头，但缺少面向品牌云账号的适配（发现、登录、事件片段拉取）。DeepCamera 用 Reolink、Tapo、Eufy 三个 provider 技能把发现摄像头、取实时流与取事件片段标准化。

## What Changes

- 新增品牌摄像头 provider 抽象：统一的能力集合（发现摄像头、实时流、事件片段），首批实现若干常见品牌适配。
- provider MUST 复用现有 go2rtc 与摄像头配置流程，账号凭据 MUST 走现有脱敏与配置写校验路径。
- 事件片段拉取 MUST 明确存储位置、保留与清理策略，MUST NOT 绕过现有媒体管理。
- 发现与登录失败 MUST 给出可读原因，MUST NOT 在日志或 API 响应中泄露凭据。
- 连接信息界面需要能展示并编辑品牌来源的地址与凭据掩码。

## Capabilities

### New Capabilities
- `brand-camera-provider`: 定义品牌云账号摄像头的发现、认证、实时流与事件片段能力及其失败语义。

### Modified Capabilities
- `camera-connection-info`: 连接信息与编辑流程需要覆盖品牌来源类型，展示来源、实际输入地址、凭据掩码与显式显示及关闭重置语义。

## Impact

- 受影响代码：摄像头接入与 go2rtc 配置生成、连接信息 API 与界面、新增 provider 模块。
- 受影响配置：新增品牌账号配置段。
- 依赖：各品牌 SDK 或私有接口可能不稳定，需要版本约束与降级路径。
- 风险：私有云接口存在合规与稳定性风险，MUST 明确仅使用本地或官方开放接口，不做逆向破解。
