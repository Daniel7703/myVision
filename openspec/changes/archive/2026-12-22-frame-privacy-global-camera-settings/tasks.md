# Tasks

## 1. 后端带类型的 Schema 与生成文件

- [x] 1.1 在 `myVision/config/frame_privacy.py` 新增只用于生成 Schema 的带类型模型，并在 `FramePrivacyConfig` 上实现 `__get_pydantic_json_schema__` 返回该 Schema：默认值与范围取自解析器使用的同一组常量，`kind` 为不带枚举的字符串，`params` 为数字对象，`surfaces` 与 `regions` 不允许额外键。验证：`FrigateConfig.model_json_schema()` 的 `$defs.FramePrivacyConfig` 含类型、范围与默认值，全局与摄像头两处引用都能解析到它，且 `python3 -u -m unittest myVision.test.test_frame_privacy_config` 全部通过（加载模型与错误文案不变）。
- [x] 1.2 在 `myVision/test/test_frame_privacy_config.py` 增加测试：Schema 默认值与 `default_settings()` 一致；加载模型仍然宽松，未知字段与越界取值仍由解析器按现有文案拒绝。验证：新增测试与原有测试全部通过。
- [x] 1.3 重新生成受 Schema 影响的生成文件：`PYTHONPATH=. python3 web/e2e/fixtures/mock-data/generate-mock-data.py` 与 `python3 generate_config_translations.py`（运行前先确认翻译脚本的合并方式不会丢掉已有条目）。验证：`git diff` 显示 `config-schema.json` 的变化只涉及 `FramePrivacyConfig`，`web/public/locales/en/config/{global,cameras}.json` 只有新增的 `frame_privacy.*` 键，没有删除或改写已有键。

## 2. 后端 `/api/config` 生效值与保存语义

- [x] 2.1 在 `FramePrivacySettings` 上新增输出配置字典的方法（与 `to_status_dict()` 相同的键，但不含 `sources`），并在 `myVision/test/test_frame_privacy_config.py` 增加测试。验证：新增测试通过，输出包含 `enabled`、`kind`、`params`、四个 `surfaces`、`extend_to_recording`、`extend_to_detection`、`max_fps` 与 `regions`，且不含 `sources`。
- [x] 2.2 在 `myVision/api/app.py` 的 `GET /config` 中把全局与每个摄像头的 `frame_privacy` 替换为解析后的生效值（全局用 `resolve_frame_privacy(None, None, global_raw)`，摄像头用 `camera.get_frame_privacy()`），替换逻辑抽成可复用函数，并在 `myVision/test/http_api/` 增加测试。验证：新测试断言未配置时返回内置默认、摄像头 `params` 与 `surfaces` 整体替换全局；`myVision/test/http_api/test_http_frame_privacy.py` 全部通过（状态接口路径与结构不变）；`python3 generate_api_auth_spec.py --check` 通过。
- [x] 2.3 在 `myVision/test/http_api/test_http_config_set.py` 增加保存语义测试：`replace_paths: ["cameras.<name>.frame_privacy"]` 加 `config_data` 只重建提交的字段；摄像头路径上的 `frame_privacy: ""` 删除整段；整体替换字段保存后的生效值与保存前一致；越界取值、未知字段与不支持的参数组合返回 400 且 YAML 被恢复。验证：新增测试通过，且 `myVision/test/test_frame_privacy_config.py` 与 `myVision/test/http_api/test_http_frame_privacy.py` 仍全部通过。
- [x] 2.4 让 `web/e2e/fixtures/mock-data/generate-mock-data.py` 的 `generate_config()` 调用 2.2 的同一个函数，并重新生成 `config-snapshot.json`。验证：夹具中全局与各摄像头的 `frame_privacy` 为生效值且不含 `sources`，`web/e2e/fixtures/mock-data/config.ts` 的 `configFactory` 仍可覆盖该段。

## 3. 前端 section 配置、页面注册与文案

- [x] 3.1 新增 `web/src/components/config-form/section-configs/frame_privacy.ts` 并在 `sectionConfigs.ts` 注册：字段顺序、`restartRequired` 覆盖全部字段、区域枚举的 `enumI18nPrefix` 指向已有的 `framePrivacy.regions` 与 `framePrivacy.fallback`、文档链接。验证：`cd web && npx tsc --noEmit` 与 `npm run lint` 通过。
- [x] 3.2 注册两个页面：把 `frame_privacy` 加入 `OVERRIDABLE_SECTIONS`、`sectionPages.ts` 的两张映射、`CAMERA_SECTION_MAPPING`、`GLOBAL_SECTION_MAPPING`、`CAMERA_SELECT_BUTTON_PAGES` 与 `settingsViewGroups` 的摄像头分组，用 `createSectionPage("frame_privacy", level)` 把全局与摄像头两个页面注册到 `SECTION_VIEWS`（全局沿用现有菜单项，摄像头新增 `menu.cameraFramePrivacy`）；不加入 `PROFILE_ELIGIBLE_SECTIONS`、`cameraUpdateTopicMap` 与 `globalCameraDefaultSections`。验证：新增 `web/e2e/specs/settings/frame-privacy-settings.spec.ts` 断言两个菜单入口可见、摄像头页显示生效值、被覆盖字段带覆盖标识、全局页标出覆盖的摄像头，且 `npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/frame-privacy-settings.spec.ts` 通过。
- [x] 3.3 补齐文案：在 `web/public/locales/zh-CN/config/{global,cameras}.json` 手工补上 `frame_privacy.*` 键，在 en 与 zh-CN 的 `views/settings.json` 增加 `menu.cameraFramePrivacy` 等新键。验证：`npm run i18n:check-enums`、`npm run i18n:check-languages` 与 `npm run lint` 通过。
- [x] 3.4 新增按字段的覆盖标识与单字段恢复，由 section config 的 `showFieldOverrides` 显式开启（只有 `frame_privacy` 开启，其他 section 不受影响）：`BaseSection` 在摄像头级、非档案编辑时通过 `formContext.fieldOverride` 暴露 `useConfigOverride` 的 `getFieldOverride` 与 `resetToGlobal`，`FieldTemplate` 在标签外侧渲染"覆盖全局"标识与"恢复为全局"按钮，与全局生效值相同的字段显示"跟随全局"。验证：`cd web && npx tsc --noEmit` 与 `npm run lint` 通过，且 3.2 的 E2E 断言被覆盖字段带覆盖标识、其余字段显示为未覆盖。

## 4. 前端保存转换：只写入与全局生效值不同的字段

- [x] 4.1 实现计算写入字段的纯函数（建议放在 `web/src/utils/`）：以全局生效值为基准，标量、数组与 `regions` 各叶子逐项比较，`params` 与 `surfaces` 任一项不同就写入完整对象，没有任何字段不同时返回"删除整段"的标记；在 `web/e2e/unit/frame-privacy-overrides.test.ts` 用 node:test 覆盖这些情形。验证：`cd web && node --experimental-strip-types --test e2e/unit/frame-privacy-overrides.test.ts` 通过。
- [x] 4.2 把该函数接入 `BaseSection` 的单页保存与"保存全部"：摄像头级带 `replace_paths: ["cameras.<name>.frame_privacy"]`，无差异时发送摄像头路径上的 `frame_privacy: ""` 并绕过"没有差异就不发请求"的提前返回，全局级不带 `replace_paths`；同时加入"不发送更新主题"的开关并让两条保存路径都遵守，请求固定 `requires_restart: 1`。验证：`npx tsc --noEmit` 通过、4.1 的单元测试仍通过，且保存请求不含 `update_topic`（由 4.3 断言）。
- [x] 4.3 新增 `web/e2e/specs/settings/frame-privacy-save.spec.ts`，拦截 `PUT config/set` 断言请求体：只改一个字段时 `config_data` 只含该字段且带 `replace_paths`；改动 `surfaces` 某一项时写入完整对象；把字段恢复为全局默认后该字段不出现在 `config_data`；全部恢复时发送 `frame_privacy: ""`；被拒绝的输入显示错误且不发出部分写入。验证：`npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/frame-privacy-save.spec.ts` 通过。

## 5. 变换种类与参数自定义字段

- [x] 5.1 实现自定义字段并注册到 `web/src/components/config-form/theme/frigateTheme.ts`，在 section config 里用 `ui:field` 挂到 `params`：从 `GET /frame_privacy` 的 `kinds` 渲染种类下拉与参数输入框，只提供已注册的种类，切换种类时把 `params` 换成新种类的默认值，通过 `formContext.formData` 与 `formContext.onFormDataChange` 成对读写 `kind` 与 `params`。验证：`cd web && npx tsc --noEmit` 与 `npm run lint` 通过，行为由 5.2 的 E2E 覆盖。
- [x] 5.2 新增 `GET /api/frame_privacy` 的 E2E 夹具（`kinds`、一个摄像头的状态、无法变换的路径）与 `web/e2e/specs/settings/frame-privacy-kinds.spec.ts`：断言可选项与注册表一致、未注册种类不出现、切换种类后参数项更新且提交数据不含旧种类的参数、`kind` 与 `params` 成对进入待保存数据并可被"保存全部"使用。验证：`npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/frame-privacy-kinds.spec.ts` 通过。
- [x] 5.3 补齐该字段的 en 与 zh-CN 文案（复用 `views/settings.json` 里已有的 `framePrivacy.kinds.*`，缺失键补齐）。验证：`npm run i18n:check-enums`、`npm run i18n:check-languages` 与 `npm run lint` 通过。

## 6. 状态展示与旧页面移除

- [x] 6.1 把 `FramePrivacyView.tsx` 的状态卡片与无法变换路径卡片抽成 `web/src/components/config-form/sectionExtras/` 组件，注册为 `sectionRenderers.frame_privacy`，在 section config 里用 `ui:after` 引用，并按 `formContext.level` 分流：全局页仅显示无法变换的路径，摄像头页不显示任何状态卡片；按后续反馈移除所有按摄像头状态卡片；共享类型移到 `web/src/types/`。验证：`cd web && npx tsc --noEmit` 与 `npm run lint` 通过。
- [x] 6.2 更新 `web/e2e/specs/settings/frame-privacy-status.spec.ts`：全局页只显示无法变换的路径且不显示摄像头卡片，摄像头页不显示状态卡片与重启状态。验证：`npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/frame-privacy-status.spec.ts` 通过。
- [x] 6.3 删除 `web/src/views/settings/FramePrivacyView.tsx` 及其编辑表单、专用保存路径与旧注册。验证：`grep -rn "FramePrivacyView" web/src` 无结果，`npx tsc --noEmit` 与 `npm run lint` 通过。

## 7. 文档

- [x] 7.1 更新 `docs/docs/configuration/frame_privacy.md`：全局页与摄像头页的入口与操作、生效值与覆盖标识、只保存改动字段、等于全局值的字段在保存后重新跟随全局、整体替换字段写入完整对象、保存后需要重启、`/api/config` 的 `frame_privacy` 现在是生效值、不支持配置档案。验证：文档描述与 `specs/frame-privacy-transform/spec.md` 和 `design.md` 一致，且 `cd docs && npm run build` 通过。

## 8. 集成检查

- [x] 8.1 后端全量检查：`python3 -u -m myVision.test`、`ruff format --check myVision/`、`ruff check myVision/`、`python3 -u -m mypy --config-file myVision/mypy.ini myVision`、`python3 generate_api_auth_spec.py --check`。验证：全部通过且没有新增告警。
- [x] 8.2 前端全量检查：`cd web && npx tsc --noEmit`、`npm run lint`、`node --experimental-strip-types --test e2e/unit/*.test.ts`、`npm run e2e:build && npm run e2e`。验证：全部通过。
- [x] 8.3 在 `frigate-dev` 上做只读手动回归：重启允许重启的服务后打开全局与摄像头两个画面隐私页，确认表单显示生效值、覆盖标识正确，全局页只显示无法变换路径，摄像头页不显示状态卡片，保存按钮给出重启提示（不修改 `config/config.yml`，保存路径由 2.3、4.3 与 5.2 的自动化测试覆盖）。验证：两个页面可正常打开且浏览器控制台没有错误。

## Workflow follow-up

- 评审通过后运行 `openspec archive frame-privacy-global-camera-settings`，把 delta 同步到 `openspec/specs/frame-privacy-transform/spec.md`。
- 归档后运行 `openspec validate --specs --strict` 确认主 spec 有效。
