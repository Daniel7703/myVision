# Spec Delta

## Purpose

补充 E2E 基线与配置夹具的确定性要求，避免宿主机环境、过期测试预期和已迁移的会话状态语义导致全量 Playwright 基线长期失败。

## ADDED Requirements

### Requirement: 确定性 E2E 配置夹具

Playwright E2E 使用的配置快照 SHALL 由仓库内生成脚本产生，生成结果 MUST NOT 随宿主机的 GPU 或硬件加速自动探测结果变化。生成脚本 MUST 固定影响配置快照的硬件相关值，重新生成后的配置快照 MUST 与当前配置 schema 和默认值约定一致，且 MUST 能直接供 E2E 路由 mock 使用。

#### Scenario: 配置快照不依赖 GPU 自动探测

- **GIVEN** 一台没有 VAAPI 或其他可用硬件加速设备的生成主机
- **WHEN** 开发者按文档重新运行 E2E mock 数据生成脚本
- **THEN** 生成的 `config-snapshot.json` 中全局与摄像头的 `ffmpeg.hwaccel_args` MUST 保持固定的预设值
- **AND** 该值 MUST NOT 变成空字符串或随宿主机的探测结果变化

#### Scenario: 重新生成与 schema 保持一致

- **WHEN** 开发者重新生成 E2E mock 数据并运行配置 schema 校验或构建
- **THEN** 生成后的配置快照 MUST 保留当前配置字段结构
- **AND** 既有 E2E 用例 MUST 能继续加载该快照

### Requirement: E2E 基线与当前产品契约同步

E2E 用例 SHALL 断言当前产品契约，包括本地化界面文案、当前配置写入负载与当前 Review 会话状态机制。目标选择 MUST 通过应用的初始 Review 会话状态进入选择模式，MUST NOT 依赖已移除的浏览器历史状态字段；快速研判标题用例 MUST 针对显式选中的 Review 验证当前选中项优先行为；全量 Playwright E2E MUST 在无重试模式下不存在失败用例。

#### Scenario: 目标选择通过当前会话状态启用

- **GIVEN** E2E 用例打开 Review 录像查看器
- **WHEN** 测试进入目标选择模式
- **THEN** 用例 MUST 通过初始 Review 会话状态传入 `selectTarget`
- **AND** 用例 MUST 验证目标视频正在播放且候选目标可选择

#### Scenario: 快速研判标题针对当前选中项

- **GIVEN** E2E 用例加载包含快速研判结果的 Review
- **WHEN** 用户打开该 Review 的录像查看器
- **THEN** 测试 MUST 验证快速研判标题或回退摘要按当前选中的 Review 渲染
- **AND** 测试 MUST NOT 依赖旧版按时间重叠回退到其他 Review 的行为

#### Scenario: 全量 E2E 基线稳定通过

- **WHEN** 开发者运行构建后的全量 Playwright E2E 基线
- **THEN** 桌面端与移动端项目 MUST 均无意外失败或超时
- **AND** 基线 MUST 在关闭重试的条件下重复通过
