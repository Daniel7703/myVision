# Proposal

## Why

快速行为研判的提示词目前固定为摔倒、打架、翻越和逃票四类行为，无法覆盖摄像头现场的其他危险行为或现象，例如人群聚集骚乱、着火、爆炸，也无法随场景调整。识别结果只以“疑似异常行为”等模糊词展示，警报视频顶部没有像完整 AI 分析那样的识别标题，用户必须先打开弹窗才能知道具体发生了什么。提示词同时完全硬编码，运维人员无法根据现场区域、摄像头角度或误报情况调整判断标准。

## What Changes

- 把固定四类行为输出改为危险行为或现象识别：结果包含清晰的总体标题 `title`、危险行为或现象列表 `behaviors` 和摘要；每个条目包含清晰标题、置信度和可见依据，不再要求固定的 `possible_fall`、`possible_fight`、`possible_climb`、`possible_fare_evasion` 字段。
- 提示词改为危险行为或现象研判，明确只报告可能造成人身伤害、财产损失、运营安全风险，或明显违反通行/票务规则的行为或现象；翻越围栏、逃票、打架、摔倒、人群聚集骚乱、着火、爆炸等只作为非穷尽示例，不是白名单。
- 正常行走、站立、交谈、排队、正常车辆通行等正常活动不得被报告，也不得产生快速研判警报、通知、需要复核状态或视频顶部标题。
- 标题必须具体直接，描述可见动作、现象及相关人员、车辆、物体或位置；禁止 `possible`、`suspected`、`abnormal`、`anomaly`、`unusual` 等模糊措辞，没有危险行为或现象时明确说明未观察到。
- 成功的快速研判结果在警报视频顶部展示模型生成的标题，且仅在结果需要人工复核时展示；存在完整摘要标题时继续优先展示完整摘要标题，避免两个顶部标题重叠。
- 保留现有相机级自定义提示词、内置模板只读接口、设置页提示词展示编辑、变量替换和弹窗排版对齐能力，并把弹窗内容改为危险行为或现象列表。
- 前端兼容历史四字段结果：旧结果仍可展示，缺失标题时使用摘要或首个检测到的行为作为回退标题。
- 快速研判推送通知改用模型标题，不再拼接固定四类行为名称。
- 更新配置文档、OpenAPI 描述、后端提示词、schema、通知和处理器测试，以及前端配置、弹窗和视频标题 e2e。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `genai-behavior-fast-triage`: 把固定四类行为改为危险行为或现象列表，增加清晰总体标题、正常行为不产生警报、视频顶部标题、通知标题和历史四字段结果兼容要求。
- `genai-config-ui`: 快速研判内置提示词展示和自定义提示词编辑继续保留，内置模板内容同步为危险行为或现象识别、正常行为不报告和清晰标题规则。

## Impact

- 后端：`myVision/config/camera/review.py`、`myVision/genai/types.py`、`myVision/genai/prompts.py`、`myVision/genai/__init__.py`、`myVision/data_processing/post/review_descriptions.py`、`myVision/comms/webpush.py`、`myVision/api/app.py`。
- API：新增只读 `GET /api/genai/fast_triage_prompt`，需要同步重新生成 `docs/static/frigate-api.yaml`。
- 前端：`web/src/types/review.ts`、`web/src/components/overlay/chip/FastTriageChip.tsx`、`web/src/views/recording/RecordingView.tsx`、快速研判配置 widget、i18n 文案、配置表单字段顺序。
- 测试：后端提示词、schema、配置、处理器、通知和 API 测试，前端配置、弹窗和视频标题 e2e。
- 文档：`docs/docs/configuration/genai/review_summaries.md`。
- 无数据库 schema 变更，无破坏性 API 变更，无新增依赖；历史快速研判结果通过前端适配继续可读。
