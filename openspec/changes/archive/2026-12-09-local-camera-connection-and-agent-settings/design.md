# Design

## Context

本变更包含三条独立但共享基础设施的工作流：本机摄像头来源、摄像头连接信息编辑、OpenJiuwen 智能体设置。现有系统已经具备添加摄像头向导、摄像头配置写入、go2rtc restream、手机摄像头受限发布、本地视频循环生成、聊天 harness 契约和 skill 发现能力，因此本设计优先复用这些机制，而不是引入新的媒体栈或新的智能体框架。

关键现状：

- `web/src/components/settings/CameraWizardDialog.tsx` 按 `sourceType` 分支处理 `network`、`local_video` 和 `phone`，新增来源需要扩展类型、步骤和保存分支。
- `web/src/views/settings/CameraManagementView.tsx` 的 `CameraDetailsEditor` 目前只编辑 `friendly_name`、`webui_url`、`ui.dashboard` 和 `ui.review`。
- `myVision/api/config_write.py` 已经实现配置锁、完整校验、原子写入、打码路径恢复和失败回滚；`myVision/config/camera/updater.py` 已支持 ffmpeg 输入的热更新。
- `myVision/phone_camera/` 已实现空 go2rtc 流、restream 摄像头、短期发布凭据、WHIP 发布、在线状态和删除清理，浏览器摄像头可以复用其模型。
- `myVision/api/local_video.py` 已实现本地视频路径约束、探测、循环生成物和目录 manifest；连接信息编辑可以复用这些函数。
- `myVision/config/chat.py` 已有 `chat.harness` 和 `chat.skills`；`myVision/api/chat_harness.py` 已把 run 请求发送给 sidecar；sidecar 目前只从环境变量构建模型。
- `myVision/genai/agent_skills.py` 已实现 skill 发现根、来源和问题集合，但缺少面向管理界面的只读接口。

行为要求见 `specs/local-camera-source/spec.md`、`specs/camera-connection-info/spec.md`、`specs/chat-agent-settings/spec.md`，以及对 `chat-agent-harness` 和 `chat-agent-skills` 的增量要求。

## Goals / Non-Goals

**Goals:**

- 在现有向导中增加“本机摄像头”，覆盖服务器 V4L2 设备和当前浏览器摄像头两种模式。
- 用统一的后端编排完成来源探测、配置写入、go2rtc 更新、状态查询和失败回滚。
- 在编辑摄像头弹窗中展示并编辑关键连接信息，同时保护凭据和保留旧配置兼容性。
- 提供完整的 OpenJiuwen 管理界面，包括连接、模型、skill、运行参数、健康检查和探测。
- 保持现有网络摄像头、本地视频、手机摄像头和聊天回退路径不变。

**Non-Goals:**

- 不把手机摄像头改造成浏览器摄像头，也不移除现有手机配对流程。
- 不支持任意设备路径、任意 shell 命令、远程设备节点或非 V4L2 采集设备。
- 不在编辑弹窗中增删 ffmpeg 输入或修改输入角色；本次只编辑已有输入的连接地址。
- 不管理 sidecar 容器的部署、镜像升级、GPU 或模型供应商 SDK；模型仅支持 OpenAI 兼容接口。
- 不实现浏览器摄像头的 7x24 无人值守、后台采集、移动端锁屏推流或自动重连。
- 不重构本地视频的循环播放格式，也不改变现有本地视频的 5 秒间隔语义。

## Decisions

### D1. 以三个新能力加两个增量能力交付

新增 `local-camera-source`、`camera-connection-info` 和 `chat-agent-settings` 三个能力，分别对应来源、编辑弹窗和智能体设置。对 `chat-agent-harness` 只增加“run 级模型配置”要求，对 `chat-agent-skills` 只增加“管理界面读取发现结果”要求，不复制现有要求。

选择该结构是因为三项功能的验收边界不同，但共享配置写入和权限模型；放在同一个 change 中可以统一迁移、测试和回滚，拆成多个 change 会让同一批配置写入改动重复评审。备选方案“每项功能一个 change”被拒绝，因为会导致 `chat` 配置、API 规范和 e2e mock 数据重复修改。

### D2. 服务器设备通过受控 go2rtc 流转为 H.264

服务器设备摄像头不直接把 `/dev/videoN` 写进 Frigate 的 ffmpeg 输入。系统创建专用 go2rtc 流，流的生产者使用受控的 ffmpeg V4L2 采集命令，把设备画面编码为 H.264 并通过 RTSP 输出；摄像头配置使用 `rtsp://127.0.0.1:8554/<name>`、`preset-rtsp-restream` 和 `detect`/`record` 角色消费该 restream。这样 Live、检测和录像都走同一条已验证的 restream 路径。

设备枚举使用 `/sys/class/video4linux/videoN/name` 获取显示名，用 `VIDIOC_QUERYCAP` 判断是否为视频采集设备，用 ffprobe 获取分辨率、帧率和格式。枚举结果按设备路径缓存较短时间，避免每次刷新都阻塞。设备路径只接受 `^/dev/video[0-9]+$` 且必须仍在当前枚举集合内；不使用 shell 拼接，ffmpeg 参数以列表形式构造，设备路径作为独立参数传入。

选择 go2rtc 而不是让 Frigate 直接打开设备，是因为 go2rtc 已负责 restream、Live 和连接复用，且开发环境已经验证 V4L2 到 H.264 的路径。备选方案“直接 ffmpeg 输入 `/dev/videoN`”会让 Live 和检测各自打开设备，容易遇到设备独占和格式协商问题，被拒绝。

### D3. 浏览器摄像头复用手机摄像头的发布模型

浏览器摄像头创建时写入与手机摄像头相同的空 go2rtc 流和 restream 摄像头配置：`go2rtc.streams.<name>: None`、`cameras.<name>.ffmpeg.inputs[0].path = rtsp://127.0.0.1:8554/<name>`、`input_args = preset-rtsp-restream`、`roles = [detect, record]`、`live.streams = {"Stream 1": name}`。检测默认使用 1280x720@10，和手机摄像头保持一致，避免浏览器分辨率变化导致检测进程重启。

发布凭据复用现有 scoped 发布令牌的 JWT 签发和校验方式，以及 `X-Phone-Camera-Token` 请求头，但使用独立的 `local_camera_publish` scope 和独立状态文件，默认 10 分钟有效期。令牌只绑定一个摄像头，只能用于 `/api/go2rtc/webrtc?dst=<camera>`，不能访问管理接口。浏览器在开始发布前通过管理员接口获取令牌，令牌只保存在内存中，不写入 `localStorage`。

为避免把浏览器摄像头混入手机摄像头列表，本机摄像头使用自己的状态文件，不修改手机摄像头状态路径；认证中间件按 token scope 分派到对应状态校验。手机摄像头代码、状态文件和现有配对流程保持不变。

选择复用 JWT 和 WHIP 路径而不是新写一套媒体发布逻辑，是因为手机摄像头已经覆盖了 H.264 协商、发布会话、前台限制和清理。备选方案“为浏览器摄像头实现独立 WebRTC 服务”会引入第二套媒体路径和认证逻辑，被拒绝；备选方案“把浏览器摄像头写进手机状态文件”会让手机列表和配对语义混乱，也被拒绝。

### D4. 本机摄像头状态与连接信息元数据分开存储

新增 `/config/.local_camera_state.json`，记录由本机摄像头功能管理的设备摄像头和浏览器摄像头：

```json
{
  "version": 1,
  "cameras": {
    "front_door": {
      "kind": "device",
      "device": "/dev/video0",
      "created_at": "2026-12-09T10:00:00Z",
      "last_publish_at": null
    },
    "desk": {
      "kind": "browser",
      "created_at": "2026-12-09T10:05:00Z",
      "last_publish_at": "2026-12-09T10:06:12Z"
    }
  }
}
```

状态文件使用文件锁和原子替换，版本号用于未来迁移。删除摄像头时同时清理状态条目；启动时不主动删除配置中不存在的条目，而是在读取状态时忽略孤儿条目并记录警告，避免误删用户配置。设备占用的判断以状态文件中的 `kind=device` 条目为准，缺失状态时回退到读取 `go2rtc.streams` 的 `exec:` 源进行推断。

选择独立状态文件而不是给 `CameraConfig` 增加字段，是因为 `CameraConfig` 使用 `extra="forbid"`，新增字段会影响配置 schema、配置编辑器和所有已有摄像头。备选方案“把来源信息写进 camera 配置”需要更大的迁移面，被拒绝。

### D5. 连接信息由统一详情接口归一化

新增管理员接口 `GET /cameras/{camera}/connection`，返回归一化的连接详情：

- `source_type`: `network`、`local_video_file`、`local_video_directory`、`device`、`phone`、`browser` 或 `custom`。
- `upstream`: 上游源地址或路径，凭据打码。
- `inputs`: 每个 ffmpeg 输入的路径、角色、是否 restream、是否可编辑。
- `go2rtc_stream`: 流名和源类型，存在时返回。
- `webui_url`、`onvif_host`、`status`、`last_publish_at`。
- `capabilities`: 哪些字段可编辑、保存后是即时生效还是需要重启。

来源识别顺序：

1. 本机摄像头状态文件中的 `device` 或 `browser`。
2. 手机摄像头状态中的 `phone`。
3. 本地视频循环目录中的 `source.json`，记录管理员选择的源路径和来源类型。
4. ffmpeg 输入路径匹配 `rtsp://127.0.0.1:8554/<stream>` 且 `go2rtc.streams[<stream>]` 存在，按流源判断为网络或设备。
5. 本地绝对路径或 `file:` 输入，按文件或目录探测。
6. 无法识别时返回 `custom`。

本地视频循环目录新增 `source.json`，由创建和编辑流程写入，包含 `source_path`、`source_type`、`created_at`。旧目录来源已经有 `manifest.json` 的 `source_path`，直接读取；旧单文件来源从 `loop.ffconcat` 的第一个 `file` 条目推断。推断失败只影响展示，不阻止编辑弹窗打开。

原始凭据通过单独的 `GET /cameras/{camera}/connection/raw` 返回，仅在管理员显式点击显示时调用；响应设置 `Cache-Control: no-store`。普通详情接口只返回打码值。选择两个接口而不是在详情接口里返回可逆编码，是为了避免凭据随页面初始加载进入浏览器缓存或日志。

### D6. 连接编辑按来源类型走不同后端编排

新增 `PUT /cameras/{camera}/connection`，请求体使用按来源类型区分的载荷。后端根据当前来源和请求目标选择更新路径：

- **网络摄像头，go2rtc restream**：先检查 `go2rtc.streams.<stream>` 是否被其他摄像头引用。共享流 MUST 在详情中标为共享并列出引用摄像头，单摄像头弹窗 MUST 拒绝直接修改，避免静默影响其他摄像头；只有该摄像头独占的流才更新源地址，保留摄像头的 restream 输入，调用 `restart_go2rtc()`。如果源地址包含未修改的打码占位符，先从已保存配置解析原值。
- **网络摄像头，直接 ffmpeg 输入**：通过 `apply_config_set` 更新 `cameras.<name>.ffmpeg.inputs[index].path`，使用 `requires_restart=0` 和 ffmpeg 更新主题，让 `config.recreate_ffmpeg_cmds()` 热应用。
- **本地视频**：新增 `PUT /local_videos/cameras/{camera}/source`，复用 `validate_local_video_source`、`probe_local_video`、`prepare_local_video_loop` 和 `prepare_local_video_directory_loop`。只允许同类型替换；成功后更新摄像头输入、检测宽高和帧率，写入新的 `source.json`，清理旧生成物。失败时清理临时目录并保留旧配置。
- **服务器设备**：更新 `go2rtc.streams.<stream>` 的设备源，更新检测宽高和帧率，调用 `restart_go2rtc()`。设备冲突在写入前检查状态文件。
- **手机/浏览器**：返回 409 和只读原因，界面不显示编辑控件。

所有分支共用一个编排函数：先读取旧配置和旧状态，执行校验和预生成，再在文件锁内写入配置和状态，随后更新 go2rtc 或运行时配置；任一步失败时恢复旧 YAML、旧状态、旧生成物，并尽量重启 go2rtc 回到旧流。成功响应包含 `applied`、`restart_required` 和 `warnings`，前端据此显示状态。

选择专用连接接口而不是全部走通用 `config/set`，是因为 go2rtc 源更新、本地视频生成物重建和设备冲突检查不属于通用配置写入的职责。备选方案“让前端直接拼 `config/set`”会把编排和回滚逻辑放到浏览器，容易产生半完成状态，被拒绝。

### D7. 凭据打码复用现有路径恢复并扩展到 go2rtc 源

前端继续使用 `web/src/utils/credentialMask.ts` 的 `maskCredentials` 和 `isMaskedPath`。网络摄像头的直接 ffmpeg 输入复用 `config/raw_paths` 和 `_restore_masked_camera_paths`；go2rtc 源由连接详情接口返回打码值，保存时后端在 `merge_connection_source` 中检测打码占位符并从已保存的 `go2rtc.streams` 解析原值。

本地编辑弹窗的密码字段使用“已保存凭据”占位符。保存时如果字段仍为占位符，前端不提交该字段；后端也做兜底，遇到未修改占位符时保留原值。显式清除凭据使用独立按钮，提交空值并带 `clear_credential=true`，避免把普通空输入当成删除。

选择前后端双重保护，是因为连接信息可能被其他客户端或脚本提交，不能只依赖前端省略字段。备选方案“只做前端省略”在 API 直接调用时会覆盖密钥，被拒绝。

### D8. OpenJiuwen 配置模型采用可选模型覆盖加运行参数

扩展 `myVision/config/chat.py`：

- 新增 `ChatModelConfig`：`base_url`、`model`、`api_key: EnvString | None`。`None` 表示使用 sidecar 环境变量。
- 新增 `ChatRuntimeConfig`：`temperature`、`max_tokens`、`timeout_seconds`、`max_retries`。
- `ChatHarnessConfig` 增加 `model: ChatModelConfig | None = None` 和 `runtime: ChatRuntimeConfig = default_factory`。
- 校验规则：`model` 存在时 `base_url` 和 `model` 必填，`api_key` 必填；`runtime` 各字段使用范围约束。`model=None` 时保留现有环境变量行为。

选择可选嵌套模型而不是把字段平铺到 `ChatHarnessConfig`，是为了让“环境变量模式”和“myVision 配置模式”在配置层有明确边界，前端可以发送 `model: null` 清除覆盖。备选方案“始终有模型字段并用空字符串表示回退”无法区分“未配置”和“显式清空”，被拒绝。

### D9. run 负载增加模型与运行参数，sidecar 按指纹缓存

扩展 `docker/chat-agent/chat_harness/contract.py` 的 `CreateRunRequest`，增加可选的 `model` 和 `runtime` 两个对象。`HarnessClient._run_payload` 从 `config.chat.harness.model/runtime` 读取并发送；没有配置时发送 `None`，sidecar 使用环境变量。

sidecar 在 `driver.py` 中增加模型注册表：按 `provider + base_url + model + sha256(api_key) + temperature + max_tokens + timeout + max_retries` 生成缓存键，使用有界 LRU 缓存模型实例。缓存键和日志都不保存原始 API Key。并发 run 使用不同模型时，注册表按缓存键隔离；构建失败只影响当前 run。

新增 sidecar `POST /v1/model/probe`，接收同样的模型和运行参数，构建模型并返回成功或可读错误。Frigate 新增 `POST /chat/harness/probe` 代理该探测；探测不创建 run、不写配置、不记录密钥。`/healthz` 继续报告 sidecar 环境模型，状态接口另外报告 Frigate 配置模型来源。

选择按 run 下发而不是要求 sidecar 重启，是因为模型配置属于 Frigate 的管理界面，重启 sidecar 会中断正在进行的 run，且在多容器部署中难以协调。备选方案“写 sidecar 环境变量并重启容器”被拒绝。

### D10. 智能体设置使用自定义 React 视图，而不是 RJSF 表单

新增 `web/src/views/settings/ChatAgentSettingsView.tsx`，使用现有的 `SettingsGroupCard`、`Card`、`Input`、`Switch`、`Select` 和 `Button` 组件，分为连接、模型、skill、运行参数和状态五个区域。数据从 `useSWR("config")` 读取，保存走 `PUT /config/set`。模型密钥字段使用密码输入和“已保存”状态；连接测试、模型探测和 skill 刷新走独立管理员接口，不改配置。

在 `web/src/types/settings.ts` 的 `enrichments` 组增加 `integrationChatAgent`，在 `web/src/pages/Settings.tsx` 映射到新视图，并补充导航图标和翻译键。选择自定义视图而不是 RJSF 的 `createSectionPage("chat", "global")`，是因为该界面需要连接测试、模型探测、skill 多选和状态卡片，RJSF 无法自然表达这些交互。备选方案“先加 RJSF 分区，再逐步替换”会产生两套表单状态，被拒绝。

### D11. 后端新增管理员接口，复用现有权限与配置写入

新增接口：

- `GET /local_cameras/devices`、`POST /local_cameras/probe`、`POST /local_cameras/cameras`、`DELETE /local_cameras/cameras/{camera}`、`GET /local_cameras/cameras/{camera}`。
- `POST /local_cameras/cameras/{camera}/publish-token`、`DELETE /local_cameras/cameras/{camera}/publish-token`。
- `GET /cameras/{camera}/connection`、`GET /cameras/{camera}/connection/raw`、`PUT /cameras/{camera}/connection`。
- `PUT /local_videos/cameras/{camera}/source`。
- `GET /chat/harness/status`、`POST /chat/harness/probe`、`GET /chat/skills`。

所有接口使用 `Depends(allow_any_authenticated())` 和 `Depends(require_role(["admin"]))`。新增接口需要更新 `generate_api_auth_spec.py` 生成的 `docs/static/frigate-api.yaml`，不得手改生成文件。

选择按资源拆接口而不是一个万能端点，是为了让权限、请求模型和 OpenAPI 文档清晰；备选方案“全部塞进 `config/set`”无法表达设备枚举、探测和令牌签发，被拒绝。

### D12. 配置脱敏与配置写入扩展

在 `myVision/api/app.py` 的 `/config` 响应中，对 `chat.harness.model.api_key` 调用 `redact_credential`。在 `myVision/api/config_write.py` 中增加针对该字段的占位符处理：如果提交值等于 `REDACTED_CREDENTIAL_SENTINEL`，从已保存配置解析原值并移除该字段；如果无法解析，返回可读错误而不是写入占位符。现有 `_find_masked_update` 继续拦截其他未处理的打码值。

选择在后端处理而不是只依赖前端省略，是因为配置写入接口是公共入口，脚本和其他客户端也可能提交占位符。备选方案“只在 UI 层省略”无法保证 API 安全，被拒绝。

## Risks / Trade-offs

- [V4L2 设备权限和映射因部署环境差异很大] → 枚举接口区分“存在但不可读”和“不存在”，向导显示具体修复建议；后端测试使用 mock 设备节点，不依赖主机硬件。
- [设备被多个进程占用会导致采集失败] → 本机摄像头状态文件强制一个设备只对应一个托管摄像头；创建和编辑前检查冲突；失败时回滚。
- [go2rtc exec 采集会消耗 CPU 做 H.264 编码] → 默认使用较低分辨率和帧率，文档说明资源开销；不承诺硬件编码，后续可按需扩展。
- [浏览器 H.264 支持不一致] → 发布前检查 SDP 和 `setCodecPreferences`，只支持 VP8/VP9 时明确拒绝，不建立半成品会话。
- [浏览器摄像头不是 7x24 方案] → 向导和状态卡明确说明页面必须保持打开，页面隐藏即停止发布；不自动重连。
- [连接信息编辑可能破坏正在工作的摄像头] → 先校验和探测，再原子写入；网络探测失败允许显式确认；本地视频和设备失败不允许覆盖；任一步失败回滚。
- [本地视频编辑会重建生成物，耗时且占磁盘] → 在临时目录生成，成功后原子替换；失败清理临时目录；界面显示进度或至少显示处理中状态。
- [模型密钥可能通过日志或错误泄露] → 配置脱敏、保存占位符、探测错误清洗、sidecar 检查点不写密钥；新增测试覆盖日志和响应。
- [按 run 构建模型增加延迟] → 使用有界 LRU 缓存和指纹键；缓存未命中时才构建；探测和实际 run 使用同一构建路径。
- [MCP 监听地址修改需要重启] → 界面明确标注为高级设置并显示重启提示；保存后状态卡显示待重启。
- [i18n 键和生成文件容易漂移] → 只改源模型和 en/zh-CN 文案，运行 `generate_config_translations.py`、`generate_api_auth_spec.py` 和 `npm run i18n:extract:ci`。
- [变更范围较大] → 按能力拆分任务和测试，先完成后端契约和测试，再接前端；每阶段可独立验证。

## Migration Plan

1. **配置兼容**：新增 `chat.harness.model` 和 `chat.harness.runtime` 均为可选，旧配置解析后保持 `model=None`、使用 sidecar 环境变量。新增 `chat` 字段不改变现有配置键。
2. **状态迁移**：新增 `/config/.local_camera_state.json`，首次写入时创建。手机摄像头状态文件、令牌和配对流程保持不变；认证中间件新增 `local_camera_publish` scope 的分派，旧 `phone_publish` 令牌继续按原路径校验。
3. **本地视频元数据**：新创建和编辑的本地视频摄像头写入 `source.json`；旧目录来源读取现有 `manifest.json` 的 `source_path`，旧单文件来源从播放清单推断。推断失败只影响展示，不影响摄像头运行。
4. **API 与生成文件**：新增接口后运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`；新增配置字段后运行 `generate_config_translations.py` 更新英文配置翻译。
5. **sidecar 升级**：先升级 Frigate 后端和前端，再升级 sidecar 镜像以支持 run 级模型和 `/v1/model/probe`。未升级的 sidecar 会忽略未知字段或按现有环境变量工作；Frigate 在探测不可用时显示可读错误，不影响内置聊天回退。
6. **部署要求**：服务器设备模式需要把 `/dev/videoN` 映射进容器并授予视频设备权限；浏览器摄像头需要 HTTPS 或 localhost。文档在 `docker/chat-agent/README.md` 和摄像头设置文档中说明。
7. **回滚**：回滚代码后删除新增的 `local_camera_state.json` 和本机摄像头配置即可恢复；已有网络、本地视频和手机摄像头配置不受影响。模型配置回滚为 `model=None` 后继续使用 sidecar 环境变量。
8. **验证顺序**：后端单元/HTTP 测试 → sidecar 契约测试 → 前端组件测试 → e2e → 手工验收设备、浏览器和模型探测。
