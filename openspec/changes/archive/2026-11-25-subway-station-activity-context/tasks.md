# Tasks

## 1. 模板与枚举

- [x] 1.1 在 `myVision/activity_contexts.py` 新增 `SUBWAY_STATION_PROMPT`（四段式，覆盖正常客流与候车、站台边缘与轨道侵入、闭站滞留、遗留物、翻越闸机或护栏、进入隧道与设备间、破坏设备），并加入 `ACTIVITY_CONTEXTS["subway_station"]`，含四条默认关注点
- [x] 1.2 在 `myVision/config/camera/review.py` 的 `ActivityContextEnum` 增加 `subway_station` 成员，位置在 `warehouse` 与 `generic` 之间

## 2. 测试

- [x] 2.1 `myVision/test/test_activity_contexts.py` 增加断言：`subway_station` 可解析、正文包含站台与轨道相关关键词、默认关注点覆盖轨道侵入与闭站滞留、其他模板正文未变化（新增 2 个用例，共 13 个）
- [x] 2.2 `myVision/test/test_genai_prompts.py` 的模板遍历用例自动覆盖新模板，确认 8 个模板全部通过（`35 tests OK`）

## 3. 文档

- [x] 3.1 `docs/docs/configuration/genai/review_summaries.md` 的模板清单表新增 `subway_station` 行，说明适用场景与默认关注点数量（4 条）
- [x] 3.2 运行 `.venv/bin/python generate_config_translations.py`，确认没有字段变化时生成结果无差异（`git status` 无 locale 文件变更）

## 4. 集成验证

- [x] 4.1 运行 `~/.local/bin/uv tool run ruff@0.14.5 format myVision/`、`ruff check myVision/`，相关 3 个文件 `left unchanged`，检查 `All checks passed!`
- [x] 4.2 运行 `.venv/bin/python -m unittest myVision.test.test_activity_contexts myVision.test.test_genai_prompts myVision.test.test_config`，`35 tests OK`
- [x] 4.3 重启后端，确认启动无 `ValueError`，`GET /api/config` 中 `activity_context` 默认为 `residential_exterior`、模板表为空，相机 webcam 继承同一模板名
- [x] 4.4 运行 `openspec validate subway-station-activity-context --strict`，零警告

## Workflow follow-up

- 运行 `/opsx-verify-change` 校验实现与工件一致
- 运行 `/opsx-archive-change` 归档本 change
