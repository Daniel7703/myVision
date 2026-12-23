# Design

## Context

当前媒体同步是一个只处理孤立文件的维护任务：

- `POST /api/media/sync` 接收 `dry_run`、`media_types`、`force`、`verbose`，仅管理员可调用。
- `myVision/jobs/media_sync.py` 用单飞（single-flight）后台线程执行，任务状态通过 WebSocket 广播。
- `myVision/util/media.py` 的六个 `sync_*` 函数分别扫描磁盘与数据库，找出数据库未引用的文件；默认在删除比例超过 50% 时中止，`force=true` 才绕过。
- 前端 `MediaSyncSettingsView` 只展示孤立文件相关字段，没有“彻底清空某一类媒体”的入口。

重置模式与普通同步有本质区别：它不寻找孤立文件，而是按用户选择的媒体类型删除全部符合条件的文件和数据库引用。这个操作不可撤销，必须与现有的安全阈值、孤立文件语义分开，避免一次误操作被普通同步复用。

数据库层面没有新增字段或表的必要：

- `Event.has_snapshot` 可直接置为 false，`Event.thumbnail` 可清空，事件本身保留。
- `ReviewSegment.thumb_path` 是非空唯一字段，没有“无缩略图”状态；要让核查缩略图彻底消失，只能删除对应核查记录。现有清理逻辑也采用“先删文件，再删 `ReviewSegment` 和 `UserReviewStatus`”的模式。
- `Previews`、`Export`、`Recordings` 都有独立记录，可直接删除；`ExportCase` 不删除。
- 录像记录只在分段完成后写入数据库，正在写入的分段可能还没有记录，因此重置录像必须扫描磁盘全集，不能只按数据库删除；用户已明确要求连进行中的录像也删除。

## Goals / Non-Goals

### Goals

- 提供明确、管理员专用的重置请求路径，不复用孤立文件判定和 50% 安全阈值。
- 在删除前由前端展示不可撤销的风险确认，并列出所选媒体类型。
- 按媒体类型同时清理文件和数据库引用，保证不会留下失效记录。
- 保护进行中的导出；按用户确认删除全部录像和核查记录（包括进行中），并在结果中报告导出跳过数量。
- 对普通同步保持完全兼容：`reset` 缺省或为 false 时，现有行为不变。
- 让任务状态、结果、前端文案、API 文档和 OpenAPI 都能区分普通同步与重置。

### Non-Goals

- 不删除事件本身、`ExportCase` 或车牌裁剪；事件视频通过删除录像并清空 `Event.has_clip` 处理。
- 不改变普通同步的孤立文件语义、50% 阈值、试运行、强制执行和详细模式。
- 不增加数据库迁移，不增加定时、自动或按保留策略触发的重置。
- 不提供重置任务的逐文件进度或取消能力。
- 不为 `ReviewSegment` 增加可空缩略图字段，也不改造前端对核查缩略图的既有假设。

## Decisions

### 1. 重置使用独立执行分支，不修改孤立文件同步函数

在 `myVision/util/media.py` 中新增按类型的 `reset_*` 函数和一个 `reset_all_media(media_types)` 入口，由 `sync_all_media(..., reset=True)` 或任务运行器分支调用。现有六个 `sync_*` 函数保持不变。

理由：

- 孤立文件同步的核心是“数据库引用集合与磁盘文件集合的差集”，重置的核心是“按类型删除全集”，两者共用扫描代码反而容易引入阈值或过滤条件泄漏。
- 普通同步的回归风险最小，测试可以分别覆盖两条路径。
- 重置可以独立决定导出保护、记录删除顺序和计数方式。

备选方案：在现有 `sync_*` 函数中增加 `reset` 参数。该方案会迫使每个函数同时维护两套语义，且容易在某个分支漏掉安全阈值或孤立判定，因此不采用。

### 2. API 增加 `reset` 字段，并用显式 422 拒绝冲突参数

`MediaSyncBody` 新增：

```python
reset: bool = False
```

保留 `dry_run=True` 的现有默认值。请求校验规则：

- `reset=false` 或未提供：完全走现有普通同步。
- `reset=true` 时，`dry_run`、`force`、`verbose` 必须全部为 false，否则返回 422，且不得创建任务。
- 端点继续使用现有的 admin 依赖。

示例合法请求：

```json
{
  "reset": true,
  "dry_run": false,
  "force": false,
  "verbose": false,
  "media_types": ["event_snapshots", "recordings"]
}
```

这意味着只发送 `{"reset": true}` 会得到 422，因为 `dry_run` 的默认值仍是 true。这是有意为之：普通 API 的默认行为必须保持“只试运行、不删除”；重置调用方必须显式声明三个会改变删除行为的选项均为 false。前端确认对话框提交时会显式带上这三个 false，文档也展示完整请求体。

备选方案一：把 `dry_run` 默认值改为 false。这会改变现有 API 的默认安全性，拒绝。

备选方案二：用 Pydantic 的 `model_fields_set` 判断调用方是否显式传入 `dry_run`，未传时自动补 false。这样 `{"reset": true}` 也能工作，但行为隐式，且与“冲突时返回 422”的规格不一致，拒绝。

校验放在 Pydantic 模型验证器中，由 FastAPI 自然返回 422；端点本身不需要手写 400。`media_types` 的合法值校验沿用现有行为，不在本次扩大范围。

### 3. 任务与结果模型增加重置标识和重置计数

`MediaSyncJob` 增加 `reset: bool = False`，`start_media_sync_job(..., reset=False)` 传递该值。`Job.to_dict()` 基于 dataclass，因此广播的任务状态会自动包含 `reset`。

`SyncResult` 增加：

- `files_deleted: int = 0`
- `records_deleted: int = 0`
- `skipped: int = 0`

保留现有 `files_checked`、`orphans_found`、`orphans_deleted`、`bytes_reclaimed`、`aborted`、`error`。普通同步继续填写原有字段，新字段保持 0；重置填写新字段，孤立文件字段保持 0。这样旧客户端仍能读取原有字段，新客户端可以按任务级 `reset` 分支展示。

`MediaSyncResults` 增加 `reset: bool = False` 以及总计属性：

- `total_files_deleted`
- `total_records_deleted`
- `total_skipped`

`to_dict()` 在顶层返回 `reset`，每个媒体类型同时返回原有字段和三个新字段，`totals` 同时包含原有总计和新增总计。普通同步的返回结构只增加字段，不删除或改名。

`MediaSyncResults` 的 `reset` 由 `sync_all_media` 根据入参设置，任务运行器不需要再补写结果。

### 4. 按媒体类型定义删除范围

| 媒体类型 | 文件处理 | 数据库处理 | 跳过条件 |
| --- | --- | --- | --- |
| `event_snapshots` | 扫描 `CLIPS_DIR` 下快照文件模式（`*.jpg`、`*-clean.webp`、`*-clean.png`）并全部删除 | 所有 `has_snapshot=true` 的事件置为 false；事件保留 | 无 |
| `event_thumbnails` | 扫描 `THUMB_DIR/{camera}/*.webp` 并全部删除 | 清空所有非空 `Event.thumbnail`；事件保留。内嵌缩略图只清字段，不产生文件删除计数 | 无 |
| `review_thumbnails` | 删除 `CLIPS_DIR/review/thumb-*.webp`，以及数据库引用但位于该目录的缩略图 | 删除全部 `ReviewSegment` 行及其 `UserReviewStatus` 行，包括未结束的核查 | 无 |
| `previews` | 删除 `CLIPS_DIR/previews/{camera}/*.mp4` 及数据库引用文件 | 删除全部 `Previews` 行 | 无 |
| `exports` | 删除 `EXPORT_DIR/*.mp4`、`CLIPS_DIR/export/*.jpg` 及数据库引用文件 | 删除已结束导出的 `Export` 行；`ExportCase` 保留 | `in_progress=true` 的导出及其文件 |
| `recordings` | 删除 `RECORD_DIR` 下全部录像文件，包括正在写入的分段；保留目录结构 | 删除全部 `Recordings` 行，并将全部 `Event.has_clip` 置为 false；事件保留 | 无 |
| `all` | 覆盖以上全部类型 | 覆盖以上全部类型 | 仅 `exports` 跳过进行中的导出 |

补充规则：

- 事件快照和事件缩略图是按“磁盘全集”删除，因此磁盘上已无数据库引用的同类文件也会被清除；这符合“重置该类型”的语义。
- 事件视频片段由录像派生，没有独立的片段文件。录像重置会删除全部录像文件并清除所有事件的 `Event.has_clip`，事件本身和车牌裁剪仍然保留。
- 核查缩略图重置会删除全部核查历史及用户核查状态，包括尚未结束的核查；这是非空 `thumb_path` 约束下的必然结果。确认对话框必须明确说明这一点，不能只写“删除缩略图”。
- 导出重置保留 `ExportCase`；删除 `Export` 行不会级联删除案例。
- 录像重置删除全部录像文件和数据库记录，包括可能仍在写入的分段；只保留录像目录，空目录用现有 `remove_empty_directories` 清理到 `RECORD_DIR` 为止。

### 5. 先提交数据库变更，再删除文件，并按类型隔离失败

每个类型的执行顺序：

1. 收集候选文件、数据库行和活动媒体集合。
2. 执行该类型的数据库删除或字段清空，得到实际影响行数。生产环境的 `SqliteVecQueueDatabase` 由单写线程串行执行写入，且不提供事务上下文，因此按批自动提交；普通 SQLite 测试库使用事务。
3. 数据库写入成功后，删除文件；每个文件独立捕获 `OSError`，成功才增加 `files_deleted` 和 `bytes_reclaimed`。
4. 单个类型失败时记录 `error`，继续处理下一个类型；不要因为一个类型失败而中止 `all`。

选择“数据库先行”的理由：

- 删除数据库引用后，即使文件删除失败，残留文件只是孤立文件，普通媒体同步可以再次清理，不会出现“数据库仍引用已删除文件”的坏状态。
- 事件字段先置空后，UI 不会继续展示已不存在的快照或缩略图。
- 核查记录先删除后，`UserReviewStatus` 不会留下悬挂外键。

大表删除使用 `chunked` 分批，每批 1000 行，避免 SQLite 参数上限和长事务。每批独立提交，删除和字段清空均为幂等操作，失败后重试安全。`Event` 的批量更新可以单条 SQL 完成，不需要按行加载。

计数语义：

- `files_checked`：本类型在磁盘上发现的候选文件数；数据库引用但磁盘不存在的路径不计入文件数。
- `files_deleted`：实际成功 `unlink` 的文件数；文件在扫描后消失视为未删除，不报错。
- `records_deleted`：实际删除或更新的数据库行数；核查类型包含被删除的 `UserReviewStatus` 行，文档需要说明该计数包含关联行。
- `skipped`：因导出保护而保留的进行中导出数；录像和核查不再跳过，缺失文件也不计入 `skipped`。
- `bytes_reclaimed`：仅统计成功删除文件的字节数，删除前读取大小，读取失败按 0 计。

### 6. 导出保护与活动媒体删除

- **录像**：按用户确认重置全部录像，包括数据库已记录的分段和可能仍在写入的文件；不再使用 mtime 或 30 秒活动窗口。正在写入的文件被删除后，当前写入可能中断并重新创建分段，这是明确接受的代价。
- **核查**：按用户确认删除全部 `ReviewSegment`、`UserReviewStatus` 和缩略图，包括 `end_time` 为空或尚未结束的核查。活动核查的写入方可能随后重新产生新记录，不属于重置任务范围。
- **导出**：`Export.in_progress=true` 的记录及其 `video_path`、`thumb_path` 全部跳过；只删除已结束导出的文件和记录。因此 `skipped` 在重置结果中只可能来自进行中的导出。
- **事件**：事件快照和缩略图没有“正在写入”的稳定标记，且事件结束前通常不会生成最终快照；本次不额外跳过事件，避免重置结果不可预期。录像重置会清除 `Event.has_clip`，事件本身保留。若事件维护器随后重新写入快照或片段引用，属于正常事件生命周期，不在重置任务内处理。

上述行为只影响重置路径；普通同步仍按原有孤立文件逻辑运行。

### 7. 前端状态机与确认对话框

`MediaSyncSettingsView` 增加：

- `resetMode` 状态，默认 false。
- `confirmOpen` 状态，控制风险确认对话框。
- `handleResetModeChange(checked)`：开启时把 `dryRun`、`force`、`verbose` 全部设为 false；关闭时保持 false，不恢复旧值。
- 三个普通开关的 `disabled` 条件增加 `resetMode`；任务排队或运行时，重置开关和所有选项都不可操作。
- 重置开关下方显示常驻风险提示，说明会永久删除所选媒体及数据库记录/引用。

点击“开始同步”：

- `resetMode=false`：保持现有逻辑，直接提交普通同步。
- `resetMode=true`：只打开确认对话框，不发送请求。
- 取消：关闭对话框，保持重置模式和媒体类型选择不变，不发送请求。
- 确认：关闭对话框，提交 `reset=true`、`dry_run=false`、`force=false`、`verbose=false` 和当前 `media_types`；提交期间禁用确认按钮，防止重复请求。

确认对话框使用现有 Radix `AlertDialog` 组件，列出所选类型：

- 选择 `all` 时列出全部六类媒体，并额外提示“核查缩略图会同时删除核查记录和用户核查状态”。
- 选择具体类型时只列出对应标签。
- 确认按钮使用 `buttonVariants({ variant: "destructive" })`，与删除类操作一致。
- 文案全部走 i18n，新增键放在 `maintenance.sync` 下，中英文同步维护。

结果展示：

- 用 `currentJob.reset` 或 `mediaSyncResults.reset` 判断是否为重置结果。
- 重置结果展示“已删除文件”“已删除记录”“已跳过”“释放空间”，按类型和总计分别展示；不展示“孤立文件”标签，也不把重置结果标成孤立清理。
- 普通结果保持现有字段和文案。
- 重置类型下若 `error` 非空，按现有错误样式显示；`aborted` 在重置路径应为 false，但类型上保留兼容。

`MediaSyncResults` 的 TypeScript 类型需要容纳顶层 `reset: boolean`，因此不能继续使用“所有键都是统计对象”的索引签名；改为显式 `reset`、`totals` 加可选的动态媒体类型键，并在渲染时过滤 `reset` 和 `totals`。`Job` 类型增加 `reset?: boolean`。

### 8. 测试、文档与 OpenAPI

后端：

- 新增 `myVision/test/test_media_sync_reset.py`，使用内存 SQLite 和临时目录，覆盖六种类型、`all`、活动录像/核查删除、`Event.has_clip` 清理、缺失文件、部分删除失败、进行中导出保护、普通同步回归。
- API 校验测试覆盖：`reset=true` 与任一普通选项 true 返回 422 且不创建任务；合法重置返回 202；任务状态包含 `reset=true`；非管理员被拒绝。
- 任务测试覆盖 `start_media_sync_job(reset=True)` 传递到 job 和结果。

前端：

- E2E 覆盖开启重置后三个开关关闭且禁用、关闭后恢复可操作、取消不发送请求、确认发送正确 payload、重置结果使用专用标签。
- 使用现有 E2E mock 机制模拟 `202` 和任务 WebSocket 状态；不依赖真实删除。

文档：

- 更新 `docs/docs/configuration/record.md` 的媒体同步章节，增加重置模式、完整请求示例、各类型删除范围、全部录像/核查（含进行中）删除、`has_clip` 清理、进行中导出保护、结果字段和不可撤销警告。
- 更新端点 `description`，说明 `reset` 与普通选项互斥。
- 重新生成 `docs/static/frigate-api.yaml`，不手改生成文件。

## Risks / Trade-offs

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 重置不可撤销，误删全部媒体 | 高 | 仅 admin；前端二次确认并列出类型；服务端 422 强制显式 false；文档高亮警告 |
| `review_thumbnails` 删除核查历史 | 中高 | 确认对话框明确说明会删除核查记录和用户状态；不提供“仅删文件”选项，避免非空字段产生坏记录 |
| 数据库成功、文件删除失败 | 中 | 数据库先行，残留文件成为孤立文件，普通同步可再次清理；结果记录错误并继续其他类型 |
| 删除进行中的录像或核查可能中断当前写入 | 中 | 用户已明确确认全部删除（含进行中）；确认对话框和文档高亮提示；写入方后续创建的新分段/核查不属于重置范围 |
| 大库重置耗时、部分提交 | 中 | 按 1000 行分批；生产队列库按批自动提交，单批失败后任务可安全重试；每个类型独立处理；任务单飞避免并发重置 |
| 新前端配旧后端时 `reset` 被忽略 | 中 | 旧后端只会执行普通孤立文件同步，不会执行重置；部署时先升级后端，再发布前端 |
| 重置与手动删除 API 并发 | 低中 | 任务层单飞只能阻止并发媒体同步；文件删除使用幂等 `unlink`，数据库删除按主键执行。接受该残余风险，不在本次引入全局媒体锁 |
| 事件快照被事件维护器重新生成 | 低 | 重置只保证任务执行时的删除；后续事件生命周期写入不属于重置范围 |

## Migration Plan

- 无数据库迁移，无新增表或列。
- API 变更为向后兼容的增量字段：旧客户端不传 `reset` 时行为不变；新客户端使用新字段。
- 部署顺序：先部署后端，再部署前端。这样新前端不会把 `reset` 发给不认识该字段的旧后端；旧前端对新后端仍按普通同步工作。
- 回滚：回滚前端即可停止使用重置入口；后端保留 `reset` 字段不会影响普通同步。若需完全回滚后端，已执行的重置删除不可恢复，需要依赖既有备份/快照策略。
- 现有内存中的媒体同步任务不持久化，重启后自然清除，不需要迁移。

## Open Questions

无阻塞性问题。以下行为已在本设计中确定并需要在实现和文档中保持一致：

- `review_thumbnails` 重置会删除核查记录及用户核查状态。
- `{"reset": true}` 必须配合显式 `dry_run=false`、`force=false`、`verbose=false`，否则 422。
- 录像和核查重置删除全部记录与文件，包括进行中的录像和未结束的核查；只有 `in_progress=true` 的导出会被跳过。
