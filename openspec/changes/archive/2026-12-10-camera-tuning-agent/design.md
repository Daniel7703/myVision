# Design

## Context

聊天智能体目前只有 `set_camera_state` 能改摄像头实时开关，没有配置读工具，也没有健康观测工具。真正的配置写入口是 `PUT /config/set` 背后的 `apply_config_set`：它加 `FileLock`、原子替换 YAML、用 `FrigateConfig.parse` 校验、失败回滚、清理运行时状态并按 topic 热应用。`skip_save` 会走 `_config_set_in_memory`，只改内存并发布 ZMQ，不写盘。

现有可复用的调参闭环是 Motion tuner 与 debug-replay：前者用滑块实时改 motion 参数再落盘，后者用 `skip_save` 在内存中试验 detect/motion/objects 等分区。诊断数据来自 `/stats`、`/stats/history`、`/review`、`/review/summary` 与通知。MCP 工具调用有 15 秒超时，因此观测必须拆成多次短调用，不能在一次工具调用里等待长时间窗口。

本变更依赖 `chat-artifacts-and-preview-panel` 提供的产物登记表、存储与右侧面板。补丁作为一种产物呈现，管理员在面板中确认后落盘。

## Goals / Non-Goals

**Goals:**

- 让模型读取白名单配置与健康指标，基于数据提出参数调整。
- 在内存中安全试参，支持保留、丢弃与自动回滚。
- 把试参结果整理成可审阅、可应用的配置补丁。
- 应用前备份配置，应用时校验漂移并复用现有原子写入路径。
- 明确哪些字段可热应用、哪些需要重启。

**Non-Goals:**

- 不允许模型直接写 `config.yml`，也不允许模型直接调用 `/config/set`。
- 不允许调整 zones、masks、ffmpeg、record、live、onvif、凭据或 go2rtc 源。
- 不新增后台长期采样器，不改变现有 stats 采集频率。
- 不自动重启 Frigate，不自动应用补丁。
- 不做多摄像头批量调参或自动寻优算法；模型负责提出假设与解释。

## Decisions

### 1. 白名单、类型与上下界

白名单集中在 `myVision/genai/camera_tuning.py`，每项包含路径模式、类型、上下界与是否允许按标签展开：

| 路径 | 类型 | 范围 |
|---|---|---|
| `motion.threshold` | int | 1 到 255 |
| `motion.contour_area` | int | 1 到 10000 |
| `motion.improve_contrast` | bool | 无 |
| `detect.fps` | int | 1 到 10 |
| `detect.width` | int | 64 到 4096 |
| `detect.height` | int | 64 到 4096 |
| `objects.filters.<label>.threshold` | float | 0.0 到 1.0 |
| `objects.filters.<label>.min_score` | float | 0.0 到 1.0 |
| `objects.filters.<label>.min_area` | int/float | 0 到 24000000，或 0.0 到 0.99 |
| `objects.filters.<label>.max_area` | int/float | 0 到 24000000，或 0.0 到 0.99 |
| `review.alerts.cutoff_time` | int | 10 到 600 |
| `review.detections.cutoff_time` | int | 10 到 600 |

额外规则：`detect.width` 与 `detect.height` 必须同时出现或同时省略；`max_area` 不得小于 `min_area`；标签必须已存在于 `objects.filters`。路径解析拒绝 `..`、绝对路径与数组下标，避免借白名单写任意配置。

### 2. `get_camera_config`

工具接受 `camera` 与可选 `section`（`motion`、`detect`、`objects`、`review`）。返回：

```
{
  "camera": "front",
  "sections": {
    "motion": {"threshold": {"value": 30, "min": 1, "max": 255}, ...}
  }
}
```

只返回白名单叶子与范围；不返回 `mask`、`raw_mask`、`ffmpeg`、`onvif` 等字段。摄像头必须在 run 的 `allowed_cameras` 内。配置值来自 `request.app.frigate_config` 的当前运行时配置，因此试参后的读取能看到内存值。

### 3. `get_camera_health`

工具接受 `camera`、`window_minutes`（默认 15，1 到 1440）。返回当前 `/stats` 快照、窗口内 `/stats/history` 样本聚合、review 数量与检测器耗时：

```
{
  "camera": "front",
  "window_minutes": 15,
  "current": {"camera_fps":..., "process_fps":..., "skipped_pct":..., "dropped_pct":...,
              "detection_fps":..., "connection_quality":..., "reconnects_last_hour":...,
              "stalls_last_hour":..., "detector_inference_ms":...},
  "samples": [{"time":..., "camera_fps":..., "detection_fps":...}, ...],
  "reviews": {"total": 4, "alerts": 1, "detections": 3},
  "history_complete": true
}
```

历史不足时 `history_complete` 为 false，仍返回当前快照。实现只读现有 stats 与 review 数据，不起采样线程；15 秒 MCP 超时下，单次读取保持在毫秒级。review 计数按窗口过滤，不返回图像。

### 4. 试参登记与内存应用

新增进程内 `TrialRegistry`，按 `trial_id` 保存：

```
Trial(trial_id, run_id, conversation_id, camera, baseline, applied, created_at, expires_at)
```

- `apply_camera_trial(camera, changes)`：要求 admin；校验白名单与范围；若该 run 中该摄像头已有活跃试参则拒绝；从当前运行时配置抓取每个变更路径的旧值作为 `baseline`；调用 `_config_set_in_memory` 对应的内存更新逻辑（必要时抽成可复用函数），不写 YAML；返回 `trial_id`、基线、应用值与过期时间。
- 同一 run 可对不同摄像头各有一个试参；每个摄像头最多一个。
- 试参最长存活时间由 `chat.camera_tuning.trial_timeout_minutes` 配置，默认 30 分钟，范围 1 到 240。

内存应用沿用 `skip_save` 路径的分区更新、ZMQ 发布与 detect 刷新行为。基线只存在内存，不写 `.runtime_state.json`。

### 5. 结束与回滚

- `end_camera_trial(trial_id, decision)`：`discard` 用基线值再次走内存更新，恢复原配置；`keep` 仅把试参标记为保留，内存值不变，供 `create_config_patch` 使用。
- run 终止时，内置循环与 harness 路径都在 `finally` 或终态处理里调用 `rollback_trials_for_run(run_id)`，逐个恢复基线并清理登记。
- 过期采用惰性检查：每次试参相关工具调用先清理过期项并回滚。不新起后台线程。
- Frigate 重启会丢内存试参，YAML 从未被修改，因此天然回到持久配置。

### 6. 补丁产物

`create_config_patch(camera, changes, rationale, observations)`：

- 要求 admin、活跃会话与摄像头权限；校验白名单。
- 从当前运行时配置读取每个路径的 `before`，从 `changes` 取 `after`；若与活跃试参值不一致，以当前运行时值为准并在响应中说明。
- 生成 YAML 正文与结构化预览，预览包含 `category: "config_patch"`、`camera`、`changes`、`baseline`、`observations`、`requires_restart`、`restart_fields`、`status: "pending"`。
- 通过变更 A 的产物存储登记为 `kind: "yaml"`，文件路径由存储层生成；`message_id` 由当前回合绑定。
- 补丁创建不写 `config.yml`；失败不留下登记行或文件。

### 7. 重启要求映射

后端维护白名单字段到热应用能力的映射，来源与前端 `web/src/utils/configUtil.ts` 的 `cameraUpdateTopicMap` 和 `section-configs/*.ts` 的 `restartRequired` 对齐：

- 可热应用：`motion.*`、`objects.filters.*`、`review.*`（通过对应 topic 下发）。
- 需要重启：`detect.width`、`detect.height`；`detect.fps` 按当前 detect 分区实现标注，若运行时无法安全重建则在补丁中标注需要重启。

补丁的 `requires_restart` 为任一字段需要重启；`restart_fields` 列出具体路径。应用端点把该值传给 `apply_config_set` 的 `requires_restart`，面板显示提示，但不会自动重启。

### 8. 应用端点与备份

新增 `myVision/api/camera_tuning.py`，路由 `POST /camera_tuning/patches/{artifact_id}/apply`：

1. 读取产物并确认属于当前会话；要求 admin 与摄像头权限。
2. 解析补丁 `changes`，逐项比较当前运行时配置与补丁 `before`；任一不一致返回 409，列出漂移路径。
3. 拒绝已应用或已作废的补丁。
4. 调用 `apply_config_set(request, body, backup=True)`。`backup=True` 时在 `FileLock` 内、写盘前把 `config.yml` 复制为 `config.yml.bak.<UTC 时间戳>`，保留最近 5 份；复制失败则中止，不写配置。
5. 成功后把补丁预览状态改为 `applied`，记录 `applied_at`、`applied_by`、`backup_path`；更新失败只记日志并返回成功与警告，因为配置已经落盘。
6. 失败时 `apply_config_set` 自身保证不写部分结果，备份保留。

`apply_config_set` 增加内部关键字参数 `backup`，不改变现有 HTTP 语义；只有调参端点传 `True`。

### 9. `set_camera_state` 修正

工具枚举从 `record` 改为 `recordings`，与 `dispatcher._camera_settings_handlers` 对齐。枚举只包含实时开关类键，不包含 `motion_mask`、`object_mask`、`zone` 等子命令 topic；handler 收到这些值时返回可读错误，说明调参工具不支持结构性分区。现有受支持开关的行为不变。

### 10. 调参 skill

新增 `skills/camera-tuning/SKILL.md`，front matter 含 `name: camera-tuning` 与描述。正文规定：

1. 先 `get_camera_config` 了解当前值，再 `get_camera_health` 采基线。
2. 一次只改一个分区或一组相关字段，说明假设。
3. `apply_camera_trial` 后等待一段时间，反复 `get_camera_health` 采样。
4. 效果不好立即 `discard`；有效则 `keep` 并 `create_config_patch`。
5. 补丁必须由管理员在面板中应用，模型不得声称已落盘。
6. 禁止触碰 zones、masks、ffmpeg、record、live、onvif 与凭据。

skill 只读，不需要执行工具。

### 11. 前端补丁面板

复用变更 A 的 `ChatArtifactPanel`。当 `preview.category === "config_patch"` 时：

- 表格展示路径、变更前、变更后、理由。
- 展示观测摘要与 `requires_restart` 提示。
- 管理员可见「应用补丁」按钮；点击调用应用端点，成功后状态变为已应用并显示应用时间与备份文件名。
- 失败显示后端错误并保持 pending；漂移错误要列出路径。
- 非管理员只读预览，不显示应用按钮。
- 所有文案走 `views/chat` 命名空间。

## Migration Plan

无数据库迁移；补丁复用变更 A 的 `ChatArtifact` 表。新增配置节 `chat.camera_tuning` 默认关闭试参工具？不关闭，但工具仍要求 admin。上线顺序：先发布变更 A，再发布本变更，确保补丁产物可登记与展示。旧配置无需迁移。

## Risks / Trade-offs

- [Risk] 内存试参会短时改变真实摄像头的检测行为 -> admin 限制、单摄像头单试参、30 分钟上限与 run 终止自动回滚。
- [Risk] 补丁生成后配置被其他管理员改动 -> 应用前逐项漂移检查，冲突返回 409。
- [Risk] 备份文件占满磁盘 -> 只保留最近 5 份，复制失败即中止应用。
- [Risk] 重启映射与前端不一致 -> 后端显式映射并加测试，补丁始终展示 `restart_fields`。
- [Risk] 健康历史不足导致误判 -> 返回 `history_complete: false`，skill 要求模型说明数据不足。
- [Risk] 补丁预览与应用值不一致 -> 应用时以补丁记录为准并再次校验，漂移即拒绝。
