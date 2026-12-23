# Tasks

## 1. 模板与枚举

- [x] 1.1 在 `myVision/activity_contexts.py` 新增 `PLAZA_PROMPT` 与 `ROAD_TRAFFIC_PROMPT`（四段式，覆盖正常活动、可疑活动、严重威胁、评估指引），并加入 `ACTIVITY_CONTEXTS["plaza"]` 与 `ACTIVITY_CONTEXTS["road_traffic"]`，各含三条默认关注点，位置在 `subway_station` 与 `generic` 之间
- [x] 1.2 在 `myVision/config/camera/review.py` 的 `ActivityContextEnum` 增加 `plaza` 与 `road_traffic` 成员，位置在 `subway_station` 与 `generic` 之间

## 2. 前端文案

- [x] 2.1 `web/public/locales/en/views/settings.json` 的 `review.activityContext` 增加 `plaza`（Public plaza）与 `road_traffic`（Road traffic）
- [x] 2.2 `web/public/locales/zh-CN/views/settings.json` 的 `review.activityContext` 增加 `plaza`（广场）与 `road_traffic`（公路车流）

## 3. 测试

- [x] 3.1 `myVision/test/test_activity_contexts.py` 增加断言：`plaza` 与 `road_traffic` 可解析、正文包含场景关键词、默认关注点覆盖约定的三类风险、可从枚举解析

## 4. 文档

- [x] 4.1 `docs/docs/configuration/genai/review_summaries.md` 的模板清单表新增 `plaza` 与 `road_traffic` 两行，说明适用场景与默认关注点数量（各 3 条）

## 5. 验证

- [x] 5.1 运行 `.venv/bin/python -m unittest myVision.test.test_activity_contexts myVision.test.http_api.test_genai_activity_contexts`，19 个用例通过
- [x] 5.2 运行 `uvx ruff format --check` 与 `uvx ruff check`，相关 3 个 Python 文件通过
- [x] 5.3 运行 `npx prettier --check` 校验两个 locale 文件通过
- [x] 5.4 调用 `activity_context_catalog()` 确认模板顺序为 `... subway_station, plaza, road_traffic, generic`，枚举成员一致
- [x] 5.5 运行 `openspec validate plaza-and-road-traffic-activity-contexts --strict`，零警告
