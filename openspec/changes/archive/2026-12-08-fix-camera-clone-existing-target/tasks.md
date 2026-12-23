# Tasks

## 1. 后端批量写入幂等与错误路径

- [x] 1.1 在 `myVision/util/builtin.py` 增加非修改性的 `_yaml_path_exists`，支持普通键和 `(key, index)` 数组下标，缺失父级、类型不匹配或越界时返回 false；验证方式：在 Python 交互环境中对字典、列表和 `CommentedMap` 各构造一个存在/缺失路径，确认函数不修改输入。
- [x] 1.2 修改 `update_yaml` 的删除分支：`new_value == ""` 时先检查路径是否存在，缺失则原样返回 `data`，存在时保留现有 `del` 和 `clear_orphaned_comments` 行为；验证方式：运行 `python3 -u -m unittest myVision.test.test_update_yaml`，确认现有删除、注释和列表用例全部通过。
- [x] 1.3 修改 `update_yaml_file_bulk`：删除更新缺失时跳过，记录本批是否有实际变更，仅在存在实际变更时于循环结束后一次性写盘；验证方式：运行 `python3 -u -m unittest myVision.test.test_update_yaml`，并确认仅包含缺失删除的调用不会改写测试临时文件。
- [x] 1.4 在 `myVision/util/builtin.py` 定义 `ConfigUpdateError`（携带原始路径字符串和原因），在 `update_yaml_file_bulk` 的逐项更新处捕获异常并重新抛出；验证方式：运行新增的 `ConfigUpdateError` 单元测试，断言异常消息包含路径且不包含配置值。
- [x] 1.5 修改 `myVision/api/config_write.py` 的 `apply_config_set`，在通用 `except Exception` 之前捕获 `ConfigUpdateError`，记录路径和原因并返回 400 `{"success": false, "message": "Error updating config at <path>: <reason>"}`；空更新仍返回 400 `No configuration data provided`，其他异常仍返回 500；验证方式：运行 `python3 -u -m unittest myVision.test.http_api.test_http_config_set`。
- [x] 1.6 在 `myVision/test/test_update_yaml.py` 增加缺失键、缺失数组下标、缺失父级映射、其他有效更新仍应用、不创建空父级、仅缺失删除不写盘、第二个更新失败时文件保持原样、`ConfigUpdateError` 路径消息等测试；验证方式：运行 `python3 -u -m unittest myVision.test.test_update_yaml` 并确认新增用例全部通过。
- [x] 1.7 在 `myVision/test/http_api/test_http_config_set.py` 增加无法应用路径返回 400 且消息包含路径、空更新返回 400 且配置文件不变的测试；验证方式：运行 `python3 -u -m unittest myVision.test.http_api.test_http_config_set`。

## 2. 前端复制 payload 差异计算

- [x] 2.1 在 `web/src/utils/cameraClone.ts` 增加复制比较辅助函数：用 `normalizeConfigValue` 去除内部字段，遮罩用 `stripDictEntryFields` 去除 `raw_coordinates`，用 lodash `isEqual` 比较；验证方式：在临时 Node/esbuild 复现脚本中加载真实 `Subway-run1`/`Subway-Fight` 配置，确认相同值比较为 true、不同值比较为 false。
- [x] 2.2 按 design.md D2 修改现有摄像头直接 payload：`type` 相同则不生成；`profiles` 相同则不生成，源为空且目标非空时生成 `{ profiles: "" }`，源非空时生成深拷贝；`motion_mask` 和 `object_masks` 按摄像头级与对象级遮罩分别比较，用 `{ mask: "" }` 或 `{ filters: { <label>: { mask: "" } } }` 表达清除；验证方式：用临时复现脚本对 `Subway-run1` -> `Subway-Fight` 选择全部分类，确认不再生成 `profiles: {}`、`{ mask: {} }` 或相同的 `type` payload。
- [x] 2.3 增加 `hasMeaningfulOverrides` 判断（标量、`""`、数组、`null` 有意义，普通对象递归检查），在 `buildClonedCameraPayloads` 返回现有目标 payload 前兜底过滤空对象；验证方式：用临时复现脚本确认 `{}`、`{ mask: {} }` 被过滤，`{ profiles: "" }`、`{ mask: "" }` 和空数组保留。
- [x] 2.4 在 `CloneCameraDialog` 生成 `targetPayloads` 时过滤 `hasMeaningfulOverrides` 为 false 的 payload，确保 `previewItems`、`changeCount`、`anyNeedsRestart` 和提交循环使用同一份列表；验证方式：`npm run lint` 通过，并用临时复现脚本或组件调用确认 `changeCount` 不再统计空对象。
- [x] 2.5 在 `web/e2e/specs/clone-camera.spec.ts` 为 schema 路由提供完整的 `config-schema.json`，增加现有摄像头无差异用例：选择源 `Front Door`、目标 `Backyard` 和 `Profiles` 分类，断言页脚显示无差异、Clone 按钮禁用、没有 `/api/config/set` 请求；验证方式：运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/clone-camera.spec.ts`。
- [x] 2.6 更新 `web/e2e/specs/clone-camera.spec.ts` 顶部过时的“schema mock is empty / no PUT”说明，使其描述新的无差异断言；验证方式：检查注释与用例行为一致，且 `npm run lint` 通过。

## 3. 前端失败报告与无差异 UX

- [x] 3.1 在 `web/src/components/settings/CloneCameraDialog.tsx` 或复制工具中增加 `ClonePayloadOutcome`、`CloneCameraOutcome` 和 `categoryKeyForPayload`：从 `pendingDataKey` 解析分类，`motion.masks`/`objects.masks` 分别映射到 `motion_mask`/`object_masks`，解析失败回退到 `basePath` 最后一段；验证方式：`npm run lint` 通过，并用类型检查确认结果模型无 `any`。
- [x] 3.2 重构现有摄像头提交循环：单个 payload 失败后记录分类和错误并继续同一摄像头的剩余 payload，随后继续其他目标摄像头；没有 payload 的目标标记为 `unchanged`，不发送请求；验证方式：用 mock 的 `/api/config/set` 让第一个 payload 返回 400，确认后续 payload 仍被调用。
- [x] 3.3 更新失败 toast：按摄像头列出未复制分类及对应错误、已复制分类；分类名称使用现有 `cameraManagement.clone.categories.items.<key>`，多个摄像头结果用换行或 `; ` 连接；全部成功时保留现有成功 toast；验证方式：在 E2E 或手工 mock 中确认提示包含分类名称和错误原因，而不是只有摄像头名称。
- [x] 3.4 在 `web/public/locales/en/views/settings.json` 和 `web/public/locales/zh-CN/views/settings.json` 增加 `footer.noChanges`、`toast.noChanges`、`toast.partialFailureDetail`、`toast.failedSections`、`toast.appliedSections`、`toast.sectionError`、`toast.unchanged` 等文案；验证方式：运行 `npm run i18n:extract` 后运行 `npm run i18n:extract:ci`，确认英文和中文键同步。
- [x] 3.5 修改页脚和提交守卫：`changeCount === 0` 时显示 `footer.noChanges` 并保持提交按钮禁用；提交守卫显示 `toast.noChanges`，不再使用 `submitError` 和 `changeCount: 0`；验证方式：在无差异 E2E 中断言页脚文本、按钮禁用状态和提示。
- [x] 3.6 在 `web/e2e/specs/clone-camera.spec.ts` 增加部分失败用例：通过 `/api/config` mock 让目标摄像头某个分类产生真实差异，将 `/api/config/set` mock 为 400，断言提示包含该分类的本地化名称、后端错误，并列出已复制分类；验证方式：运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/clone-camera.spec.ts`。

## 4. 集成验证

- [x] 4.1 运行后端相关测试 `python3 -u -m unittest myVision.test.test_update_yaml myVision.test.http_api.test_http_config_set`，确认全部通过。
- [x] 4.2 运行前端 `npm run lint` 和 `npm run build`，确认无类型、lint 和构建错误。
- [x] 4.3 运行复制设置 E2E `npx playwright test --config e2e/playwright.config.ts e2e/specs/clone-camera.spec.ts`，确认无差异和部分失败用例通过。
- [x] 4.4 在本地 Frigate 上用 `Subway-run1` -> `Subway-Fight` 手工验证：选择全部分类时显示无差异或只提交真实差异；构造一个有差异的分类并让后端失败时，提示包含未复制的分类名称和错误原因（失败路径由 E2E 部分失败用例覆盖）。

## Workflow follow-up

- 在项目评审要求满足后归档该 change。
- 归档后验证主 specs 中包含 `camera-config-clone` 和 `config-write-integrity` 的新增要求。
