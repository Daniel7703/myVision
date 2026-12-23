# Design

## Context

参见 `proposal.md` 的 Why。现有摄像头复制路径直接使用 `/api/config` 返回的有效配置作为源和目标基线，分区 payload 由 `prepareSectionSavePayload` 生成，并在无差异时返回 `null`。但 `type`、`profiles`、`motion_mask`、`object_masks` 是直接构造的分支，不经过差异比较，因此会把空对象写入 payload。后端 `flatten_config_data` 会丢弃空字典，`profiles: {}` 最终变成零条更新，`/config/set` 返回 400 `No configuration data provided`。

同一条路径还有两个影响可诊断性的约束：

- 预览使用共享的 `flattenOverrides`，空对象会变成一个虚假的预览条目，导致界面显示有变更并允许提交。
- 提交循环在第一个失败 payload 处 `break`，提示只包含摄像头名称和最后一个错误，无法说明哪些设置已复制、哪些未复制。
- 后端 `update_yaml` 对 `""` 删除标记直接执行 `del`，缺失键或数组下标会抛异常；`update_yaml_file_bulk` 虽然只在全部更新后写盘，但异常会冒泡为通用 500。

本次改动必须保持 `/config/set` 请求结构不变，不改变新摄像头复制路径，也不改变共享的 `flattenOverrides` 语义。前端没有单元测试运行器，回归测试以 Playwright E2E 为主；后端使用 `unittest`。

## Goals / Non-Goals

**Goals:**

- 现有摄像头复制只生成有实际意义的 payload，空 `profiles`、空遮罩不再提交。
- 用既有 `""` 删除标记表达“源端为空、目标端非空”的清除语义，并保持整段替换字段（`profiles`、遮罩）与源端一致。
- 预览数量、提交按钮和实际请求使用同一份过滤后的 payload 列表；无差异时给出明确状态而不是报错。
- 单个分区失败后继续处理同一摄像头剩余分区和其他目标摄像头，并按摄像头报告已复制和未复制的分类。
- 后端删除缺失键或下标时保持幂等，不创建空父级，不破坏整批原子性；路径失败返回带配置路径的 4xx。
- 保持新摄像头复制行为、配置 schema 和现有 API 请求体不变。

**Non-Goals:**

- 不把后端改造成“空对象表示删除整个子树”的通用语义。
- 不修改全局 `flattenOverrides`、override badge 或其他调用方的行为。
- 不重做复制分类模型、表单 schema、复制对话框布局或分类选择逻辑。
- 不新增前端单元测试框架。
- 不复制摄像头身份字段，也不为现有摄像头复制 ffmpeg/直播流（保持现状）。
- 不持久化复制结果，也不新增“仅重试失败分区”的入口。

## Decisions

### D1: 比较前统一规范化有效值

新增仅用于复制的比较辅助函数，基于现有 `normalizeConfigValue` 递归去除 `enabled_in_config`、`raw_mask` 等内部字段。遮罩值再使用现有 `stripDictEntryFields` 去除 `raw_coordinates`。比较使用 lodash `isEqual`，对象键顺序不影响结果，数组顺序仍然敏感。

`type`、`profiles`、`motion.mask`、`objects.mask`、`objects.filters.<label>.mask` 都先规范化再比较。源和目标有效配置来自 `/api/config`，因此继承自全局配置的值也能正确比较。

替代方案是继续无条件提交，让后端覆盖相同值。该方案无法解决空对象无法展开的问题，也会让预览数量继续失真，因此不采用。

### D2: 直接构造的分类按差异生成，并用 `""` 表示清除

现有摄像头路径的直接 payload 规则如下：

| 分类 | 值相同 | 源端为空、目标端非空 | 源端非空 |
| --- | --- | --- | --- |
| `type` | 不生成 | 不适用 | 生成 `{ type: 源类型 }` |
| `profiles` | 不生成 | 在摄像头 basePath 生成 `{ profiles: "" }`，删除目标 `profiles` | 在 `cameras.<target>.profiles` 生成源 `profiles` 的深拷贝 |
| `motion_mask` | 不生成 | 在 `cameras.<target>.motion` 生成 `{ mask: "" }` | 生成 `{ mask: 规范化源遮罩 }` |
| `object_masks` 摄像头级 | 不生成 | 在 `cameras.<target>.objects` 生成 `{ mask: "" }` | 生成 `{ mask: 规范化源遮罩 }` |
| `object_masks` 对象级 | 不生成 | 生成 `{ filters: { <label>: { mask: "" } } }`，只删除该对象遮罩 | 生成 `{ filters: { <label>: { mask: 规范化源遮罩 } } }` |

对象级遮罩比较取源和目标 `objects.filters` 标签的并集，只处理存在非空遮罩的标签。清除某个对象的遮罩时保留该标签的其他过滤字段，这是“目标遮罩”分类的既定范围。

选择 `""` 而不是 `{}` 的原因：后端 `flatten_config_data` 会丢弃空字典，`""` 是现有唯一受支持的删除标记。空数组仍然有清除列表的含义，不能按空对象处理。

新增 `hasMeaningfulOverrides` 判断：标量、`""`、数组（包括空数组）、`null` 都算有意义的更新；普通对象递归检查，只有所有叶子都为空对象时返回 false。`buildClonedCameraPayloads` 在返回现有目标 payload 前用它兜底，避免未来新增直接分支再次产生空对象。新摄像头路径不受影响，因为其 add payload 至少包含 `enabled`。

替代方案是让后端把 `{}` 当作删除整个子树。该语义会改变其他 `update_yaml_file_bulk` 调用方的行为，也无法区分“清空该段”和“该段没有更新”，因此不采用。

### D3: 预览与提交共享过滤后的 payload，并处理无差异状态

在 `CloneCameraDialog` 生成 `targetPayloads` 时，对每个目标过滤掉 `hasMeaningfulOverrides` 为 false 的 payload。`previewItems`、`changeCount`、`anyNeedsRestart` 和提交循环都使用同一份列表，避免预览显示 1 条但实际提交空对象。

`buildClonePreviewItems` 仍使用共享的 `flattenOverrides`，不修改其全局行为；过滤发生在 payload 进入预览之前。这样不会影响 `BaseSection` 或 `Settings` 的 override 计算。

当 `changeCount === 0` 时：

- 页脚显示新增的 `cameraManagement.clone.footer.noChanges`，说明源和目标没有需要复制的差异。
- 提交按钮保持禁用。
- 如果提交守卫仍被触发，显示 `cameraManagement.clone.toast.noChanges`，不再使用 `submitError` 和 `changeCount: 0`。
- 对话框保持打开，用户可以调整源摄像头或分类。

新摄像头路径总会生成 add payload，因此不会进入无差异状态。

替代方案是在 `flattenOverrides` 中过滤空对象。该函数被多个表单保存路径复用，改动会影响 override 徽标和保存逻辑，因此不采用。

### D4: 以 payload 为单位记录结果并继续执行

在复制工具或对话框内定义结果模型：

- `ClonePayloadOutcome`：`categoryKey`、`status`（`applied` / `failed`）、可选 `error`。
- `CloneCameraOutcome`：目标摄像头名称、`applied` 分类列表、`failed` 项列表、`unchanged` 标记。

`categoryKeyForPayload` 从 `pendingDataKey` 解析分类：`<target>::type`、`<target>::profiles`、`<target>::motion.masks` 映射到 `type`、`profiles`、`motion_mask`，`<target>::objects.masks` 映射到 `object_masks`，其余取 `::` 后的分区名。解析失败时回退到 `basePath` 的最后一段。分类名称使用现有 `cameraManagement.clone.categories.items.<key>`，不硬编码用户可见文本。

现有摄像头提交循环改为：

1. 遍历每个目标摄像头和每个过滤后的 payload。
2. 单个 payload 失败时记录 `{ categoryKey, error }`，继续同一摄像头的下一个 payload，不再 `break`。
3. 一个摄像头处理完后，无论成功或失败都继续下一个摄像头。
4. 没有 payload 的目标标记为 `unchanged`，不发送请求，也不计为失败。

失败提示按摄像头分组。每个失败摄像头显示：

- 摄像头名称。
- 未复制的分类名称及对应后端错误。
- 同一摄像头已成功应用的分类名称。

多个失败摄像头的结果用换行或 `; ` 连接，保持单条 toast 可读。全部成功时继续使用现有成功 toast；如果部分摄像头无差异，成功 toast 只统计实际有 payload 的摄像头。新增文案键包括 `toast.partialFailureDetail`、`toast.failedSections`、`toast.appliedSections`、`toast.sectionError`、`toast.unchanged` 等，英文和中文同步添加。

替代方案是每个失败分区弹一条 toast。该方案在多个摄像头、多个分区时噪声过大，也会掩盖前面的结果，因此不采用。

### D5: 后端删除前检查路径存在性，不创建空父级

在 `myVision/util/builtin.py` 增加非修改性的 `_yaml_path_exists(data, key_path)`：

- 普通键：父级必须是映射，且键存在。
- 数组下标元组 `(key, index)`：父级必须是列表，`key` 存在，`index` 在范围内。
- 中间父级缺失、类型不匹配或下标越界时返回 false。
- 遍历过程不创建任何字典或列表。

`update_yaml` 在 `new_value == ""` 时先检查路径是否存在；不存在则原样返回 `data`，不执行 `del`，不创建父级。存在时沿用现有删除和 `clear_orphaned_comments` 逻辑。非删除更新保持现有的“缺失父级自动创建”行为。

`update_yaml_file_bulk` 对删除更新先检查存在性，缺失时跳过；同时记录本批是否有实际变更。只有存在实际变更时才在循环结束后写盘，避免仅包含缺失删除的请求无意义地改写文件。所有更新仍在内存中完成后一次性写盘，保持原子性。

替代方案是捕获 `KeyError` / `IndexError` 后继续。该方案无法避免遍历阶段已经创建空父级，也不能统一处理类型错误，因此不采用。

### D6: 批量写入抛出带配置路径的专用异常

定义 `ConfigUpdateError(Exception)`，携带原始 `key_path` 字符串和简短 `reason`，消息格式为 `Config update failed at <path>: <reason>`。`update_yaml_file_bulk` 在逐个应用更新时捕获异常并重新抛出该类型，路径使用转换元组下标之前的字符串，便于调用方和用户理解。错误信息不包含配置值或凭据。

`apply_config_set` 在通用 `except Exception` 之前捕获 `ConfigUpdateError`，记录路径和原因，返回 400：

```json
{"success": false, "message": "Error updating config at <path>: <reason>"}
```

空更新请求继续返回现有 400 `No configuration data provided`。无法归类的意外异常仍返回 500。由于批量写入只在全部更新成功后写盘，路径错误不会留下部分写入。

其他 `update_yaml_file_bulk` 调用方原本在路径不合法时也会收到异常（`KeyError`、`TypeError` 等），现在收到更明确的 `ConfigUpdateError`，不会引入静默部分写入。

替代方案是让批量函数返回错误列表。该函数有多个调用方，且 API 需要 HTTP 状态码，异常路径更直接，因此不采用。

### D7: 测试覆盖

后端：

- `myVision/test/test_update_yaml.py` 增加删除缺失键、缺失数组下标、缺失父级映射的测试，断言无异常、无空父级、其他有效更新仍被应用。
- 增加仅包含缺失删除的批量更新不写盘测试，以及模拟第二个更新失败时文件保持原样的原子性测试。
- 增加 `ConfigUpdateError` 路径和消息测试。
- `myVision/test/http_api/test_http_config_set.py` 增加无法应用的路径返回 400 且消息包含路径的测试；空更新仍返回 400 且文件不变。

前端：

- 在 `web/e2e/specs/clone-camera.spec.ts` 中为 schema 路由提供完整的 `config-schema.json`，避免空 schema 让复制行为失真。
- 增加现有摄像头无差异用例：选择只产生空 `profiles` 的源/目标组合和“Profiles”分类，断言页脚显示无差异、Clone 按钮禁用、没有 `/api/config/set` 请求。
- 增加部分失败用例：通过 `/api/config` mock 让目标摄像头某个分类产生真实差异，将 `/api/config/set` mock 为 400，断言提示包含该分类的本地化名称、后端错误，并列出已复制分类。若 E2E 注入配置过于脆弱，至少保留无差异 E2E，并用后端单元测试覆盖路径错误语义。
- 运行 `npm run i18n:extract` 同步新增文案；不手工编辑生成的 config 翻译文件。

不新增前端单元测试运行器，因为仓库当前只有 Playwright E2E 和构建检查。

## Risks / Trade-offs

- [有效配置包含运行时字段，比较可能产生意外差异] → 只比较分类相关字段，复用 `normalizeConfigValue` 和 `stripDictEntryFields` 去除已知内部字段；用真实 `Subway-run1`/`Subway-Fight` 配置和 E2E 回归验证。
- [`profiles` 清除会删除整个 `profiles` 段] → 该字段本来就是整段替换语义；源端为空时目标应与源端一致，删除是正确结果。
- [独立对象遮罩分类只清除遮罩，保留目标其他过滤字段] → 这是该分类的既定范围；需要完整复制过滤设置时用户应选择“Objects”分类。文档和测试明确该边界。
- [批量更新在无实际变更时跳过写盘] → 可能改变依赖 mtime 的外部行为；当前调用方只关心内容。用测试确认仅缺失删除不会改写文件。
- [路径错误由 500 改为 400] → 可能有客户端只按状态码处理；现有前端读取 `message`，API 请求体不变。保留通用异常为 500，避免把所有错误都归为 4xx。
- [新增失败提示较长，移动端可能拥挤] → 使用分类名称和简短错误，多个摄像头按行或分号连接；在 E2E 的 mobile project 中检查可见性。
- [E2E 配置覆盖和 schema mock 可能脆弱] → 优先使用 `configFactory` 覆盖单个字段，完整 schema 从现有 fixture 读取；无差异用例不依赖额外配置。

## Migration Plan

- 无数据库、持久化格式或 API 请求结构迁移。
- 前端修复单独部署即可消除原始的空 `profiles` 400；后端修复单独部署只能改善重置标记和错误语义，不能阻止旧前端发送空对象。建议前后端一起发布。
- 回滚可分别回退前端或后端。前端回退后旧版本仍可能发送空对象；后端回退后前端已过滤空 payload，原始复制路径仍可工作。成功写入的 YAML 内容不需要迁移。
- 发布后使用 `Subway-run1` -> `Subway-Fight` 手工验证：全选分类应显示无差异或只提交真实差异，不再出现通用错误；再构造一个有差异的分类验证失败提示包含分类名称和错误原因。
