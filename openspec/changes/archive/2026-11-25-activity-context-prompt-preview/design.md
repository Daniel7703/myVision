# Design

## 上下文

活动上下文的模板正文定义在 `myVision/activity_contexts.py`，运行时由 `resolve_activity_context()` 解析后拼进生成式 AI 提示词。前端只拿到 `ActivityContextEnum` 的 8 个名字，没有正文。要让配置界面展示正文，必须由后端提供一个只读来源。

## 决策

### 1. 后端提供模板目录，前端不复制正文

在 `myVision/activity_contexts.py` 增加：

```python
def activity_context_catalog() -> list[dict[str, object]]:
    ...
```

按 `ACTIVITY_CONTEXTS` 的注册顺序返回 `name`、`title`、`description`、`prompt`、`concerns`。提示词仍然只有一份来源；以后修改模板正文，界面预览自动跟随。

备选方案是在前端生成一份模板文案，或把正文塞进 JSON Schema 的字段描述。前者会产生两份需要同步的正文，后者会让 schema 体积膨胀且同一个字段只能有一段描述，均被否决。

### 2. 新增只读接口而不是扩展 schema

在 `myVision/api/app.py` 的 `/genai/models`、`/genai/roles` 旁边新增：

```
GET /api/genai/activity_contexts
dependencies=[Depends(allow_any_authenticated())]
```

模板内容不含凭据，任何已登录用户可见。接口返回数组而不是对象，便于保留注册顺序供界面展示。新增接口后必须运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，否则 CI 的 `--check` 会失败。

### 3. 预览作为字段渲染器，而不是新字段

`FieldTemplate` 已支持 `ui:after` 渲染器，`review.ts` 也已有 `CameraReviewStatusToggles` 的先例。为 `genai.activity_context` 增加：

```ts
"ui:after": { render: "ActivityContextPreview" },
```

新组件放在 `sectionExtras/`，并在 `sectionRenderers.review` 注册。它通过 `formContext.formData` 读取**当前表单状态**（`BaseSection` 传入的是 `currentFormData`，包含未保存的改动），因此切换下拉立即生效；通过 `useSWR("genai/activity_contexts")` 读取目录，SWR 的默认缓存避免每次切换都请求。

预览是纯展示组件，不调用 `onFormDataChange`，也不写入 `activity_context_prompt`。把模板正文自动填进 `activity_context_prompt` 会让用户在无感知的情况下把模板固化进配置，且此后模板更新不再生效，因此否决。

### 4. 解析顺序与运行时一致

预览的取值优先级必须与 `resolve_activity_context()` 相同：

1. `activity_context_prompt` 非空时，注明自定义提示词覆盖模板正文（运行时优先使用该字段）。
2. 内置模板名命中时，显示目录中的正文与关注事项。
3. 否则查 `activity_context_templates`，显示自定义正文。
4. 都没有时提示名字未定义。

内置名优先于同名自定义模板，这条规则在预览文案中也要能看出来，避免用户以为自定义条目覆盖了内置模板。

### 5. 文案本地化

新增的界面文案放在 `views/settings` 的 `review.activityContextPreview` 下，`en` 与 `zh-CN` 同时补齐。模板正文本身保持英文：它是发送给模型的提示词，翻译会改变模型行为，不在本变更范围内。界面需要明确提示这一点，避免用户误以为预览没本地化。

## 风险与取舍

- 预览较长（模板正文是多段 Markdown）：用可滚动容器与等宽字体展示，不占用表单过多高度。
- 目录接口返回所有模板的完整正文，约数 KB，可接受；SWR 会缓存。
- 未登录时接口返回 401，预览组件静默降级为空，不阻塞表单。
