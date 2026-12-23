# Design

## Context

本地视频摄像头当前由 `myVision/api/local_video.py` 创建：除了写入 `cameras.<name>`，还会生成同名 `go2rtc.streams`，为不安全文件名创建符号链接别名，并在配置写入后调用运行中的 go2rtc 接口即时添加流。这个实现把本地视频的创建与 go2rtc 生命周期绑定在一起。参见 `proposal.md` 的 Why。

当前运行环境还有两个约束：

- `live.streams` 指向不存在的 go2rtc 流时，配置加载不会失败。`verify_valid_live_stream_names` 会返回 `ValueError`，但调用方目前忽略返回值，所以本地视频保留 `live.streams` 映射仍然可用。
- 前端通过 `isRestreamedStream` 判断是否存在同名 go2rtc 流；不存在时走内置 jsmpeg，jsmpeg 由 Frigate 输出进程直接提供，不依赖 go2rtc。

## Goals / Non-Goals

**Goals:**

- 本地视频创建只写摄像头配置，不写 `go2rtc.streams`，不调用运行中的 go2rtc。
- 保留 `live.streams` 映射，使 Live 页面在没有同名 go2rtc 流时使用内置 jsmpeg。
- 删除只为 go2rtc 服务的别名、重名检查和 preview 响应字段，简化创建链路。
- 保持路径约束、探测、摄像头重名冲突和配置写入失败处理不变。
- 用测试锁定“没有同名 go2rtc 流也能加载配置并展示 Live”的现有行为。

**Non-Goals:**

- 不删除、覆盖或迁移用户已有的同名 go2rtc 流。
- 不改变网络摄像头向导写入 go2rtc 的流程。
- 不改变全局 `verify_valid_live_stream_names` 的校验策略。
- 不新增 jsmpeg 之外的内置播放方式，也不引入新的转码或音频能力。
- 不做数据库迁移。

## Decisions

### 只生成摄像头配置

`build_camera_config` 去掉 `go2rtc_source` 参数，只返回 `{"cameras": {name: camera}}`。摄像头条目继续包含循环 ffmpeg 输入、`detect`/`record` 角色、探测得到的检测分辨率和帧率，以及 `live.streams: {"Stream 1": name}`。

保留 `live.streams` 而不是完全移除，是因为 Live 页面用它选择播放器名称；没有同名 go2rtc 流时前端会自动回落到 jsmpeg。完全移除会让 Live 依赖默认补全逻辑，行为不够明确，也不利于测试断言。

备选方案：继续写 `go2rtc.streams` 但跳过运行中接口调用。这样虽然能减少即时失败，但仍会修改用户的 go2rtc 配置，和“不设置 go2rtc 视频流”的请求冲突，因此拒绝。

### 创建流程移除 go2rtc 分支

`create_local_video_camera` 保留以下顺序：校验摄像头名称、检查摄像头重名、校验路径、探测视频、生成配置、`apply_config_set` 写入。删除：

- 同名 go2rtc 流重名检查。
- `prepare_go2rtc_source` 和别名创建。
- 配置写入失败时的别名清理。
- `camera_api.go2rtc_add_stream` 调用。

响应改为 `{success, name, path, restart_required, message}`，不再包含 `preview_ready` 和 `warning`。这是有意的契约简化：创建成功与否不再取决于 go2rtc 是否可达，前端也不应再展示“预览未就绪”的误导性提示。

备选方案：保留 `preview_ready: true` 以兼容旧前端。这样会让字段语义变成恒真，掩盖行为变化，故不采用；前端和文档在同一个变更中同步更新。

### 删除仅服务于 go2rtc 的辅助代码

删除 `LocalVideoGo2rtcSource`、`prepare_go2rtc_source`、`remove_created_alias`、`is_safe_go2rtc_path`、`_UNSAFE_GO2RTC_PATH_CHARS`、`_go2rtc_streams` 及不再使用的 imports。删除前先用全仓搜索确认没有其他调用方；测试中的相关用例一并删除或改写。

备选方案：保留这些函数但不再调用。这会留下死代码和误导性的符号链接目录约定，增加后续维护成本，故不采用。

### Live 预览使用内置 jsmpeg

本地视频摄像头在没有同名 go2rtc 流时，Live 页面使用内置 jsmpeg。jsmpeg 直接读取摄像头输出，不经过 go2rtc；它适合本地视频的循环预览，但分辨率和帧率受输出进程限制，且没有音频。需要 MSE、WebRTC 或音频的用户可以自行在 go2rtc 中配置同名流；Frigate 不会修改它，前端发现该流后可以继续使用。

备选方案：禁止本地视频使用 Live。这样会破坏现有功能和测试视频的演示价值，且用户没有要求移除 Live，故不采用。

### 配置校验保持现状并加回归测试

本次不修改 `verify_valid_live_stream_names` 的全局行为。当前调用方忽略其返回值，所以没有同名 go2rtc 流时配置仍可加载。设计上接受这一现状，并增加一个回归测试：用本地视频生成的摄像头配置加载 `FrigateConfig`，在 `go2rtc.streams` 不含该名称时断言加载成功且 `live.streams` 保留。

备选方案：把该校验改成可配置或对本地视频豁免。这样会扩大变更范围，影响所有摄像头类型，超出本次请求，故不采用。

### 已有数据与回滚

不清理已有 go2rtc 流，也不迁移数据库。已有本地视频摄像头继续工作；新建摄像头不再产生新的 go2rtc 配置。回滚只需恢复代码和前端字段，不需要数据修复。

## Risks / Trade-offs

- [jsmpeg 画质和帧率受限，且无音频] → 在文档和向导提示中说明；需要更高画质或音频时由用户自行配置同名 go2rtc 流。
- [删除 `preview_ready` 是响应契约的破坏性变更] → 同一变更内更新前端类型、向导逻辑、e2e 和文档；不保留恒真字段。
- [依赖“缺少 go2rtc 流不导致配置失败”的现状] → 增加 `FrigateConfig` 加载回归测试，防止未来收紧校验时无声破坏本地视频。
- [同名 go2rtc 流可能被前端优先使用] → 系统不修改、不删除它；文档说明这是用户管理的流，行为与普通摄像头一致。
- [删除辅助函数可能遗漏调用方] → 删除前全仓搜索，运行 targeted unittest、ruff 和 mypy。

## Migration Plan

1. 部署后端和前端改动；无需数据库迁移。
2. 新建本地视频不再写 go2rtc；已有摄像头和已有 go2rtc 流保持不变。
3. 验证没有同名 go2rtc 流时配置可加载、Live 使用 jsmpeg。
4. 回滚时恢复代码即可；已写入的摄像头配置不需要修改。

## Open Questions

无。
