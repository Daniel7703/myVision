# Proposal

## Why

配对地址解析、`phone_camera.public_url` 配置以及前端的地址选择已经实现、测试并写入配置文档，但主规格 `openspec/specs/phone-camera/spec.md` 没有任何对应要求。代码行为与规格契约发生漂移，后续评审和回归缺少权威依据。

## What Changes

- 在 `phone-camera` 能力下新增 `pairing_address` 相关规格要求，描述已实现的 `phone_camera.public_url` 配置校验、地址候选顺序、回环地址排除、HTTPS 可用性、状态枚举和响应字段。
- 补充配对地址候选来源的去重、路径前缀与代理请求头处理，以及界面在非安全地址下的复制/打开限制。
- 不修改现有实现、测试或文档；本变更只补齐规格契约。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `phone-camera`: 新增配对地址解析与 `phone_camera.public_url` 配置要求，使规格与已实现行为一致。

## Impact

仅修改 `openspec/specs/phone-camera/spec.md` 对应的 delta 规格；不改变运行时行为、API 响应结构或前端实现。
