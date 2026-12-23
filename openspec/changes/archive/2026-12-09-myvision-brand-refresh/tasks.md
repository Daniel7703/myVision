# Tasks

## 1. 语言资源与静态入口

- [x] 1.1 编写一次性脚本遍历 `web/public/locales/**/*.json`，只替换字符串值中的 `Frigate+`、`Frigate Plus` 与独立 `Frigate`，先以 dry-run 输出待修改文件数和替换次数；应用后运行 `rg -n "Frigate" web/public/locales` 确认无旧品牌，并运行 `npm run i18n:extract:ci` 与 `npm run i18n:check-languages` 确认键集合和语言结构未变。
- [x] 1.2 更新 `web/index.html`、`web/login.html`、`web/public/phone-camera.html` 与 `web/public/phone-camera.js` 的标题和用户可见品牌文案，手机摄像头标题使用 `myVision Phone Camera`；验证：`rg -n "Frigate" web/index.html web/login.html web/public/phone-camera.html web/public/phone-camera.js` 无结果，并在 `web/e2e/specs/phone-camera.spec.ts` 增加页签标题与可见品牌断言后运行该 spec 通过。
- [x] 1.3 新增 `web/scripts/check-branding.mjs`，解析全部语言 JSON 的字符串值并扫描静态入口文件，发现旧品牌时以非零状态退出；在 `web/package.json` 增加 `branding:check` 并接入 `lint`。验证：`npm run branding:check` 通过，`npm run lint` 通过。

## 2. 页面标题、界面与后端文案

- [x] 2.1 清理 `web/src` 中硬编码的用户可见品牌文案，至少覆盖 `ErrorBoundaries.tsx` 的崩溃报告标题、`GeneralSettings.tsx` 的 GitHub 辅助标签、`LogInfoDialog.tsx` 的存储清理标题与 `BaseSection.tsx` 的保存重启提示；随后审计 `web/src` 的字符串字面量与 JSX 文本，区分并保留 `FrigateConfig`、`FrigateApp` 等内部标识。验证：上述文件的 `rg -n "Frigate"` 只剩内部标识或零结果，并将已清理组件加入品牌审计白名单后 `npm run branding:check` 通过。
- [x] 2.2 新增 `web/e2e/specs/branding.spec.ts`，断言实时页页签包含 `Live - myVision`、设置页页签为 `Settings - myVision`，并断言侧边栏渲染 `data-testid="brand-logo"` 的新图标；验证：`npx playwright test --config e2e/playwright.config.ts e2e/specs/branding.spec.ts` 在 desktop 与 mobile 项目通过。
- [x] 2.3 更新 `myVision/api/classification.py`、`myVision/api/local_video.py`、`myVision/api/plus_util.py` 与 `myVision/comms/webpush.py` 中返回给界面的品牌文案，`Frigate+` 改为 `myVision+`，日志、注释与内部异常文本保持不变；验证：`rg -n "Restart Frigate|from Frigate|Frigate\\+ is rate" myVision/api myVision/comms` 无结果，并运行 `.venv/bin/python3 -u -m unittest myVision.test.test_local_video myVision.test.http_api.test_http_local_video myVision.test.test_plus myVision.test.http_api.test_http_plus myVision.test.http_api.test_http_classification_traversal` 通过。
- [x] 2.4 修改 `myVision/config/**/*.py` 中会展示在配置编辑器的 `title` 与 `description`，只替换用户可见品牌；运行 `.venv/bin/python3 generate_config_translations.py` 重新生成英文配置翻译，手工同步 `web/public/locales/zh-CN/config/`。验证：`rg -n "Frigate" web/public/locales/en/config web/public/locales/zh-CN/config` 无结果，生成后 diff 只包含预期的品牌与文案变化，并运行 `.venv/bin/python3 -u -m unittest myVision.test.test_config` 通过。

## 3. 品牌图标

- [x] 3.1 替换 `web/src/components/Logo.tsx` 的内联 SVG 为“镜头之眼 + 循环动势”图形，保持组件签名、`className` 合并与 `currentColor` 行为，添加稳定的 `data-testid="brand-logo"`；验证：`npm run build` 通过，组件在侧边栏 32px、欢迎页 64px 下无裁切或变形。
- [x] 3.2 检查全部 Logo 使用点，包括侧边栏、登录页、设置向导欢迎与完成页、设置页、系统页及空状态，确认新图形在明暗主题下均清晰且不再出现鸟形轮廓；验证：逐点截图或浏览器检查 32px 与 64px 尺寸，记录无布局回归。
- [x] 3.3 扩展 `web/e2e/specs/branding.spec.ts`，断言登录页或设置向导等大尺寸品牌位置同样渲染新图标，并确认页面不存在旧鸟形 SVG 路径；验证：`npx playwright test --config e2e/playwright.config.ts e2e/specs/branding.spec.ts` 通过。

## 4. 集成验证

- [x] 4.1 运行 `npm run branding:check`，并用定向 `rg` 复核语言资源、静态入口、已清理组件、后端可见消息和配置翻译中的旧品牌；验证：除明确保留的 URL、内部标识、日志与注释外，无用户可见 `Frigate` 或 `Frigate+` 残留。
- [x] 4.2 在 `web/` 下运行 `npm run lint` 与 `npm run build`，并运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/branding.spec.ts e2e/specs/phone-camera.spec.ts e2e/specs/system-health.spec.ts e2e/specs/command-menu.spec.ts`；验证：全部通过，旧品牌断言已同步更新。
- [x] 4.3 运行后端静态与兼容检查：`uvx ruff format --check myVision/`、`uvx ruff check myVision/`、`.venv/bin/python3 -u -m mypy --config-file myVision/mypy.ini myVision`、`.venv/bin/python3 generate_api_auth_spec.py --check`；验证：全部通过，且 `git diff` 未出现 API 路径、配置键、MQTT 主题、Docker 或服务名改动。
- [x] 4.4 在构建后的预览或现有运行环境中做人工验收：检查初始页签、实时页、设置页、登录页与手机摄像头页标题；切换 en、zh-CN 与一种非拉丁语言抽查主要界面；检查侧边栏与欢迎页新图标、配置编辑器说明、myVision+ 页面和 Web Push 测试通知；验证：均显示 myVision 或 myVision+，无可见旧品牌，原有配置、主题与语言偏好保持有效。

## Workflow follow-up

- 完成实现与验证后先提交变更评审，再按项目流程归档 `myvision-brand-refresh`。
- 未得到用户明确要求前，不提交、不推送。
