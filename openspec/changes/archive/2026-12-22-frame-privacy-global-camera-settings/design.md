# Design

## Context

画面隐私目前只有一个自定义页面（`web/src/views/settings/FramePrivacyView.tsx`）：全局范围无法编辑，摄像头范围保存时写出整段配置，后续修改全局默认不再影响该摄像头。后端已经具备全局与摄像头两级配置，`resolve_frame_privacy` 逐字段回退（`params` 与 `surfaces` 整体替换），并在加载时对整段配置做严格校验。

目标检测等配置页使用通用机制（`SingleSectionPage` + `ConfigSection`）：表单初始值来自 `/api/config`，摄像头页保存时只写入与基准不同的叶子，表单上标出摄像头覆盖，`/api/config` 同时提供摄像头生效值与 `base_config`。画面隐私要接入同一机制，需要解决三个差异：

- `FramePrivacyConfig` 的字段全部是 `Any`，JSON Schema 里只有标题与描述，通用表单无法渲染。
- `/api/config` 里的 `frame_privacy` 是摄像头与全局按键深合并后的原始字段，不是生效值。已验证：摄像头 `params: {block_size: 8}` 加上全局 `params: {strength: 8}` 时接口返回两个键都存在，而解析结果只有 `block_size`。
- 通用保存按"与摄像头当前值比较"生成差异。画面隐私需要"与全局生效值比较并整段替换"，否则已固定的字段无法恢复为跟随全局。

约束：现有 YAML 键、校验规则、拒绝行为与错误文案保持不变（现有测试断言错误文案里的摄像头名、字段路径与取值范围）；`GET /frame_privacy` 的路径与响应结构不变。本变更只产出规划，不改代码。动机见 `proposal.md`。

## Goals / Non-Goals

Goals:

- 全局与摄像头各有一个"画面隐私"页面，使用与目标检测相同的通用表单、覆盖标识、保存全部与重启提示。
- 摄像头页显示生效值，保存后未覆盖的字段继续跟随全局，单个字段可以恢复为全局默认。
- 变换种类与参数来自运行时注册表。
- 全局画面隐私页仅在配置表单下方显示无法变换的路径，不显示按摄像头的状态卡片；摄像头画面隐私页不显示状态卡片。
- 现有配置文件与状态接口保持兼容。

Non-Goals:

- 不支持配置档案（profile）。档案切换不会重新执行 `resolve_frame_privacy`，已解析的设置会停留在旧值。
- 不做运行时热更新。保存后仍需重启，与现状一致。
- 不改动变换管线、种类实现、状态接口与遮罩边界。
- 不迁移已有 YAML，不扩展 `base_config`。

## Decisions

### 1. 保留宽松的加载模型，只为表单输出带类型的 Schema

保留 `FramePrivacyConfig`（字段 `Any`、`extra="allow"`）作为加载模型，`resolve_frame_privacy` 仍是唯一的校验者。新增只用于生成 Schema 的带类型模型，通过 `FramePrivacyConfig.__get_pydantic_json_schema__` 返回内联 JSON Schema，使 `FrigateConfig.model_json_schema()`（`GET /config/schema.json`、E2E 夹具生成脚本、`generate_config_translations.py` 共用）得到带类型的字段：

- `enabled`：布尔，默认 `false`。
- `kind`：字符串，默认 `blur`，不带枚举（种类来自运行时注册表）。
- `params`：对象，值为数字，默认 `{}`。
- `surfaces`：对象，四个输出面各一个布尔属性，默认全部 `true`，不允许额外键。
- `extend_to_recording`、`extend_to_detection`：布尔，默认 `false`。
- `max_fps`：数字，范围 0.5 到 60，默认 10。
- `regions`：对象，含 `mode`（枚举 `full_frame`、`detections`，默认 `full_frame`）、`categories`（字符串数组，默认 `person`、`face`、`license_plate`）、`padding`（整数 0 到 1000，默认 0）、`no_region_fallback`（枚举 `full_frame`、`untransformed`，默认 `full_frame`），不允许额外键。

Schema 的默认值与范围从解析器使用的同一组常量生成，并加测试断言 Schema 默认值与 `default_settings()` 一致。

理由：把加载模型改成带类型会让 pydantic 在 `post_validation` 之前校验，替换掉解析器按摄像头、字段、范围给出的错误文案和整段拒绝行为，现有测试固定了这些文案。

备选方案：把加载模型改成带类型（拒绝，改变校验时机与文案）；在前端手写 Schema（拒绝，会与后端常量漂移，且生成配置翻译与 E2E 夹具都依赖后端 Schema）。

### 2. `/api/config` 暴露生效值

`GET /config` 在序列化之后，把 `frame_privacy` 替换为解析结果：全局取 `resolve_frame_privacy(None, None, global_raw)`，每个摄像头取 `camera.get_frame_privacy()`，都不带 `sources`（在 `FramePrivacySettings` 上新增一个输出配置字典的方法）。

理由：通用表单的初始值与比较基准都来自 `/api/config`。原始合并值会让摄像头页显示解析器不会产生的按键混合结果，覆盖标识（按值比较）也会出错。

备选方案：保留原始值并在前端重写解析逻辑（拒绝，会重复种类默认值与整体替换规则）；借用 `base_config`（拒绝，它的语义是档案生效前的摄像头值，且只在档案激活时出现）。

### 3. 摄像头保存：整段替换为"与全局生效值不同的字段"

摄像头级保存用一个纯函数计算要写入的字段，基准是全局生效值：

- 标量、数组以及 `regions` 的各叶子：与基准不同才写入。
- `params` 与 `surfaces`：任意一项不同就写入完整的当前对象。
- 请求带 `replace_paths: ["cameras.<name>.frame_privacy"]`，让摄像头段先被删除再按上述字段重建。
- 没有任何字段不同时，发送摄像头路径上的 `frame_privacy: ""` 删除整段。`config/set` 在 `config_data` 为空时会在处理 `replace_paths` 之前返回 400，所以删除必须显式发送。
- 该函数同时用于单页保存与"保存全部"，并在单页保存时绕过"没有差异就不发请求"的提前返回。

全局级保存用同一个函数，基准是当前全局生效值，只写入改动字段，不带 `replace_paths`。全局级同样需要把 `params` 与 `surfaces` 作为整体写入：只写 `surfaces.share: false` 会让解析器只选中 `share`，其余输出面不再变换。

理由：通用保存与摄像头当前值比较，等于全局当前值的字段会继续固定，单字段恢复全局只会把全局值显式写进摄像头而不是移除键。逐键写入 `params` 或 `surfaces` 在整体替换语义下会悄悄改变其他项。

备选方案：通用差异加 `""` 删除（拒绝，前端无法知道 YAML 里固定了哪些键）；对 `params` 与 `surfaces` 逐键写入（拒绝，语义错误）。

### 4. 覆盖标识与恢复沿用通用钩子

把 `frame_privacy` 加入 `OVERRIDABLE_SECTIONS`、`sectionPages.ts` 的两张映射、`CAMERA_SECTION_MAPPING`、`GLOBAL_SECTION_MAPPING`、`CAMERA_SELECT_BUTTON_PAGES`、`settingsViewGroups` 的摄像头分组；两个页面都用 `createSectionPage("frame_privacy", level)` 注册到 `SECTION_VIEWS`，全局页沿用现有菜单项。覆盖标识按值比较（摄像头生效值对全局生效值），单字段恢复把全局值填回表单，保存时由第 3 条的函数变成"不写入"。

通用表单本身没有按字段的覆盖标识（`FieldTemplate` 的 `text-unsaved` 只标记相对已保存值的未保存改动），所以由 section config 的 `showFieldOverrides` 开关启用，`frame_privacy` 打开，其他 section 不受影响。开关打开时，`BaseSection` 在摄像头级、非档案编辑时通过 `formContext.fieldOverride` 暴露 `useConfigOverride` 的 `getFieldOverride`（取全局生效值）与 `resetToGlobal`；`FieldTemplate` 在标签外侧渲染"覆盖全局"标识与"恢复为全局"按钮，与全局生效值相同的字段显示"跟随全局"。标识按表单当前值（未保存时取待保存数据）与全局生效值比较，所以点击恢复后标识立即变为"跟随全局"。对象字段、多 schema 包装、附加属性与数组项不显示标识。恢复只把全局值填回表单，是否写入由第 3 条的函数决定。

理由：两侧都是生效值时，按值比较在保存后与来源一致；来源信息继续由状态接口的 `sources` 提供。

### 5. `kind` 与 `params` 由一个自定义字段渲染

在 `theme/frigateTheme.ts` 注册一个自定义字段，在 `section-configs/frame_privacy.ts` 里通过 `ui:field` 挂在 `params` 上。它从 `GET /frame_privacy` 的 `kinds`（名称、描述、参数的最小值、最大值、默认值、是否整数）渲染种类下拉与参数输入框，通过 `formContext.formData` 与 `formContext.onFormDataChange` 读写整段数据，保证 `kind` 与 `params` 成对写入；切换种类时 `params` 换成新种类的默认值；只提供已注册的种类；文案用 `views/settings` 里已有的 `framePrivacy.kinds.*` 键。

理由：注册表是运行时数据，Schema 无法带枚举或按种类的参数。`formContext.onFormDataChange` 就是表单使用的同一个变更入口，走它才能让待保存数据、脏状态与"保存全部"保持一致。

备选方案：像 detect 的 scene 那样通过 `modifySchemaForSection` 注入枚举（拒绝，按种类的参数及其运行时文案仍需自定义渲染）；两个独立控件各自写兄弟字段（拒绝，RJSF 不提供兄弟字段访问，容易不同步）。

### 6. 保存后需要重启，不发送更新主题

`restartRequired` 列出全部字段。不把 `frame_privacy` 加入 `cameraUpdateTopicMap` 与 `globalCameraDefaultSections`。在 section config 增加一个不发送更新主题的开关，由单页保存与"保存全部"共同遵守：全局级默认会回退到 `config/frame_privacy`，而 `config/set` 只要带更新主题就会替换运行时配置，变换管线却只在启动时构建。

理由：现有自定义页面只发送 `requires_restart: 1`。

### 7. 状态展示作为 section extras

把无法变换路径卡片从 `FramePrivacyView.tsx` 抽成 section extras 组件，注册为 `sectionRenderers.frame_privacy`，在 section config 里用 `ui:after` 引用。组件只在全局页显示无法变换的路径，摄像头页不渲染任何状态内容；按需读取不变的 `GET /frame_privacy`（10 秒刷新）。`FramePrivacyView.tsx` 及其编辑区删除，共享类型移到 `web/src/types/`。

理由：用户后续明确不需要全局页与摄像头页的按摄像头状态卡片，只保留全局页无法变换的路径提示；extras 让提示位于通用表单下方，并复用保存全部的钩子。

### 8. 文案与翻译

字段标题与描述由带类型的 Schema 经 `python3 generate_config_translations.py` 生成到 `web/public/locales/en/config/{global,cameras}.json`（运行前先确认脚本的合并方式，不会丢掉已有条目）。zh-CN 的配置键在 `zh-CN/config/*.json` 里手工补齐。枚举文案用 `enumI18nPrefix` 指向已有的 `framePrivacy.regions` 与 `framePrivacy.fallback` 键。新增键（`menu.cameraFramePrivacy`、自定义字段与状态文案）写入 en 与 zh-CN 的 `views/settings.json`。`npm run lint` 里的枚举本地化检查必须通过。

### 9. 不支持配置档案

`frame_privacy` 不加入 `PROFILE_SECTION_UPDATES`、`PROFILE_ELIGIBLE_SECTIONS`，也不写 `base_config`。

理由：档案切换不会重新执行解析器，已解析的设置会过期。

## Risks / Trade-offs

- [Schema 与解析器常量漂移] → Schema 默认值从同一组常量生成，并加测试与 `default_settings()` 对比；解析器仍是权威，Schema 允许但解析器拒绝的输入会被拒绝并给出原因。
- [`/api/config` 里 `frame_privacy` 的内容从原始值变为生效值] → 键集合不变，前端没有其他读取方；在文档里说明，外部消费者如需原始值应读取配置文件。
- [修改全局种类会让固定了旧种类参数的摄像头整段被拒] → 后端按现有文案拒绝整次保存并恢复文件，界面显示原因，不会部分生效。
- [自定义字段绕过 RJSF 的逐字段变更] → 它走 `formContext.onFormDataChange`，与表单共用 `handleChange`，待保存数据、脏状态与"保存全部"保持一致，并用 E2E 覆盖。
- [整段替换会让等于全局值的字段不再固定] → 这是规格要求的行为，在文档里说明：保存摄像头页后，等于全局值的字段重新跟随全局。
- [空 `config_data` 加 `replace_paths` 会返回 400] → "没有不同字段"的情况改为显式发送 `frame_privacy: ""`。
- [写入 API 会丢弃空对象] → `config/set` 把 `config_data` 展平为叶子键，空的 `params: {}` 或 `surfaces: {}` 不产生任何更新：摄像头级配合 `replace_paths` 等于该键不写入并回退到全局，全局级只剩其余叶子（没有其余叶子时被 400 拒绝）。自定义字段在用户清空参数时回填该种类的默认值，保证表单不会出现空的 `params`。
- ["保存全部"与单页保存行为不一致] → 共用同一个纯函数，并分别测试。
- [状态展示泄露敏感信息] → 状态接口已去除凭据与绝对路径，extras 只渲染该响应，现有测试继续固定这一点。

## Migration Plan

- 不迁移 YAML。现有全局段与摄像头段继续有效；等于全局值的摄像头固定字段在该摄像头页第一次保存后不再固定，重新跟随全局。
- 发布顺序：先后端（带类型的 Schema 与 `/api/config` 的生效值），再前端。旧前端在新后端上仍可工作（它不读取 `/api/config` 的 `frame_privacy`）；新前端在旧后端上会显示空段，不能单独发布。
- 保存后仍需重启，状态接口继续区分已保存与当前生效的设置。
