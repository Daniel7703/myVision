# Design

## Context

快速行为研判的提示词由 `myVision/genai/prompts.py` 中的 Python f-string 生成，动态值直接拼进字符串，没有可供配置界面读取的模板。相机级 `FastTriageConfig` 也没有提示词字段。当前输出 schema `FastTriageOutput` 固定要求 `possible_fall`、`possible_fight`、`possible_climb`、`possible_fare_evasion` 四个字段，提示词也只描述这四类行为，因此无法覆盖摄像头现场的其他危险行为或现象，例如人群聚集骚乱、着火、爆炸，也没有明确排除正常活动。展示层把结果统一写成“Possible ...”或“疑似异常行为”，标题不够直接。

结果弹窗 `FastTriageDialog` 与 GenAI 摘要弹窗 `GenAISummaryDialog` 已经共用 Dialog/Drawer 切换和内容容器类名，但内部标题、标签和值的排版不同。警报视频顶部目前只在 `RecordingView` 中通过 `GenAISummaryChip` 展示完整摘要标题，快速研判没有对应标题。

配置界面由 RJSF 根据 Pydantic schema 自动生成，`review.ts` 控制字段顺序和 uiSchema，`frigateTheme.ts` 注册自定义 widget。已有 `ActivityPromptTextareaWidget` 证明自定义 widget 可以读写表单值。后端已有 `GET /genai/activity_contexts` 作为配置界面展示内置提示词的先例。

## Goals / Non-Goals

**Goals:**

- 把固定四类行为改为危险行为或现象识别，只报告可能造成人身伤害、财产损失、运营安全风险，或明显违反通行/票务规则的行为或现象；正常活动不报告。
- 为每次成功结果生成清晰、直接的总体标题和逐项标题，不使用模糊前缀。
- 在警报视频顶部展示快速研判总体标题，并复用完整摘要标题的定位和样式。
- 让相机级自定义提示词完整替换内置提示词，同时保留结构化输出 schema、超时、关闭 thinking 和禁用自动重试等运行时约束。
- 让内置提示词只有一个后端来源，配置界面通过只读接口展示，避免前后端文案漂移。
- 用变量替换保留摄像头、Review 时间、区域、人数、帧时间和首选语言等动态上下文。
- 让快速研判弹窗在桌面端和移动端复用 GenAI 摘要弹窗的排版语言。
- 保持已有配置、已有快速研判结果和 Review 行为兼容。

**Non-Goals:**

- 不提供按单次 Review 临时修改提示词或立即重跑的能力。
- 不改变快速研判的触发条件、帧数、预算、重试、冷却和状态值。
- 不改变完整 Review 摘要的提示词或展示。
- 不新增提示词版本管理、审计日志、跨相机模板库或行为分类库。
- 不改变 Review 严重级别、核查状态或列表数量。
- 不把正常活动、普通人群流动或没有可见危险证据的场景报告为需要复核，也不为其创建警报、通知或视频顶部标题。
- 不尝试确认身份、动机、法律责任或事件结论，结果仍然只是需要人工复核的线索。

## Decisions

### 1. 内置提示词改为危险行为或现象识别模板

把当前 `build_fast_behavior_triage_prompt` 的 f-string 拆成模块级模板常量和格式化函数。模板使用 `string.Template` 的 `$camera`、`$review_start`、`$zones`、`$people_tracked`、`$frame_times`、`$preferred_language` 变量，动态值在发送前替换。`$preferred_language` 由调用方预格式化为完整句子或空字符串，以保留现有“未知语言不追加句子”的行为。

模板正文改为危险行为或现象识别：

- 要求模型审查按时间排序的帧，只报告在画面中可见、可能造成人身伤害、财产损失、运营安全风险，或明显违反通行/票务规则的危险行为或现象。
- 明确说明不限于固定分类，翻越围栏、逃票、打架、摔倒、人群聚集骚乱、着火、爆炸、追赶、投掷物品、破坏设施、进入限制区域等只作为非穷尽示例。
- 明确正常行走、站立、交谈、排队、正常车辆通行等正常活动不得报告，也不得因此产生需要复核状态。
- 要求每个条目必须有可见证据，不得根据身份、动机、声音或画面外信息推断。
- 要求总体标题直接描述最重要的危险行为或现象及相关人员、车辆、物体或位置，条目标题直接描述该行为或现象。
- 明确禁止 `possible`、`suspected`、`abnormal`、`anomaly`、`unusual`、`疑似`、`异常`、`可疑` 等模糊措辞。
- 要求没有危险行为或现象时返回空行为列表，并使用明确的未观察到标题，不产生警报、通知或视频顶部标题。
- 保留 JSON only、证据长度、置信度下限和首选语言规则。

选择 `string.Template` 而不是 `str.format` 或 `%`：提示词包含 JSON 示例和百分号时，后两者容易与占位符冲突；`safe_substitute` 会保留未知变量，适合用户可编辑的模板。文档说明字面美元符号可写成 `$$`。

`FAST_TRIAGE_PROMPT_VARIABLES` 与模板放在同一模块，接口和配置界面都从该结构读取变量名称与说明。

### 2. 自定义提示词是相机级可选字段，空值回退内置

在 `FastTriageConfig` 增加 `prompt: str | None = None`，带标题和描述，限制 20000 字符。验证器去除首尾空白，空白字符串转换为 `None`。非空时完整替换内置模板；为空时使用内置模板。

选择 `None` 而不是默认填入内置模板：默认填入会让所有保存过配置的相机都把当时的模板固化下来，后续内置模板改进无法生效，也会放大配置体积。选择完整替换而不是追加，是用户明确要求；代价是用户可能删除危险行为范围、正常行为排除、清晰标题或安全措辞，设计通过结构化 schema、结果校验、失败状态、配置界面提示和文档警告来限制影响。

### 3. 新增只读内置提示词接口

新增 `GET /api/genai/fast_triage_prompt`，使用与 `/genai/activity_contexts` 一致的 `allow_any_authenticated()`，返回：

```json
{
  "template": "带 $camera 等变量的危险行为或现象识别模板",
  "placeholders": [
    { "name": "camera", "description": "Camera name" }
  ]
}
```

模板和变量列表直接来自 `myVision/genai/prompts.py`，保证与运行时使用的内容一致。接口不返回任何相机配置、Review 数据或凭据。新增端点后运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`。

选择接口而不是前端常量：内置模板较长且会随版本演进，前端复制会产生漂移。选择静态模板而不是渲染示例：渲染示例需要具体 Review 数据，配置页没有可靠数据，容易误导用户。

### 4. 运行时把自定义模板传入现有调用链

`generate_fast_behavior_triage` 增加 `prompt_template: str | None = None` 参数，调用 `build_fast_behavior_triage_prompt` 时传入。`review_descriptions.py` 的 `_run_fast_triage` 从当前 `fast_config.prompt` 读取并传递，因此每次重试都会使用最新相机配置。响应格式始终由 `build_fast_behavior_triage_response_format()` 生成，与提示词内容无关。

调试保存继续写入变量替换后的实际提示词，便于排查用户自定义模板。自定义提示词不改变 `enable_thinking=False`、`max_retries=0`、模型超时和总预算。

### 5. 输出 schema 改为标题、危险行为或现象列表和摘要

`myVision/genai/types.py` 改为：

```python
class FastBehaviorFinding(BaseModel):
    title: str          # 1..80
    confidence: float   # 0.5..1.0
    evidence: str       # 1..160

class FastTriageOutput(BaseModel):
    title: str                              # 1..80
    behaviors: list[FastBehaviorFinding]    # 0..8，默认空列表
    summary: str                            # 1..200
```

两个模型都保持 `extra="forbid"`。行为列表只包含已报告的危险行为或现象，不再需要 `detected` 字段；正常活动不得进入列表。条目可以描述人物动作、群体现象或环境现象，例如人群聚集骚乱、着火、爆炸。`needs_review` 由 `bool(output.behaviors)` 推导，空列表表示未观察到危险行为或现象，不产生警报、通知或视频顶部标题。行为标题和总体标题共享 80 字符上限，避免顶部标题和弹窗标签被截断。行为数量上限为 8，防止模型在单次请求中生成无界输出。

`_finish_fast_triage` 的结果字典增加 `title`，`behaviors` 改为列表，`needs_review` 按列表是否非空计算。`review_descriptions.py` 不再遍历固定字段，而是保存 `output.title`、`[finding.model_dump() for finding in output.behaviors]` 和 `output.summary`。存储仍写入 `ReviewSegment.data.fast_triage`，没有数据库 schema 变更。

### 6. 配置界面使用专用 RJSF widget

新增 `FastTriagePromptWidget`，在 `frigateTheme.ts` 注册为 `fastTriagePromptTextarea`，并在 `review.ts` 的 `uiSchema.genai.fast_triage.prompt` 指定。字段加入 `fieldOrder`，位于现有快速研判字段之后。widget 包含：

- 通过 SWR 请求 `genai/fast_triage_prompt` 的内置模板展示区，等宽、可滚动、只读。
- 加载中、加载失败和重试状态。
- 变量名称与说明列表。
- 可编辑 textarea，值绑定 `review.genai.fast_triage.prompt`，占位提示“留空使用内置提示词”。
- “以内置提示词为起点”按钮：把模板写入表单，不自动保存。
- “清空并使用内置提示词”按钮：把字段设为空。
- 完整替换提示：说明自定义内容不会追加内置规则，建议保留危险行为或现象范围、正常行为不报告、清晰标题、可见依据和需要人工复核等说明。
- 字符计数和 schema 校验错误展示。

选择专用 widget 而不是扩展 `CameraReviewClassification`：该 section extra 目前只处理字符串数组形式的区域选择，加入大段文本编辑会混淆职责。选择 RJSF widget 而不是独立页面：字段需要参与现有表单校验、脏状态和保存流程。

### 7. 弹窗复用共享的标签/值排版组件

新增轻量组件 `AnalysisField`，固定使用 `text-sm text-primary/40` 作为标签、`text-sm` 作为值容器。`GenAISummaryDialog` 改用它渲染标题、场景、置信度和关注点，保持现有文案和值不变；`FastTriageDialog` 用它渲染状态、总体标题、摘要、危险行为或现象列表、失败说明和原因。

快速研判弹窗移除彩色横幅、行为卡片和自定义标题行，改为与摘要弹窗相同的标题和字段顺序。弹窗主标题仍使用快速研判的固定标题，模型生成的总体标题作为“标题”字段的值，避免与弹窗标题混淆。状态徽标作为“状态”字段的值保留；每个行为使用清晰标题作为标签，置信度和依据作为值。范围提示和帧信息保留为较小的辅助文本。保留 `data-testid="fast-triage-dialog"`，并为状态、标题和行为行增加稳定的 test id。

选择共享组件而不是复制 class：复制会再次漂移；共享组件只改变 `GenAISummaryDialog` 的内部实现，不改变其外部行为。选择保留快速研判特有字段而不是完全照搬摘要弹窗字段：状态、总体标题、危险行为或现象列表、依据和失败原因是快速研判的核心信息。

### 8. 警报视频顶部展示快速研判标题

新增 `FastTriageSummaryChip`，与 `FastTriageDialog` 放在同一文件并从 `FastTriageChip.tsx` 导出。组件只在以下条件全部满足时渲染：

- Review 存在 `data.fast_triage`。
- `status` 为 `success`。
- `needs_review` 为真且存在可用标题。
- Review 没有 `data.metadata.title`。

正常活动或空列表结果因 `needs_review` 为假不会渲染顶部标题。组件复用 `GenAISummaryChip` 的定位和样式：`absolute left-1/2 top-8 z-30`、最大宽度、居中、圆角胶囊、`bg-card text-primary`（桌面）或 `bg-secondary-foreground text-white`（移动）。图标使用 `LuShieldAlert`，标题使用 `truncate` 防止溢出，`data-testid="fast-triage-video-title"`。点击复用 `FastTriageDialog` 的触发器，桌面打开对话框，移动端打开抽屉。

在 `RecordingView` 的视频顶部两处位置（桌面/平板主画面和移动时间线画面）把 `FastTriageDialog` 与 `FastTriageSummaryChip` 放在现有 `GenAISummaryDialog` 和 `GenAISummaryChip` 旁边。组件内部判断完整摘要标题优先，因此两者不会同时显示。历史结果通过兼容层生成回退标题。

### 9. 历史四字段结果在前端归一化

新增 `web/src/utils/fastTriage.ts`，提供 `normalizeFastTriageResult(result)`：

- 新结果：直接使用 `result.title` 和 `result.behaviors` 列表。
- 旧结果：检测 `possible_fall`、`possible_fight`、`possible_climb`、`possible_fare_evasion` 是否为对象，把 `detected` 为真的字段转换为行为条目，标题使用现有本地化键 `behavior.fall`、`behavior.fight`、`behavior.climb`、`behavior.fareEvasion`。
- 缺少总体标题时，依次使用 `summary`、首个已检测行为标题作为回退。
- 缺失字段、未知字段或空行为列表不得抛错。

归一化后的行为条目使用 `title?: string` 和 `titleKey?: string`，展示层优先渲染 `title`，否则渲染 `t(titleKey)`。这样新结果使用模型标题，旧结果继续使用翻译文案。

### 10. 通知使用快速研判标题

`myVision/comms/webpush.py` 的 `fast_triage` 分支移除固定四字段名称映射，改为读取 `fast_triage.title`。缺少标题时依次回退到 `summary` 和首个行为标题；仍为空时使用中性标题，例如相机名加“需要人工复核”。通知正文继续使用“Review the footage.”风格，不表述为已确认事件。正常活动或空列表结果因 `needs_review` 为假不会发送通知。发送条件、冷却、去重和 `direct_url` 保持不变。

### 11. 配置翻译和文案走现有生成与 i18n 流程

Pydantic 字段的标题和描述通过 `python3 generate_config_translations.py` 生成到配置语言文件，不手改生成的 JSON。新增按钮、变量说明、加载失败、校验和弹窗标签写入 `views/settings` 与 `views/review` 命名空间，并运行 `npm run i18n:extract`。中文和英文同步补齐。移除不再使用的“Possible ...”行为标签和横幅文案。

## Risks / Trade-offs

- [危险识别可能过度报告，尤其是把正常活动当成危险行为] → 提示词明确排除正常活动，要求可见证据和保守判断，行为数量上限 8，置信度下限 0.5，空列表表示未观察到危险行为或现象，结果始终标注需要人工复核。
- [着火、爆炸、人群聚集骚乱等环境或群体现象容易被按人物动作模板漏报] → 提示词把现象与人物动作并列，schema 条目允许描述现象，测试覆盖着火、爆炸和人群聚集骚乱样例。
- [清晰标题与不确定性表达冲突] → 标题只描述可见动作，不写“可能”；弹窗和通知在标题附近明确标注需要人工复核，并禁止断言身份、动机或法律责任。
- [完整替换可能删除危险行为范围、正常行为排除、清晰标题或 JSON 指令] → 结构化 schema 和结果校验始终生效；界面默认展示内置模板并提供“以内置提示词为起点”；文档明确建议保留关键说明。
- [用户模板中的未知变量被原样发送] → 界面列出受支持变量；文档说明未知变量不会替换，也不会导致请求失败。
- [模板过长增加请求和配置体积] → 后端和表单统一限制 20000 字符，空白值归一化为空。
- [输出结构变化影响已有结果] → 前端归一化同时支持新列表和旧四字段；顶部标题和弹窗都有回退逻辑；处理器和前端测试覆盖两种结构。
- [顶部标题与完整摘要标题冲突] → 完整摘要标题优先，快速研判标题在检测到完整摘要标题时不渲染。
- [通知标题变短或缺少标题] → 使用标题、摘要、首个行为、中性标题四级回退，发送失败不影响 Review。
- [共享排版组件影响 GenAI 摘要弹窗] → 只替换重复的标签/值 div，不改变文案、字段顺序或值；现有摘要测试和构建检查覆盖回归。
- [自定义提示词只影响后续尝试，用户可能误以为当前结果会更新] → 保存提示和文档明确说明不会自动重跑当前 Review。

## Migration Plan

1. 先发布后端 schema、危险行为或现象提示词、自定义提示词字段和模板接口。旧配置没有 `prompt` 时继续使用内置模板。
2. 发布前端归一化、配置 widget、弹窗排版和视频顶部标题。旧的快速研判结果通过归一化继续展示。
3. 运行 `generate_api_auth_spec.py`、`generate_config_translations.py` 和 `npm run i18n:extract`，提交生成文件。
4. 回滚时先回滚前端入口，再停止读取 `prompt`；已保存的自定义提示词会保留在配置中但不生效。已写入数据库的新结构结果需要新前端兼容，旧前端无法读取 `behaviors` 列表时可能显示为空，因此回滚顺序必须保留兼容层或清理新结果。

## Open Questions

无。
