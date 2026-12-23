# Tasks

## 1. 后端模板目录

- [x] 1.1 在 `myVision/activity_contexts.py` 新增 `activity_context_catalog()`，按注册顺序返回每个模板的 `name`、`title`、`description`、`prompt`、`concerns`，并加入 `__all__`；验证：`.venv/bin/python -c "from myVision.activity_contexts import activity_context_catalog as c; print([x['name'] for x in c()])"` 输出 8 个模板名且顺序与 `ACTIVITY_CONTEXTS` 一致
- [x] 1.2 在 `myVision/api/app.py` 新增 `GET /genai/activity_contexts`，依赖 `allow_any_authenticated()`，返回 `activity_context_catalog()`，并写 summary / description；验证：重启后带 cookie 请求 `GET http://127.0.0.1:8971/api/genai/activity_contexts` 返回 200 和 8 个条目
- [x] 1.3 在 `myVision/test/test_activity_contexts.py` 增加目录测试：条目数等于 `ACTIVITY_CONTEXTS`，字段齐全，正文非空，关注事项为字符串列表；验证：`.venv/bin/python -m unittest myVision.test.test_activity_contexts` 通过
- [x] 1.4 运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，再运行 `python3 generate_api_auth_spec.py --check`；验证：`--check` 退出码为 0

## 2. 前端预览

- [x] 2.1 新增 `web/src/components/config-form/sectionExtras/ActivityContextPreview.tsx`：用 `useSWR("genai/activity_contexts")` 取目录，从 `formContext.formData.genai` 读取当前 `activity_context`、`activity_context_templates` 与 `activity_context_prompt`，按运行时优先级渲染名称、正文、默认关注事项、覆盖提示与未定义提示；组件只读，不写入表单
- [x] 2.2 在 `web/src/components/config-form/sectionExtras/registry.ts` 的 `review` 下注册 `ActivityContextPreview`
- [x] 2.3 在 `web/src/components/config-form/section-configs/review.ts` 为 `genai.activity_context` 增加 `"ui:after": { render: "ActivityContextPreview" }`
- [x] 2.4 在 `web/public/locales/en/views/settings.json` 与 `web/public/locales/zh-CN/views/settings.json` 的 `review` 下新增 `activityContextPreview` 文案（标题、正文说明、默认关注事项、覆盖提示、未定义提示、仅英文说明）；验证：`python3 -c "import json;print(json.load(open('web/public/locales/zh-CN/views/settings.json'))['review']['activityContextPreview'])"` 输出中文
- [x] 2.5 更新 `docs/docs/configuration/genai/review_summaries.md`，说明选择模板后可在配置界面查看模板正文与默认关注事项，正文为英文提示词
- [x] 2.6 运行 `cd web && npm run i18n:extract:ci`，确认新增文案已进入抽取结果

## 3. 验证

- [x] 3.1 `cd web && npx tsc --noEmit` 通过
- [x] 3.2 `cd web && npm run lint` 通过
- [x] 3.3 `cd web && npm run build` 成功
- [x] 3.4 在运行实例上实测：全局与相机级选中 `indoor_office` 时预览显示室内办公模板正文；切换到 `subway_station` 立即更新；选择自定义模板名时显示自定义正文；填写 `activity_context_prompt` 时显示覆盖说明；保存后配置值不变且预览保持
- [x] 3.5 运行 `openspec validate activity-context-prompt-preview --strict`，零警告

## 验证记录（2026-11-25）

- `GET /api/genai/activity_contexts` 实测返回 8 个模板，顺序与 `ACTIVITY_CONTEXTS` 一致，字段为 `name/title/description/prompt/concerns`
- 全局配置与相机级配置中，`indoor_office` 显示英文正文与 3 条默认关注事项；切换到 `subway_station` 预览立即更新
- 在 `activity_context_templates` 中输入未保存的 `lobby` 后，下拉立即出现该选项；选中后预览显示自定义正文
- 填写 `activity_context_prompt` 后出现覆盖说明，预览仍显示模板正文（与该提示的优先级一致）
- 刷新放弃未保存改动后，预览回到 `indoor_office`，保存按钮为 disabled
- `npx tsc --noEmit`、`npm run lint`、`npm run build`、`npm run i18n:extract:ci`、`openspec validate --strict` 均通过
- `.venv/bin/python -m unittest myVision.test.test_activity_contexts` 通过（13 tests）
- `python3 generate_api_auth_spec.py --check` 通过
