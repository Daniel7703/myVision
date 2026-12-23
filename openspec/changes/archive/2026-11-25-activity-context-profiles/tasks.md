# Tasks

## 1. 场景模板库

- [x] 1.1 新建 `myVision/activity_contexts.py`：`ActivityContext` 冻结 dataclass（`name` / `title` / `description` / `prompt` / `concerns`），`ACTIVITY_CONTEXTS` 字典覆盖 7 个模板，`resolve_activity_context(name, custom)` 与 `available_activity_context_names(custom)` 两个函数；模块不 import `myVision.config` 与 `myVision.genai`
- [x] 1.2 把 `myVision/config/camera/review.py` 里 `activity_context_prompt` 的默认文本逐字复制到 `residential_exterior.prompt`，其余 6 个模板按场景编写判定维度，`generic` 只保留中性描述。`residential_exterior.prompt` 与改动前的默认值做了字节级比对，完全一致（2497 字符）
- [x] 1.3 新建 `myVision/test/test_activity_contexts.py`：7 个模板齐全且正文非空、`generic` 不含 driveway/porch/package 等住宅词汇、内置命中、自定义命中、自定义与内置重名时内置优先、未知名字返回 `None`、`available_activity_context_names` 合并后有序。共 11 个用例

## 2. 配置模型

- [x] 2.1 `myVision/config/camera/review.py` 新增 `ActivityContextEnum`（7 个成员），加入 `__all__`
- [x] 2.2 `GenAIReviewConfig` 新增 `activity_context: ActivityContextEnum | str = ActivityContextEnum.residential_exterior`、`activity_context_templates: dict[str, str] = {}`，把 `activity_context_prompt` 默认值改为 `None`，三个字段都补 `title` 与 `description`；另加 `field_validator("activity_context", mode="before")` 把已知名字转成枚举
- [x] 2.3 在 `myVision/test/test_config.py` 增加 `TestActivityContextConfig`（6 个用例）：`activity_context: indoor_office` 可加载且取值保留；自定义模板名可加载；未知名字在配置加载时抛错且错误信息含可用模板名；自由文本可绕过校验；相机选模板时清理继承的自由文本

## 3. 运行时解析

- [x] 3.1 `myVision/data_processing/post/review_descriptions.py` 的 `run_analysis`：`activity_context_prompt` 非空则用它，否则解析 `activity_context` 取正文；关注点在 `additional_concerns` 为空时回退到模板默认值
- [x] 3.2 解析结果为空正文时记录错误并回退到 `generic`，避免把空字符串注入 prompt
- [x] 3.3 `myVision/test/test_genai_prompts.py` 增加 `TestActivityContextPrompt`：传入模板正文时原样出现在生成的 prompt 中，并逐一验证 7 个模板

## 4. 相机级继承清理

- [x] 4.1 `myVision/config/config.py` 相机合并处：相机原始配置显式设置 `review.genai.activity_context` 且未设置 `activity_context_prompt` 时，从继承的全局配置副本中移除 `activity_context_prompt`（先复制嵌套字典，避免污染其他相机）
- [x] 4.2 `post_validation` 的相机循环里追加模板名校验，无法解析时报错并列出可用模板名
- [x] 4.3 在 `myVision/test/test_config.py` 增加：全局设置自由文本、相机选择模板时，相机最终使用的是模板正文而非全局自由文本

## 5. 文档与生成文件

- [x] 5.1 扩充 `docs/docs/configuration/genai/review_summaries.md` 的 `### Defining Typical Activity`：7 个模板的清单表、`activity_context` 用法、自由文本优先级、`activity_context_templates` 自定义写法、按相机覆盖示例
- [x] 5.2 运行 `.venv/bin/python generate_config_translations.py` 重新生成 `web/public/locales/en/config/{global,cameras}.json`，确认新增字段 `review.genai.activity_context` 与 `review.genai.activity_context_templates` 的标题与描述进入生成结果

## 6. 集成验证

- [x] 6.1 运行 `ruff format --check myVision/`、`ruff check myVision/`、`.venv/bin/python -m unittest myVision.test.test_activity_contexts myVision.test.test_genai_prompts myVision.test.test_config`。ruff 用 `~/.local/bin/uv tool run ruff@0.14.5` 执行，检查全通过；本 change 的 7 个文件已格式化，33 个相关用例全部通过
- [x] 6.2 运行 `python3 -u -m myVision.test` 全量测试。宿主机上 19/20 组失败，根因是测试默认使用 `/labelmap.txt` 与 `/config` 目录，宿主机两者都不可用；用 `git stash` 对比 `test_detector_device` 得到相同的 9 个错误，确认是既有环境限制而非本 change 引入（CI 在容器内运行）
- [x] 6.3 重启后端，确认启动无配置错误、`GET /api/config` 中 `review.genai.activity_context` 为 `residential_exterior`、`activity_context_prompt` 为 `null`、`activity_context_templates` 为 `{}`，`Loaded arcface model on OpenVINO GPU` 正常出现
- [x] 6.4 场景选型留给后续 `indoor-llm-analysis`：本 change 只提供模板库与选择机制，不改变默认场景。模板正文注入已由 `TestActivityContextPrompt` 覆盖，7 个模板逐一验证
- [x] 6.5 运行 `openspec validate activity-context-profiles --strict` 确认零警告

## Workflow follow-up

- 运行 `/opsx-verify-change` 校验实现与工件一致
- 运行 `/opsx-archive-change` 归档本 change
