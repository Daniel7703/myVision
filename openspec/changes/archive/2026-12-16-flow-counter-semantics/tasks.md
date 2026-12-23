# Tasks

## 1. 配置模型与校验

- [x] 1.1 在 `myVision/config/camera/flow.py` 的 `FlowLineConfig` 中增加 `min_consecutive_frames`（默认 2，正整数）和 `max_absent_seconds`（默认 2.0，非负有限数）及字段说明，并在 `myVision/test/test_flow_config.py` 补充默认值、有效值和非法值测试；运行 `python3 -u -m unittest myVision.test.test_flow_config` 验证通过。

## 2. 计数状态机

- [x] 2.1 在 `myVision/track/flow_counter.py` 实现有限线段投影、已确认侧别与待确认侧别状态、连续帧确认、滞回带重置、冷却判断及以确认帧 `frame_time` 记录计数时间，并更新和补充 `myVision/test/test_flow_counter.py` 中端点内外、方向、连续确认、滞回重置、冷却与时间戳测试；运行 `python3 -u -m unittest myVision.test.test_flow_counter` 验证通过。
- [x] 2.2 在 `myVision/track/flow_counter.py` 实现普通漏帧保留与 `max_absent_seconds` 超时清理、基于 `obj_data["end_time"]` 的明确轨迹结束立即清理，并在 `myVision/test/test_flow_counter.py` 补充短暂漏帧保留、缺失帧不增加待确认计数、超时清理、明确结束清理及同 ID 重建测试；运行 `python3 -u -m unittest myVision.test.test_flow_counter` 验证通过。

## 3. 配置界面、生成产物与文档

- [x] 3.1 在 `web/src/types/frigateConfig.ts` 增加新字段类型，在 `web/src/components/config-form/theme/fields/FlowLinesField.tsx` 增加两个配置输入与默认值，并在 `web/public/locales/en/views/settings.json` 和 `web/public/locales/zh-CN/views/settings.json` 增加对应文案；运行 `npm --prefix web exec tsc -- --noEmit` 验证类型检查通过，并检查表单可渲染新字段。
- [x] 3.2 运行 `python3 generate_config_translations.py` 重新生成 `web/public/locales/en/config/{global,cameras}.json`，并为 `web/public/locales/zh-CN/config/cameras.json` 补充新字段中文文案；通过检查生成文件包含新字段且 `git diff` 仅包含预期变更验证完成。
- [x] 3.3 更新 `docs/docs/configuration/flow_counting.md`，说明有限线段端点范围、连续确认、漏帧超时与配置项默认值；检查文档包含 `min_consecutive_frames`、`max_absent_seconds` 及对应行为说明验证完成。

## 4. 集成验证

- [x] 4.1 运行相关后端测试 `python3 -u -m unittest myVision.test.test_flow_counter myVision.test.test_flow_config myVision.test.test_flow_writer myVision.test.test_flow_cleanup myVision.test.test_flow_debug_overlay myVision.test.http_api.test_http_flow myVision.test.test_camera_config_updater`，并对改动 Python 文件运行 `ruff check` 与 `ruff format --check`，验证全部通过。

## Workflow follow-up

- 实现与验证完成后，按项目评审要求审查变更，再归档 `flow-counter-semantics`。
- 归档后确认规格同步结果。
