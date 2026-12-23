# Design: genai-scene-and-polish-resilience

## Context

活动场景目录由 `GET /genai/activity_contexts` 提供，配置界面通过 `useSWR` 读取后，在 `resolveActivityContextPrompt` 中把场景名解析为提示词。当前 `BaseSection` 只读取 `data`，没有区分请求未完成、请求失败和目录为空，`applyActivityContextFill` 因此把“目录还不可用”当成“场景不存在”，触发 `undefinedTemplate` 警告，并且目录到达后不会自动补填。

润色组件 `ActivityPromptTextareaWidget` 在润色成功后保存 `preview`，但预览没有记录对应的源文本；用户在预览出现后继续编辑，Apply 仍会把旧预览写入文本框。`POST /genai/polish` 目前同步调用 chat 客户端，依赖 provider 的 120 秒默认超时，没有路由级等待上限。

## Goals / Non-Goals

**Goals:**

- 活动场景目录加载中、失败、就绪三种状态可区分，失败可重试，目录就绪后自动补填已选场景。
- 润色预览与源文本绑定，文本变化后旧预览不能应用。
- 空白自定义提示词按未设置处理。
- 润色请求有明确等待上限，前端显示超时并允许重试。
- 补充目录 HTTP 测试与命名空间解析测试。

**Non-Goals:**

- 不改变 `/genai/activity_contexts` 或 `/genai/polish` 的请求/响应结构。
- 不改变活动场景模板内容、优先级或 `preferred_language` 存储格式。
- 不引入新的状态管理库或表单框架。

## Decisions

### 1. 用三态目录模型替代 `catalog` 是否存在的判断

`BaseSection` 从 `useSWR` 解构 `data`、`error`、`isLoading` 和 `mutate`，并传入 `resolveActivityContextPrompt`。解析函数返回可区分的结果：

```ts
type ActivityContextResolution =
  | { status: "ok"; prompt: string; concerns: string[] }
  | { status: "catalog-unavailable" }
  | { status: "missing" };
```

`applyActivityContextFill` 只在 `missing` 时返回现有的 `missing` 动作；`catalog-unavailable` 返回新的 `unavailable` 动作，界面显示“目录加载中/不可用”而不是“模板不存在”。目录加载失败时提供重试动作，调用 `mutate()`。

目录从不可用变为可用后，用一个 effect 检查当前 `activity_context`。只有在提示词为空，或提示词仍等于上次自动填充值时，才自动填充，避免覆盖用户手写内容。上次自动填充值用 ref 记录。

### 2. 预览绑定源文本，而不是只在 Apply/Cancel 时清除

组件在润色成功时同时保存 `previewSourceText`。渲染时计算：

```ts
const previewIsStale = preview !== null && previewSourceText !== value;
```

`previewIsStale` 为真时清除预览或显示过期标记，Apply 禁用。发起新的润色时先清空旧预览和 `previewSourceText`，再进入加载态。这样不需要在每次键入时写状态，也不会出现异步响应覆盖新文本的问题。

### 3. 配置校验与运行时解析都按去空白内容判断

`myVision/config/config.py` 的活动上下文校验改为：

```python
custom_prompt = (genai_config.activity_context_prompt or "").strip()
if custom_prompt:
    continue
```

运行时构建提示词时也使用 `strip()` 后的值，保证空白字符串不会进入模型请求。保留用户原始配置值，不在 Pydantic 层改写存储内容。

### 4. 润色路由使用有界等待

将 `genai_polish` 改为 `async def`，通过 `asyncio.to_thread` 调用同步 chat 客户端，并用 `asyncio.wait_for` 设置路由级上限（例如 90 秒）。超时返回 504 和可读消息，避免 HTTP 请求无限等待。provider 自身的 120 秒超时继续作为底层保护；线程即使未被强制终止，也会在 provider 超时后结束，不会阻塞事件循环。

前端收到超时响应后结束加载态，显示 `polishTimeout` 文案并允许重试。迟到的响应通过现有请求序号或组件卸载检查丢弃，不覆盖当前文本。

### 5. 测试策略

- 在 `myVision/test/http_api/` 增加 `GET /genai/activity_contexts` 的认证与响应结构测试，覆盖已登录用户可读、未认证被拒绝。
- 活动场景填充用现有 Playwright 配置页覆盖：延迟目录响应时选择场景不出现 `undefinedTemplate`，目录返回后提示词自动填充。
- 润色超时通过拦截 `/genai/polish` 延迟响应验证加载态、超时提示和重试。
- 将命名空间解析提取为纯函数 `resolvePolishNamespace(options)`，用 Node 脚本或现有检查脚本断言默认值和覆盖值。完整渲染仍由设置页用例覆盖。

## Risks / Trade-offs

- **自动补填覆盖用户输入**：用“提示词为空或仍等于上次自动填充值”作为条件，用户一旦手写就不再覆盖。
- **目录请求长期失败**：界面保留重试入口，不阻塞其他配置项；用户仍可手写提示词。
- **路由超时后线程仍在运行**：`asyncio.wait_for` 只能停止等待，不能强杀线程；provider 超时会兜底。对管理员请求而言，用户侧等待已受控。
- **预览失效策略**：选择禁用 Apply 而不是自动重新润色，避免在用户键入过程中反复调用模型。

## Migration Plan

无数据迁移。配置字段和 API 结构不变，行为随版本发布生效。若需要回滚，恢复前端目录状态判断和同步润色路由即可，已保存配置不受影响。

## Open Questions

无。
