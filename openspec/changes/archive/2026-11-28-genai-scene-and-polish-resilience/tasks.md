# Tasks: genai-scene-and-polish-resilience

## 1. 活动场景目录状态

- [x] 1.1 在 `section-special-cases.ts` 中把场景解析结果扩展为 `ok`、`catalog-unavailable`、`missing` 三态，目录未就绪时不再返回 `missing`
- [x] 1.2 `BaseSection.tsx` 的目录 `useSWR` 解构 `error`、`isLoading` 和 `mutate`，加载中显示加载提示，失败时显示可重试错误
- [x] 1.3 目录就绪后自动补填当前已选场景，仅当提示词为空或仍等于上次自动填充值时写入，避免覆盖用户输入
- [x] 1.4 保留真正不存在的场景的 `undefinedTemplate` 警告，并确认目录失败时不会触发该警告

## 2. 润色预览一致性

- [x] 2.1 在 `ActivityPromptTextareaWidget` 中记录 `previewSourceText`，并在发起新润色时清空旧预览
- [x] 2.2 根据 `previewSourceText` 与当前 `value` 计算预览是否过期，过期时禁用 Apply 并显示过期提示
- [x] 2.3 确认 Apply 只在预览与当前文本一致时写入，迟到响应不会覆盖用户新输入

## 3. 空白提示词校验

- [x] 3.1 `myVision/config/config.py` 使用去除首尾空白后的内容判断 `activity_context_prompt` 是否为空
- [x] 3.2 运行时构建活动场景提示词时同样忽略纯空白值，并补充配置校验测试

## 4. 润色请求超时

- [x] 4.1 将 `genai_polish` 改为 `async def`，用 `asyncio.to_thread` 调用 chat 客户端，并用 `asyncio.wait_for` 设置约 90 秒上限
- [x] 4.2 超时返回 504 和可读错误，保持现有 400/502 错误结构不变
- [x] 4.3 前端识别超时响应，结束加载态，显示超时文案并允许重试

## 5. 文案、测试与验证

- [x] 5.1 在 `views/settings` 中英文案中补充目录加载失败、预览过期和润色超时文案
- [x] 5.2 在 `myVision/test/http_api/` 增加 `GET /genai/activity_contexts` 的认证与响应结构测试
- [x] 5.3 增加 Playwright 覆盖：延迟目录响应时选择内置场景不误报，目录返回后提示词自动填充
- [x] 5.4 增加 Playwright 覆盖：`/genai/polish` 挂起后超时提示出现，重试可以成功
- [x] 5.5 将命名空间解析提取为可测试的纯函数，并断言默认 `views/settings` 与覆盖值
- [x] 5.6 运行 `npx tsc --noEmit`、`npm run lint`、`npm run i18n:extract:ci`、后端相关单元测试与 `openspec validate genai-scene-and-polish-resilience --strict`
