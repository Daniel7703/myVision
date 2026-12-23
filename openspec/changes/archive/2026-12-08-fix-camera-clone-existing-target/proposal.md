# Proposal

## Why

在「设置 -> 全局设置 -> 复制设置」中，将 `Subway-run1` 的设置复制到现有摄像头 `Subway-Fight` 会失败。复现结果显示：两侧有效配置几乎一致，实际只生成了 `type` 和空的 `profiles: {}` 两个 payload；后端无法把空对象展开为配置更新，于是返回 400 `No configuration data provided`。前端随后只提示“摄像头复制失败”，既没有说明失败的是哪个设置分区，也没有列出哪些内容没有复制成功。

此外，现有摄像头复制路径在第一个失败 payload 处直接停止，后续分区不会继续尝试；后端 `update_yaml` 在删除不存在的键时直接抛 `KeyError`，可能让包含重置标记的整批更新返回 500。这个问题会影响其他源/目标组合，即使本次 `Subway-run1 -> Subway-Fight` 不是由它触发。

## What Changes

- 复制设置只提交真实变更：空 `profiles`、空遮罩等无法表示为配置更新的 payload MUST 不再生成；预览中的变更数量只统计实际变更。
- 当源摄像头与现有目标摄像头没有差异时，复制 SHALL 作为无操作成功完成，并给出“没有需要复制的差异”提示，而不是报错。
- 现有摄像头复制失败时，界面 SHALL 按摄像头列出失败或未复制的设置分区（使用用户可见的分类名称），并保留后端错误信息；单个分区失败后 SHALL 继续尝试其余分区，以便给出完整结果。
- 后端批量配置写入 SHALL 把“删除不存在的键或数组下标”视为幂等无操作，不得因为重置标记而中止整批写入；仍然保持整批原子性。
- 后端配置写入失败时 SHALL 返回包含失败配置路径的可读错误，便于前端定位具体设置。
- 补充中文和英文界面文案，以及前端/后端回归测试。

## Capabilities

### New Capabilities

- `camera-config-clone`: 定义摄像头设置复制到现有摄像头时的有效差异计算、空 payload 抑制、无操作结果、以及按设置分区的失败/未复制报告。
- `config-write-integrity`: 定义批量配置写入的幂等删除、原子性，以及失败时返回具体配置路径的错误语义。

### Modified Capabilities

<!-- 无。现有 specs 中没有摄像头复制或配置写入能力。 -->

## Impact

- 前端：`web/src/utils/cameraClone.ts`、`web/src/components/settings/CloneCameraDialog.tsx`、`web/src/utils/configUtil.ts`（如预览过滤需要）、`web/public/locales/en/views/settings.json`、`web/public/locales/zh-CN/views/settings.json`。
- 后端：`myVision/util/builtin.py`（`update_yaml` / `update_yaml_file_bulk`）、`myVision/api/config_write.py`（错误响应与路径上下文）。
- 测试：`myVision/test/test_update_yaml.py`、HTTP 配置写入相关测试、前端单元测试或 E2E 复制设置用例。
- API：`PUT /config/set` 的请求结构不变；仅错误响应更具体，空更新仍返回 400。
- 兼容性：现有 YAML 与其他配置写入调用保持原有行为；删除不存在的键由报错改为无操作。
