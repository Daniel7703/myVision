# Design

## Context

见 `proposal.md` 的 Why。当前 `myVision/api/phone_camera.py` 创建流程按“状态、camera 配置、stream 必须同时不存在”做前置检查，`POST /phone_camera/{camera}/pairing` 只检查 camera 是否存在，因此状态文件与 `config.yml` 一旦漂移，重新配对会直接返回 409。现有 `add_phone_camera` 还会把任何同名 stream 都当作冲突，即使它只是失败创建留下的空 stream。

前端 `PhoneCameraPanel` 已经拿到 `configured` 字段，但列表和详情都没有使用它，所有条目都显示“重新配对”，失败时统一显示 `phoneCamera.pairError`。

## Goals / Non-Goals

**Goals:**

- 让 `POST /phone_camera/{camera}/pairing` 在状态存在、但 camera 配置或空 stream 缺失时自动补齐配置并签发配对码。
- 让创建接口能够复用失败创建留下的空孤儿 stream，避免误报名称冲突。
- 在配置漂移无法安全修复时返回稳定错误码，并让界面显示可操作原因。
- 用后端单元/接口测试和真实开发环境冒烟验证覆盖创建、配对、修复、删除。

**Non-Goals:**

- 不自动清理或删除状态文件中的条目；只有管理员明确删除时才清理。
- 不覆盖已存在的非手机摄像头配置或非空 go2rtc stream。
- 不在每次 `GET /phone_camera` 时写配置或重启 go2rtc。
- 不补齐 `zh-Hant` 缺失的整个 `phoneCamera` 命名空间；本次只维护 `en` 与 `zh-CN` 的新增 key。

## Decisions

### 1. 用幂等的 `ensure_phone_camera` 统一创建和修复

在 `myVision/phone_camera/config.py` 增加内部函数 `ensure_phone_camera(config_file, name, allow_existing_camera)`，在现有 `FileLock` 内完成：

- 读取原始 YAML。
- 如果 `cameras.<name>` 已存在：只有当 ffmpeg 输入指向 `rtsp://127.0.0.1:8554/<name>` 时才视为手机摄像头。`allow_existing_camera=False` 时抛出 `PhoneCameraExists`；修复模式则保留该 camera 不动。
- 如果 `go2rtc.streams.<name>` 已存在：只接受 `null`、空字符串、空列表或空字典。非空来源视为 `PhoneCameraConflict`。
- 只写入缺失的键：缺 camera 时写 `_camera_config(name)`，缺 stream 时写 `null`，空字符串/空列表规范化为 `null`。
- 写完重新解析 `FrigateConfig` 并验证两个键都存在；失败时用 `_restore` 回滚原始内容。
- 返回 `PhoneCameraRepairResult(config, old_raw, camera_added, stream_added)`。

`add_phone_camera` 改为调用 `ensure_phone_camera(..., allow_existing_camera=False)`，保持原有严格创建语义，但允许复用空孤儿 stream。新增 `repair_phone_camera` 调用 `ensure_phone_camera(..., allow_existing_camera=True)`。

选择这个方案而不是“删除后重建”，是因为删除会短暂移除 stream，可能中断其他配置或触发不必要的 go2rtc 重启；幂等补齐只写缺失键，失败窗口更小。

### 2. 重新配对只在需要时写配置和重启 go2rtc

`POST /phone_camera/{camera}/pairing` 的新流程：

1. 状态不存在：404。
2. 检查 `request.app.frigate_config.cameras` 与 `_streams(request)`。
3. 如果 camera 和空 stream 都存在：走原有 `issue_pairing_code`，不写文件、不重启。
4. 否则调用 `repair_phone_camera`：
   - 成功且 `stream_added` 为真：调用 `restart_go2rtc()`，让 go2rtc 重新加载新 stream。
   - 只补 camera 配置、stream 原本已存在：不重启 go2rtc。
   - 重启失败：用返回的 `old_raw` 恢复配置，返回 503 和 `phone_camera_repair_failed`。
5. `swap_runtime_config` 应用新配置；只有 `camera_added` 为真时发布 `CameraConfigUpdateEnum.add`。
6. 签发新的配对码，返回 `configured=True` 的 summary。

这样健康摄像头重新配对仍然只有状态文件写入，不会因为修复逻辑增加延迟。

### 3. 错误码和冲突边界

扩展 `_error(message, status_code, code=None)`，在响应中增加可选 `code`：

- `409 phone_camera_conflict`：名称已被非手机 camera 或非空 stream 占用，修复会覆盖用户配置。
- `503 phone_camera_repair_failed`：配置可写但 go2rtc 重启失败，已回滚配置。
- `500 phone_camera_repair_failed`：配置读写或解析失败。
- 现有 404/400/409 响应保持原 message，不强制加 code，避免影响现有客户端。

创建接口：

- 状态已存在仍返回 409，引导用户使用“修复并重新配对”。
- `cameras.<name>` 已存在仍返回 409。
- `go2rtc.streams.<name>` 为空时不再直接拒绝，交给 `add_phone_camera` 复用。
- 非空 stream 仍由 `PhoneCameraConflict` 转成 409。

### 4. 前端用 `configured` 区分修复和普通重新配对

`PhoneCameraSummary` 已有 `configured` 字段，不需要改响应结构。`PhoneCameraPanel`：

- 列表状态文案优先级：`!configured` → “配置缺失”；否则在线/从未推流/离线。
- 列表第二个按钮：已配置显示“配对”，未配置显示“修复配置”。
- 详情状态同样优先显示“配置缺失”，并展示一条说明：配置文件中缺少摄像头或视频流，修复会补齐并生成新配对码。
- 详情主按钮：已配置显示“重新配对”，未配置显示“修复并重新配对”。
- `handleRepair` 失败标题按 `selected.configured` 选择 `pairError` 或 `repairError`；成功标题选择 `rePairSuccess` 或 `repairSuccess`。
- 删除按钮始终保留，作为无法修复时的退路。

新增 locale key（en/zh-CN）：`notConfigured`、`repairConfig`、`repairConfigHint`、`repairError`、`repairSuccess`。`zh-Hant` 当前没有 `phoneCamera` 对象，继续使用英文回退，不在本次补齐。

### 5. 测试策略

- 新增 `myVision/test/test_phone_camera_config.py`：使用临时 YAML 验证缺 camera、缺 stream、空孤儿 stream、非空 stream 冲突、非手机 camera 冲突、重复修复幂等、失败回滚。
- 扩展 `myVision/test/http_api/test_http_phone_camera.py`：
  - 创建后手动删除 `cameras.phone` 并同步 `app.frigate_config`，重新配对应 200 且配置恢复。
  - 删除 camera 和 stream 后重新配对应重建两者并调用 `restart_go2rtc`。
  - `cameras.phone` 换成非手机配置时返回 409 和 `phone_camera_conflict`。
  - 只有空 `go2rtc.streams.phone` 时创建成功。
  - 重启失败时配置回滚。
- 扩展 `web/e2e/specs/phone-camera.spec.ts`：mock 一个 `configured:false` 条目，断言“配置缺失”“修复并重新配对”，点击后 mock 配对成功并显示配对码。
- 真实开发环境冒烟：重启后端加载新代码，先对现有 `phone` 残留调用配对接口验证修复，再删除该残留；随后用临时名称执行创建 → 配对 → 重新配对 → 删除，检查 `config.yml` 和状态文件无残留。

## Risks / Trade-offs

- [修复会复活管理员从配置中手工删除的手机摄像头] → 只有管理员点击“修复并重新配对”才触发，`GET` 不自动修改；删除操作始终可用。
- [go2rtc 重启失败后回滚可能覆盖并发配置修改] → 复用现有 `FileLock`，回滚窗口只覆盖一次 `restart_go2rtc` 调用；失败时返回明确状态，重试可继续。
- [把恰好指向 `127.0.0.1:8554/<name>` 的普通 camera 误判为手机摄像头] → 该路径是手机摄像头专用 restream 约定；若用户手工配置，修复只补缺失键、不覆盖已有 camera，风险可控。
- [空 stream 复用可能保留失败创建的旧 go2rtc 状态] → `add_phone_camera` 在写入后重新解析并验证 stream 存在；创建流程仍会重启 go2rtc。
- [前端只加 en/zh-CN 新 key，zh-Hant 仍显示英文] → 已知限制，本次以修复配对为目标；后续可单独补齐 zh-Hant 的 `phoneCamera` 命名空间。

## Migration Plan

1. 发布代码后重启后端，使新接口生效；无需迁移 `config.yml` 或状态文件格式。
2. 对现有 `phone` 残留执行一次“修复并重新配对”验证，确认 `cameras.phone` 被补齐、配对码可生成。
3. 验证后删除该测试残留，保持用户重新添加时的干净状态。
4. 回滚策略：恢复后端代码并重启；已补齐的 camera/stream 是合法配置，可继续使用，也可通过现有删除接口清理。

## Open Questions

无。创建与修复的边界、错误码、是否自动重启和前端文案均已在上述决策中确定。
