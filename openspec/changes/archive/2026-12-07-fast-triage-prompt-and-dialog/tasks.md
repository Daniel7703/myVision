# Tasks

## 1. 后端危险行为 schema 与提示词

- [x] 1.1 在 `myVision/genai/prompts.py` 把内置快速研判提示词改为危险行为或现象识别模板，增加模块级模板常量和变量目录，提供模板与变量说明的只读访问函数；模板必须说明仅报告危险行为或现象、正常活动不报告、示例非穷尽（翻越围栏、逃票、打架、摔倒、人群聚集骚乱、着火、爆炸等）、标题清晰直接、禁止模糊前缀、无危险行为时返回空列表；运行 `python3 -u -m unittest myVision.test.test_genai_prompts` 通过。
- [x] 1.2 为 `build_fast_behavior_triage_prompt` 增加自定义模板参数，使用 `string.Template.safe_substitute` 替换 `$camera`、`$review_start`、`$zones`、`$people_tracked`、`$frame_times` 和 `$preferred_language`；新增测试覆盖自定义模板完整替换、空值回退、未知变量保留、首选语言句子、危险行为或现象范围、正常活动排除和清晰标题规则；运行 `python3 -u -m unittest myVision.test.test_genai_prompts` 通过。
- [x] 1.3 在 `FastTriageConfig` 增加可选 `prompt` 字段，验证器去除首尾空白、把空白值归一化为 `None`，并限制 20000 字符；新增配置校验测试覆盖默认空值、正常保存、空白归一化和超长拒绝，运行 `python3 -u -m unittest myVision.test.test_fast_triage_config` 通过。
- [x] 1.4 在 `myVision/genai/types.py` 把 `FastTriageOutput` 改为 `title`、危险行为或现象 `behaviors` 列表和 `summary`，把 `FastBehaviorFinding` 改为 `title`、`confidence`、`evidence`，保持 `extra="forbid"`、标题和行为数量上限、置信度范围；新增测试覆盖合法新结果、空行为列表、缺少标题、超长标题、超长依据、置信度越界和多余字段拒绝，运行 `python3 -u -m unittest myVision.test.test_fast_triage_models` 通过。
- [x] 1.5 在 `generate_fast_behavior_triage` 增加 `prompt_template` 参数，并由 `review_descriptions.py` 的 `_run_fast_triage` 传入当前相机 `fast_config.prompt`；更新处理器把 `title` 和危险行为或现象 `behaviors` 列表写入结果，按列表是否非空计算 `needs_review`，调试保存写入变量替换后的实际提示词；新增或更新测试覆盖每次尝试读取最新配置、请求使用自定义模板、标题和列表存储、空列表或仅正常活动不触发复核，运行 `python3 -u -m unittest myVision.test.test_fast_triage_processor myVision.test.test_fast_triage_storage` 通过。
- [x] 1.6 更新 `myVision/comms/webpush.py` 的快速研判通知标题，优先使用 `fast_triage.title`，缺少时回退到摘要、首个行为标题或中性标题，移除固定四字段名称映射；更新 `myVision/test/test_fast_triage_webpush.py` 覆盖标题、多个危险行为或现象、正常活动空列表不发送通知、历史结果回退、通知条件和去重，运行该测试通过。
- [x] 1.7 更新 `docs/docs/configuration/genai/review_summaries.md` 的快速研判说明，包含危险行为或现象范围（翻越围栏、逃票、打架、摔倒、人群聚集骚乱、着火、爆炸等非穷尽示例）、正常活动不报告且不产生警报、清晰标题规则、`prompt` 字段、完整替换语义、空值回退、变量列表、未知变量行为、只影响后续尝试和视频顶部标题；核对配置示例与 Pydantic 字段一致。

## 2. 内置提示词接口

- [x] 2.1 在 `myVision/api/app.py` 增加只读 `GET /genai/fast_triage_prompt`，返回危险行为或现象内置模板和变量说明，认证方式与 `/genai/activity_contexts` 一致；新增 `myVision/test/http_api/test_genai_fast_triage_prompt.py` 覆盖已认证响应、未认证拒绝、模板与后端常量一致、模板包含危险行为或现象范围、正常活动排除和清晰标题规则且不含运行时数据；运行该测试文件通过。
- [x] 2.2 运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，再运行 `python3 generate_api_auth_spec.py --check` 确认无差异。

## 3. 配置界面

- [x] 3.1 新增 `FastTriagePromptWidget` 并在 `frigateTheme.ts` 注册为 `fastTriagePromptTextarea`，在 `review.ts` 增加 `genai.fast_triage.prompt` 的字段顺序和 uiSchema；widget 展示内置模板、变量说明、加载/失败/重试、完整替换提示（含危险行为范围和正常活动排除提醒）、字符计数、以内置模板为起点和清空恢复内置；运行 `npx tsc --noEmit` 与目标文件 eslint 通过。
- [x] 3.2 在 `web/public/locales/en` 和 `web/public/locales/zh-CN` 的 `views/settings` 增加提示词展示、编辑、起点、清空、完整替换警告、危险行为或现象范围、正常活动排除、变量、加载失败和长度校验文案，并运行 `npm run i18n:extract`；运行 `npm run i18n:check-languages` 通过。
- [x] 3.3 运行 `python3 generate_config_translations.py` 生成 `prompt` 字段标题和描述，确认 `web/public/locales/en/config` 与 `zh-CN/config` 对应文件已更新，且没有手工编辑生成文件。
- [x] 3.4 扩展 `web/e2e/specs/settings/fast-triage-config.spec.ts`，覆盖默认展示危险行为或现象内置提示词与正常活动排除说明、以内置模板为起点、保存自定义提示词、完整替换提示、清空恢复内置、超长校验和模板接口失败重试；运行 `npm run e2e:build` 后执行该 spec 的 desktop 与 mobile 项目通过。

## 4. 弹窗排版与视频顶部标题

- [x] 4.1 新增共享 `AnalysisField` 标签/值组件，在 `GenAISummaryDialog` 和 `FastTriageDialog` 中使用；快速研判弹窗移除自定义标题行、彩色横幅和行为卡片，改为展示状态、总体标题、摘要、危险行为或现象列表、依据、失败说明、范围提示和帧信息，保留 `data-testid="fast-triage-dialog"` 并增加稳定行为行 test id；运行 `npx tsc --noEmit` 和目标文件 eslint 通过。
- [x] 4.2 新增 `normalizeFastTriageResult`，兼容新的危险行为或现象列表和旧四字段结果，提供标题回退和本地化行为标题；更新 `web/src/types/review.ts` 支持新字段和旧字段；为归一化函数补充单元测试或类型覆盖，运行 `npx tsc --noEmit` 通过。
- [x] 4.3 新增 `FastTriageSummaryChip` 并接入 `RecordingView` 的桌面/平板主画面和移动时间线两处视频顶部，复用完整摘要标题的定位、尺寸、圆角和配色；完整摘要标题存在时不渲染，失败状态不渲染，正常活动或 `needs_review` 为假时不渲染，点击打开快速研判弹窗，增加 `data-testid="fast-triage-video-title"`；运行 `npx tsc --noEmit` 和目标文件 eslint 通过。
- [x] 4.4 更新 `views/review` 的中英文案，补充状态、总体标题、摘要、危险行为或现象标题、未观察到危险行为或现象和完整替换说明，移除不再使用的横幅、固定四类行为标签和模糊标题文案；运行 `npm run i18n:extract:ci` 确认语言文件与源码同步。
- [x] 4.5 更新 `web/e2e/specs/fast-triage.spec.ts`，改用危险行为或现象列表断言桌面和移动弹窗的标签/值排版、成功、空危险行为及失败状态、打开关闭不改变 Review 数量；新增 `web/e2e/specs/fast-triage-video-title.spec.ts` 覆盖视频顶部标题、完整摘要优先、失败不展示、正常行为不展示和点击打开弹窗；运行 `npm run e2e:build` 后执行这两个 spec 的 desktop 与 mobile 项目通过。

## 5. 集成验证

- [x] 5.1 运行后端目标测试：`python3 -u -m unittest myVision.test.test_genai_prompts myVision.test.test_fast_triage_config myVision.test.test_fast_triage_models myVision.test.test_fast_triage_client myVision.test.test_fast_triage_processor myVision.test.test_fast_triage_storage myVision.test.test_fast_triage_webpush myVision.test.http_api.test_genai_fast_triage_prompt`，确认全部通过。
- [x] 5.2 在 `web/` 运行 `npm run build`、`npm run lint`、`npx tsc --noEmit`，并运行 `npm run i18n:extract:ci` 与 `python3 generate_api_auth_spec.py --check`，确认全部通过。
- [x] 5.3 运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/fast-triage-config.spec.ts e2e/specs/fast-triage.spec.ts e2e/specs/fast-triage-video-title.spec.ts`，确认桌面和移动项目全部通过。

## Workflow follow-up

- 归档时更新主规格 `genai-behavior-fast-triage` 的 Purpose，使其描述危险行为或现象识别、正常行为不产生警报、清晰标题和视频顶部标题，并确认 `逃票行为覆盖` 与旧兼容要求的移除已同步。
