# Design

## Context

动机见 `proposal.md`，行为契约见 `specs/media-sync/spec.md` 与 `specs/edge-media-maintenance/spec.md`。

当前实现约束：

- 控制面媒体同步任务由内存任务对象和后台线程执行，`MediaSyncRunner` 在控制面模式以 `broadcast=False` 完成本地清理，结果结构由 `MediaSyncResults` 产生，包含按媒体类型统计和 `totals`。
- 控制面已有边缘 WebSocket 通道 `/edge/connect`，边缘主动连接并注册、心跳、上报 ingest 和 desired state report。边缘协议已支持 `command` / `command_result` 消息以及命令 ID 去重缓存，但控制面当前没有连接注册表、命令发送器或结果等待机制，边缘 `EdgeAgent` 也没有配置 `command_handler`。
- 边缘节点在本地维护录像分段索引、录像文件、快照索引、快照文件、本地事件状态和持久化 outbox。outbox 记录会在启动恢复和重试时重新发送，因此只删除文件而不清理 outbox 和幂等标记会导致旧媒体被重新投影到控制面。
- 媒体同步任务当前不持久化，任务单飞锁由现有进程内任务状态管理。all-in-one 模式没有边缘节点，必须保持现有路径和结果完全兼容。

## Goals / Non-Goals

**Goals:**

- 让控制面模式下的重置与普通孤立同步覆盖已注册边缘节点，并提供逐节点状态、逐媒体类型统计和边缘汇总。
- 复用现有 `/edge/connect` 命令通道，不新增远程 Shell 或 SSH 删除路径。
- 保证边缘重置后的索引、本地事件状态、outbox 和幂等标记一致，旧媒体不会重放。
- 保证离线、超时、重复结果和部分失败不会阻塞控制面清理或使任务无法结束。
- 保持 all-in-one 行为、现有 API 字段含义和前端重置报告语义兼容。

**Non-Goals:**

- 不实现按单个节点或单个摄像头筛选媒体同步任务，本轮任务覆盖任务开始时已注册的全部边缘节点。
- 不实现基于 SSH 的边缘媒体删除或边缘磁盘配额管理。
- 不持久化媒体同步任务历史，也不跨控制面重启恢复正在运行的任务。
- 不在边缘节点执行控制面独有的导出、预览、核查缩略图、人脸识别尝试清理；这些类型在边缘结果中标记为不支持且零删除。
- 不改变边缘节点普通采集、检测、录像分段策略、snapshot TTL 规则或 desired state 协议。

## Decisions

### 1. 新增控制面边缘命令代理，而不是复用 SSH 部署器

新增独立模块 `myVision/scale/edge_commands.py`，提供 `EdgeCommandBroker` 并挂载到 FastAPI `app.edge_command_broker`。

- `/edge/connect` 在节点注册成功后把节点 ID、WebSocket、事件循环和连接代次注册到 broker；连接断开时注销并立即让该节点所有等待中的命令失败。
- broker 提供同步方法 `send_and_wait(node_ids, name, payload, timeout)` 供后台线程使用。内部通过 `run_coroutine_threadsafe` 向连接所在事件循环发送命令。
- 每个命令生成唯一 `command_id`，等待表按 `(node_id, command_id)` 存储 `threading.Event` 和结果槽。收到 `command_result` 时校验节点 ID、命令 ID、命令名称和当前连接代次，匹配后才完成等待者；未知、重复或过期结果直接忽略。
- 所有节点先并行发送，再共享同一超时截止时间等待，避免节点数量乘以超时时间。离线节点立即返回 `offline`，连接在等待中断开返回 `offline`，超时返回 `timeout`。
- 选择命令通道而不是 SSH：不需要在控制面保存或使用节点 SSH 凭据，避免命令注入和远程路径错误风险，且与现有边缘认证连接和幂等结果缓存一致。SSH 只保留给部署和启动流程。

### 2. 扩展媒体同步任务编排与结果模型

`MediaSyncRunner` 保持现有单飞和线程模型，在控制面模式下执行两阶段操作：

1. 读取节点注册表，确定任务开始时的已注册节点清单。
2. 执行现有控制面 `sync_all_media`，结果存入原有字段。
3. 若存在已注册节点，通过 broker 下发 `name="media_sync"` 命令，payload 仅包含 `job_id`、`reset`、`media_types`、`dry_run`、`force`、`verbose`，不包含控制面路径、密钥或配置文件内容。
4. 汇总逐节点结果写入任务结果的新增字段，然后设置任务终态。

结果结构在控制面模式下新增：

- `edge_nodes`: 数组，每项包含 `node_id`、`status`、`command_id`、`results`（按媒体类型的统计字典）、`totals`、`error`。`status` 取值为 `success`、`failed`、`offline`、`timeout`。
- `edge_totals`: 仅汇总节点结果为成功或部分成功中实际返回的删除/跳过/释放空间计数。
- 现有顶层媒体类型字段和 `totals` 继续只表示控制面本地结果，不改变既有含义。all-in-one 模式不添加或返回空边缘字段，前端按字段存在性兼容。

节点结果中的每个媒体类型使用与控制面 `SyncResult.to_dict()` 相同字段集合，并额外允许 `supported: false` 标记该边缘节点不托管此类型。控制面对节点返回结构做白名单校验和类型转换，拒绝超长错误字符串和非法负数统计，确保报告可序列化且不包含本地路径。

选择共享一个任务对象承载两类结果，而不是拆成两个独立任务：用户一次操作应得到一个终态报告，且单飞语义应覆盖整个操作，避免控制面清理完成后边缘又启动另一个并发任务。

### 3. 边缘媒体维护实现与清理边界

新增 `myVision/scale/edge_media_sync.py`，实现 `EdgeMediaMaintenance`，由 `EdgeAgent` 持有并通过 `command_handler` 接入 `EdgeControlPlaneClient`。命令处理函数声明为异步函数，实际清理通过 `asyncio.to_thread` 执行，避免长时间删除阻塞 WebSocket 收发和心跳。

- **并发与幂等**：`EdgeMediaMaintenance` 使用独立维护锁，同一时间只允许一个媒体维护任务。维护开始前检查本地状态中持久化的命令结果（命名空间 `media_maintenance_commands`，仅保留最近有限条），已成功处理过的 `command_id` 直接返回缓存结果；进行中的重复命令返回忙碌错误。完成后保存结果与状态。
- **录像重置**：在 `RecordingWriter` 增加 `reset_all_segments()`，在 writer 锁内封闭并关闭全部活动分段，遍历索引中的活动和已封存分段，调用 sink 删除最终文件和 `.part` 文件，清空 `recording_segments` 表并清空活动映射，保留录像根目录。通过 `EdgeAgent` 的 outbox 删除接口清除 `recording_index` 类型的待上报条目及对应 `outbox_enqueued` 幂等标记。维护不调用 `EdgeAgent.seal_recordings()` 的入队路径，避免把即将删除的分段重新入队。维护后新帧会按现有逻辑创建新分段。
- **快照重置**：在 `LocalSnapshotStore` 增加批量删除能力，删除全部快照索引行和对应文件，并清理目录中残留的 `.part` 文件，保留索引数据库和根目录。清除 outbox 中 `snapshot_index` 类型的待上报条目及对应幂等标记。
- **事件重置**：在 `LocalStateStore` 增加按命名空间批量删除能力，删除 `events` 命名空间全部本地事件。先确定待删除事件关联的快照，再删除事件、其快照文件和索引，并清除 outbox 中 `event`、`snapshot_index` 以及事件派生向量类型条目，同时清理对应 `outbox_enqueued` 幂等标记。录像索引和录像文件在仅重置 `events` 时保留。
- **`all` 与不支持类型**：`all` 在边缘展开为 `recordings`、`event_snapshots`、`events`。`event_thumbnails`、`review_thumbnails`、`previews`、`exports`、`face_attempts` 在边缘没有托管存储，返回零统计并设置 `supported=false`，不使命令失败。
- **普通孤立同步**：`reset=false` 时扫描录像根目录和快照根目录中未被当前索引引用的普通文件，忽略活动 `.part`、索引 SQLite 文件及非媒体临时文件。遵守 `dry_run`、`force` 和 50% 删除比例阈值；阈值触发时该类型标记 `aborted`，不删除任何文件。`verbose` 在边缘结果中不生成本地报告文件，避免无意义路径暴露。
- **安全边界**：所有删除目标必须解析在边缘托管的录像根目录或快照根目录内，不删除输入视频、配置、desired state、local-state 非事件数据、采集 staging 或目录外路径。结果只返回计数、状态和经过截断清洗的错误摘要，不返回绝对路径、URL 或密钥。

### 4. 边缘命令协议与状态映射

控制面命令消息沿用现有协议格式：

```json
{
  "type": "command",
  "command_id": "...",
  "name": "media_sync",
  "payload": {
    "job_id": "...",
    "reset": true,
    "media_types": ["all"],
    "dry_run": false,
    "force": false,
    "verbose": false
  },
  "issued_at": 0
}
```

边缘返回沿用 `EdgeCommandResult`，其中 `status` 维持现有 `ok` 或 `error`，`result` 包含：

```json
{
  "reset": true,
  "results": {
    "recordings": { "media_type": "recordings", "files_deleted": 0, "records_deleted": 0, "skipped": 0, "bytes_reclaimed": 0, "error": null }
  },
  "totals": {
    "files_deleted": 0,
    "records_deleted": 0,
    "skipped": 0,
    "bytes_reclaimed": 0
  }
}
```

控制面把 `ok` 且无顶层错误映射为 `success`，把 `ok` 但包含类型级错误映射为部分成功（保留 `success` 状态并附逐类型错误），把 `error` 映射为 `failed`。等待超时或断连由 broker 生成对应节点状态，不依赖边缘返回错误。

### 5. 任务状态与前端展示

控制面任务状态接口结构保持兼容，前端类型新增可选 `edge_nodes` 和 `edge_totals`。媒体同步设置页在控制面模式任务终态后：

- 保留现有控制面媒体类型结果表和总计表格，标签保持普通同步或重置模式专用标签。
- 新增“边缘节点”结果区，逐节点显示节点 ID、状态标签和每个请求媒体类型的关键计数。重置模式继续使用“已删除文件”“已删除记录”“已跳过”等标签，普通模式使用孤立文件和释放空间标签。
- 离线、超时、失败节点显示错误摘要和对应状态样式；部分成功节点仍展示各类型统计与错误。
- 边缘结果区仅在任务进入成功、失败或取消等终态且存在边缘节点明细时显示，排队和运行中继续遵守状态区域整体隐藏规则。
- 所有新增文案加入中文和英文 locale 文件；不新增未翻译硬编码文本。复用现有任务状态轮询和 WebSocket 完成通知，不引入新的前端轮询机制。

选择在现有结果表下方增加独立边缘节点区，而不是把节点结果混入控制面表格：可避免改变现有控制面总计列含义，也便于用户识别哪台节点失败或离线。

## Risks / Trade-offs

- [边缘节点清理耗时超过等待时限] → 默认等待时限设为 300 秒并允许测试注入较短时限；超时后控制面将节点标记为 `timeout`，不在当前任务中重试破坏性命令，避免重复删除。后续可通过独立状态查询或人工重新执行处理。
- [边缘结果到达时任务已超时] → broker 只接受当前任务等待表中的命令 ID，超时后移除等待项，迟到结果被忽略，不会覆盖终态。
- [删除期间与录像或快照写入竞争] → 维护与写入都通过各自存储锁协调；录像先封闭并关闭活动句柄再删除，快照删除在快照存储锁内完成，维护结束后继续写入新目录文件。
- [旧 outbox 条目在重置后重放] → 清除对应 outbox 记录和 `outbox_enqueued` 幂等状态，并在启动恢复时只依据剩余录像索引重建录像上报条目。
- [两个节点返回同一 command_id 或伪造结果] → 等待表按节点 ID 与命令 ID 关联并校验当前连接代次和命令名称，不匹配结果忽略。
- [边缘部分删除失败导致状态不一致] → 逐类型继续执行，结果记录错误；清除索引仅针对确认删除或不存在对应文件的分段，失败项保留在结果中供后续重试。
- [结果体积过大或泄露路径] → 节点结果按固定统计字段白名单归一化，错误摘要截断，不携带路径、URL 或密钥；报告 UI 只展示白名单字段。

## Migration Plan

- 无数据库迁移。控制面与边缘通过现有协议新增可选命令名称和结果字段，部署顺序为先升级控制面再升级边缘节点。
- 控制面在边缘节点未升级、不识别 `media_sync` 命令时会把该节点记录为 `failed`，但控制面清理仍完成并显示错误摘要。
- 回滚时可移除边缘命令下发和前端边缘结果区；边缘新增的批量删除接口不影响原有本地媒体接口与数据格式。

## Open Questions

无。
