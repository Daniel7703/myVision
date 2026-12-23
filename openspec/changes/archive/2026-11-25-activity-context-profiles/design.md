# Design

## Context

动机见 `proposal.md` 的 Why。相关现状：

- `GenAIReviewConfig`（`myVision/config/camera/review.py`）里 `activity_context_prompt` 是唯一入口，默认值是 2497 字符的住宅室外防盗文本，之后由 `myVision/genai/prompts.py` 原样插入 `## Normal Activity Patterns for This Property`。
- 相机配置由 `myVision/config/config.py` 用 `deep_merge(camera.model_dump(exclude_unset=True), modified_global_config)` 合并，`review` 整段继承，因此相机层今天已经能覆盖任意 genai 字段。
- `myVision/ffmpeg_presets.py` 已经确立了「命名字符串预设 + 解析函数」的先例：`PRESETS_INPUT` 字典配合 `parse_preset_input`，未知名字返回 `None` 让调用方当作自由文本。
- `SemanticSearchConfig.model`（`myVision/config/classification.py`）确立了 `Enum | str` 的先例：已知值转枚举，未知字符串留到运行期解析并报错。

## Goals / Non-Goals

**Goals:**

- 用一行配置按场景选择活动上下文，内置覆盖常见场景。
- 保留自由文本覆盖，现有配置不改也能继续工作。
- 拼错模板名在启动阶段就失败，并给出可用名字。
- 模板可以携带该场景的默认关注点，解决「关注点为空导致结构化输出没有 `other_concerns` 字段」的问题。

**Non-Goals:**

- 不改 `myVision/genai/prompts.py` 中 prompt 的拼装方式与结构化输出 schema 的形状。
- 不做模板的热更新；review 分析进程不订阅配置变更，改完配置仍需重启。
- 不做模板的多语言版本；模板正文是发给模型的英文指令，输出语言仍由 `preferred_language` 决定。
- 不改前端配置表单的渲染逻辑，字段标题与描述由 Pydantic 元数据自动生成。

## Decisions

### 决策 1：模板放在顶层模块 `myVision/activity_contexts.py`

模板正文是纯数据，既不依赖配置模型，也不依赖 GenAI 客户端。放在顶层可以让 `myVision/config/` 引用它而不产生反向依赖，也避免 `config -> genai` 的循环导入。

备选方案是放进 `myVision/genai/`，但 `myVision/genai/__init__.py` 已经 import 了 `myVision.config`，配置层再引用 `myVision.genai` 会成环。

### 决策 2：`activity_context` 用 `Enum | str`，而不是纯枚举

纯枚举可以让配置 UI 直接渲染下拉框，但会堵死自定义模板。用 `ActivityContextEnum | str` 后，已知名字转成枚举（UI 仍能识别为可选项），未知字符串保留给自定义模板，与 `SemanticSearchConfig.model` 的处理方式一致。

解析发生在使用点而不是字段校验器里，因为自定义模板注册表在同一个配置对象上，字段级校验拿不到它。

### 决策 3：`activity_context_prompt` 保留为自由文本并优先

零破坏的迁移路径是让老字段继续可用：只要 `activity_context_prompt` 非空，就忽略模板。这样：

- 现有写了自定义长文本的配置行为完全不变；
- 新配置只需要 `activity_context: indoor_office` 一行；
- 两个都写时行为可预测，不需要在启动时报互斥错误。

代价是同一相机有两个入口，靠字段描述和文档说明优先级。

### 决策 4：默认值改为模板名，展开结果逐字等价

`activity_context` 默认 `residential_exterior`，而 `residential_exterior.prompt` 直接搬用原默认文本。因此未做任何配置变更的部署，注入 prompt 的正文与改动前完全一致，`residential_exterior` 的默认关注点为空，结构化输出 schema 也不变。

副作用是运行时配置接口里这一项从 2497 字符变成短名字，属于可观察的变化，但是改善。

### 决策 5：启动期校验放在 `post_validation` 的相机循环里

`post_validation` 已经在遍历 `self.cameras` 做 profile 引用校验，合并后的相机配置在 `self.cameras[name] = camera_config` 之后即可读到。在这里追加一项检查可以在启动阶段一次性找出所有拼错的模板名，而不是等到第一条 review 才失败。

错误信息需要列出「内置 + 该相机注册的自定义模板」的并集，所以自定义模板按相机存放（`review.genai.activity_context_templates`），而不是新增顶层配置段。

### 决策 6：相机选择模板时清掉继承来的自由文本

`review` 整段继承，如果全局写了 `activity_context_prompt`，相机只写 `activity_context: indoor_office`，合并后两个字段都在，自由文本会赢，相机选择被静默忽略。

处理方式是在 `deep_merge` 之前判断相机原始配置：相机显式设置了 `activity_context` 且没有设置 `activity_context_prompt` 时，从继承的那一份里移除 `activity_context_prompt`。实现时必须先复制嵌套字典，因为 `global_config.copy()` 是浅拷贝，直接 `pop` 会污染后续相机。

### 决策 7：模板默认关注点只在用户未配置时生效

`additional_concerns` 是列表，默认空。若用户为空，使用模板的 `concerns`；非空则完全按用户配置，不做合并。

理由：合并会让用户难以预测最终发给模型的内容，而「有就用用户的，没有才用模板的」足够直观。`residential_exterior` 的 `concerns` 为空，保证升级后行为不变。

## Risks / Trade-offs

- **[模板正文质量决定输出质量]** 七个模板都是人工编写的判定口径，写得不贴合场景会重演当前「模板与场景不匹配」的问题。缓解：只写场景级维度，不写具体地点细节，并在文档里说明可以覆盖。
- **[两个入口容易混淆]** 同时存在模板名与自由文本。缓解：字段描述和文档明确写出优先级，默认值改为模板名让新配置天然只用一个入口。
- **[自定义模板绕过了启动期拼写保护]** 名字存在但正文为空时无法从名字看出错误。缓解：解析后校验正文非空，为空则报错。
- **[关注点默认值改变了输出]** 切换到带关注点的模板后，结构化输出会多出 `other_concerns` 字段，时间线复盘会把这类 review 纳入。这是期望行为，但需要在文档里点明。

## Migration Plan

1. 搬移默认文本到 `myVision/activity_contexts.py` 的 `residential_exterior`，逐字复制。
2. `activity_context_prompt` 默认值改为 `None`，新增 `activity_context` 与 `activity_context_templates`。
3. 在 `run_analysis` 解析模板与关注点。
4. 在 `post_validation` 增加校验，在相机合并处增加继承清理。
5. 运行 `python3 generate_config_translations.py`，再跑 `python3 -u -m myVision.test`。
6. 重启本地后端，确认启动日志无配置错误，`/api/config` 中 `activity_context` 为模板名。

回滚：把三个配置字段恢复原状，或在配置里显式写回 `activity_context_prompt` 的旧文本；代码回滚到上一提交即可，不涉及数据迁移。
