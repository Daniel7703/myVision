# Design

## Context

动机见 `proposal.md` 的 Why。本设计只解决“怎么做”，行为契约见 `specs/brand-camera-provider/spec.md` 与 `specs/camera-connection-info/spec.md`。

实现必须落在以下现有结构上，而不是新建并行设施：

- 取流与 restream：go2rtc 已负责全部实时流中转。`docker/main/rootfs/usr/local/go2rtc/create_config.py` 从配置的 `go2rtc` 段整体生成 `/dev/shm/go2rtc.yaml`，不枚举段内键，因此 `go2rtc.streams` 与 `go2rtc.xiaomi` 这类账号段都是原样透传；`go2rtc` 段对应的 `RestreamConfig` 是 `extra="allow"`，账号映射靠透传生效。`myVision/util/services.py` 的受限源检查只覆盖 `streams` 与 `ffmpeg`、`ngrok`、`exec`、`echo` 段，不会校验账号段。
- 配置写入：`myVision/api/config_write.py` 的 `apply_config_set` 已经实现文件锁、`update_yaml_file_bulk` 批量写入、`FrigateConfig.parse` 全量校验、校验失败回写旧配置、掩码值恢复（`REDACTED_CREDENTIAL_SENTINEL`）以及 go2rtc 受限源检查（`_restricted_go2rtc_response`）。写入是就地覆盖，安全性来自文件锁加失败回滚，而不是临时文件替换。`myVision/api/camera_connection.py` 的保存分支就是调用它再 `restart_go2rtc()`，失败时用第二次 `apply_config_set` 回滚。
- 凭据脱敏：`myVision/api/app.py` 在 `GET /api/config` 里对 `go2rtc.xiaomi` 账号逐个调用 `redact_credential`；`myVision/util/config.py` 与 `myVision/const.py` 提供掩码常量；`apply_config_set` 会丢弃等于哨兵值的更新，因此未修改的掩码天然表示“保持原值”。
- 来源识别：`myVision/api/camera_connection.py` 的 `_resolve_source` 按“本机摄像头状态文件 → 手机摄像头状态 → 本地视频元数据 → restream 流源类型 → 直连网络输入 → 本地路径 → custom”的顺序判定来源，`_capabilities` 与 `_connection_target` 据此决定可编辑能力。`_stream_source_type` 只识别 `exec:`、`rtsp/rtsps/http/https` 与空流，其他 scheme 一律归为 custom 并变成只读；`_validate_network_source` 也只接受这四种网络协议。
- 托管来源的既有范式：`myVision/local_camera/` 与 `myVision/phone_camera/` 都用“状态文件 + go2rtc 流 + 消费本地 restream 的摄像头配置”实现来源隔离，并各自提供 `restart_go2rtc()`。
- provider 注册的既有范式：`myVision/genai/__init__.py` 用“枚举键 → 客户端类 + 装饰器注册 + 插件目录”的方式维护 provider 注册表，`myVision/detectors/detector_types.py` 用子类发现。两者都可参考，但前者更接近本变更需要的“能力与约束可查询”。
- 媒体管理：`myVision/util/media.py` 提供 `sync_exports`、`reset_exports`、`reset_all_media` 等同步与重置能力，导出文件由 `Export` 记录引用；`myVision/api/media_auth.py` 为 nginx `auth_request` 提供按摄像头的授权判定，新增媒体根目录必须在这里分类，否则受限角色会被判为 `UNRESOLVED_MEDIA`；`myVision/api/auth.py` 的 `require_role` / `require_camera_access` 负责接口级授权。

三条硬约束直接决定方案形状：

1. `apply_config_set` 会拒绝新增 `exec:`、`echo:`、`expr:` 源以及未声明的 `${VAR}` 占位符，因此品牌 provider 不能依赖任意 exec 流源。
2. `CameraConfig` 使用 `extra="forbid"`，把品牌绑定写进摄像头配置会波及配置 schema、配置编辑器与全部已有摄像头。
3. 连接信息把非网络 scheme 的 go2rtc 流判为 custom 且只读，因此品牌来源必须由显式状态识别，不能依赖流源推断。

## Goals / Non-Goals

**Goals:**

- 用一个显式注册表承载“支持哪些品牌、各自支持哪些能力、有哪些约束”，让拒绝原因可读、可测试。
- 账号凭据类型化、默认脱敏，并且与现有掩码/恢复语义完全一致，不新增脱敏逻辑分支。
- 品牌摄像头的实时流只走 go2rtc，配置只走 `apply_config_set`，不新增写入路径与取流通道。
- 事件片段进入现有导出媒体类型，复用同步、重置、删除与按摄像头授权。
- 连接信息把品牌来源作为一等来源类型展示与编辑，且不破坏现有来源推断。

**Non-Goals:**

- 不实现后台自动刷新短期流源的循环任务；短期源只在约束中声明有效期，并在重新保存绑定时重新解析。
- 不做事件片段的周期性自动拉取或云端录像全量同步，片段按管理员触发拉取。
- 不实现品牌摄像头的云端告警订阅、推送回调或双向控制（云台、隐私模式、固件升级）。
- 不引入品牌私有 SDK 的进程级依赖（独立虚拟环境、独立容器、独立端口）；provider 在 Frigate 进程内以受控方式调用官方或文档化本地接口。
- 不做逆向、抓包重放、网页抓取或任何未授权访问。
- 不新增对外 WebSocket 主题，provider 状态只通过管理接口与连接信息呈现，因此不需要在 `myVision/comms/ws.py` 里新增主题分类。
- 不改动现有网络摄像头、本地视频、本机设备、手机与浏览器摄像头的行为。

## Decisions

### D1. 交付结构：新增能力 + 连接信息增量

新增 `brand-camera-provider` 能力；对 `camera-connection-info` 使用 1 个 MODIFIED（来源类型枚举必须包含品牌来源，否则归档后主规范仍会把品牌摄像头归入“自定义来源”）加 4 个 ADDED（展示、绑定编辑、凭据打码与显式显示、共享流保护）。

备选方案“全部用 ADDED”被拒绝，因为主规范对来源类型的列举是规范性枚举，新增来源类型属于既有要求的行为变化；备选方案“把品牌展示规则塞进新的独立能力”也被拒绝，因为编辑弹窗的来源判定与能力开关都在 `camera_connection.py` 一处维护。

### D2. 显式 provider 注册表 + 能力与约束声明

注册表是模块内的静态声明，每个 provider 条目包含：标识、显示名、能力集合（发现、实时流、事件片段）、发现作用域（账号或局域网）、凭据字段定义、接口来源（官方云接口或厂商文档化本地接口）、约束元数据（支持型号或固件范围、必需版本、网络要求、能力缺口、已知限制）。注册表同时驱动后端校验与前端展示。实现上参考 `myVision/genai/__init__.py` 的“键 → 客户端类”结构，但保持静态显式声明：注册表内容在启动时确定，未注册的 provider 一律拒绝。

备选方案“运行时探测能力”被拒绝，因为它无法在接入前展示约束，也会让“能力缺失”退化成超时或空结果；备选方案“按品牌写 if/else 分支”被拒绝，因为新增品牌会散落到校验、API、界面多处；备选方案“插件目录自动发现”被拒绝，因为隐式发现会让受支持品牌集合取决于部署内容，无法保证“未注册即拒绝”的可读语义。

### D3. 账号配置放在新的顶层 `brand_cameras` 段，凭据类型化

新增顶层配置段 `brand_cameras.accounts.<account_id>`，字段为 `provider`、类型化凭据字段（按 provider 声明，例如用户名、密码、令牌、区域或主机）。敏感字段使用现有 `EnvString` 语义，允许用环境变量引用避免明文落盘。`GET /api/config` 对每个凭据字段调用 `redact_credential`，掩码常量沿用 `REDACTED_CREDENTIAL_SENTINEL`，因此 `apply_config_set` 的“未修改掩码保持原值”无需新增逻辑。

备选方案“仿照 `go2rtc.xiaomi` 把账号塞进 `go2rtc` 段”被拒绝：`RestreamConfig` 是 `extra="allow"` 透传，无法提供字段级校验与类型化凭据，且凭据会被写进 go2rtc 配置文件；品牌账号只需要在解析流源时被 provider 使用，不需要出现在 go2rtc 配置里。

### D4. 实时流只写非受限 go2rtc 流源，摄像头消费本地 restream

provider 负责把账号与设备解析成 go2rtc 可直接消费的流源（官方或文档化本地接口给出的网络地址，或 go2rtc 原生的品牌 scheme），写入 `go2rtc.streams.<name>`；摄像头配置消费 `rtsp://127.0.0.1:8554/<name>`，使用 restream 预设并带 `detect` 与 `record` 角色，与本机摄像头、手机摄像头保持一致。接入与编辑都通过 `apply_config_set` 写入，再调用 `restart_go2rtc()`，失败时用第二次 `apply_config_set` 写回旧值并重启。

“只提交变更字段”沿用现有连接信息分支的做法：绑定与已保存值相同时直接短路返回，不发起写入；现有代码没有通用 diff 助手，本变更也不新增一个。

备选方案“provider 自己生成 `exec:` ffmpeg 源”被拒绝：`apply_config_set` 的受限源检查会直接拒绝，除非放开任意 exec 开关，这会扩大攻击面；备选方案“绕过 go2rtc 直接给 ffmpeg 输入”被拒绝：会形成第二条取流通道，Live、检测、录像各自建连。

### D5. 品牌绑定存放在独立状态文件，来源识别优先读取

新增 `/config/.brand_camera_state.json`，记录每个品牌摄像头的账号标识、provider、设备标识、go2rtc 流名、创建时间和最近错误。实现复用 `myVision/local_camera/state.py` 的加锁写入、原子替换、版本号与孤儿条目忽略模式。`_resolve_source` 在本机与手机状态之后、restream 推断之前读取品牌状态，命中时返回品牌来源类型；未命中时保持现有推断与 custom 兜底。

备选方案“写进摄像头配置”被拒绝（`extra="forbid"` 迁移面过大）；备选方案“只靠 go2rtc 流源推断”被拒绝：品牌流源常常就是普通网络地址，会被误判为网络摄像头，而且推断不出账号与设备标识。

### D6. 连接信息扩展为“绑定编辑”而非“地址编辑”

`_capabilities` 增加品牌分支：允许编辑上游绑定（账号与设备），不提供自由输入的上游地址字段；`requires_restart` 为真，因为需要重载 go2rtc。`PUT /cameras/{camera}/connection` 增加品牌分支，保存时重新解析流源并写入 `go2rtc.streams.<name>`，保留输入角色，失败回滚。凭据显示与隐藏复用现有 `GET /cameras/{camera}/connection/raw`（仅管理员、`Cache-Control: no-store`），共享流保护复用 `_stream_references`。

来源类型是后端、前端与文案三处硬编码的联合体，必须同步扩展：`camera_connection.py` 的 `_resolve_source`、`_stream_source_type`、`_capabilities`、`_connection_target`，`web/src/types/cameraConnection.ts` 的 `CameraConnectionSourceType`，`web/src/components/settings/connection/CameraConnectionSection.tsx` 的来源分支，以及 `web/public/locales/en/views/settings.json` 中 `cameraManagement.connection.sourceTypes.*`。

### D7. 事件片段落入现有导出媒体类型

片段下载到 `EXPORT_DIR`（路径由 `export_video_path` 生成）并登记 `Export` 记录，使其与普通导出共享同一套生命周期：`sync_exports` 的孤儿清理、`reset_exports` 与 `reset_all_media` 的重置、导出接口的删除与下载，以及 `myVision/api/media_auth.py` 与 `require_camera_access` 的按摄像头授权。因为不新增媒体根目录，`media_auth` 的 URI 分类与 nginx 静态目录都不需要改动。下载中断或 provider 报错时删除部分文件且不登记记录，避免出现“已登记但不可用”的媒体。

备选方案“新建品牌片段目录”被拒绝：它会绕过媒体同步的孤儿清理与重置保护，等于第二条媒体管理路径；备选方案“写入录像目录”被拒绝：录像由 Frigate 自己的录像管线与保留策略管理，混入云端片段会污染保留语义。

### D8. 失败分类、凭据清洗与故障隔离

provider 调用只在请求内同步执行并带超时，不在检测或录像进程内调用；异常只写入该账号与摄像头的最近错误状态（状态文件与连接信息 `status`），不影响其他摄像头。失败原因归类为认证失败、网络不可达、账号下无设备、能力不支持、约束不满足、解析失败，错误消息经过清洗，不包含 URL 用户信息、密码、令牌或密钥。

### D9. 只承诺官方或文档化接口，能力缺失显式报告

注册表里的接口来源与版本约束是准入条件。不满足约束时在接入前提示并拒绝把该摄像头显示为可正常接入；接口不可用或功能缺失时返回可读原因，不返回空结果或模拟数据。规范与任务不固化任何品牌的私有传输细节。

### D10. 前端沿用现有向导与连接信息区域

`web/src/components/settings/CameraWizardDialog.tsx` 的 `sourceType` 分支新增品牌来源，步骤为“选 provider → 填账号凭据 → 发现并选择设备 → 命名与确认”；`CameraManagementView` 的连接信息区域新增品牌展示与绑定编辑。所有用户可见字符串走 `t()`，并同步 `web/public/locales/en` 与 `zh-CN`。

## Risks / Trade-offs

- [Risk] 品牌官方接口变更、限流或下线，导致发现与取流失败 → Mitigation: 能力与约束声明、版本约束、可读失败原因、故障隔离；只承诺官方或文档化接口，不做逆向兜底。
- [Risk] 解析出的流源是短期有效地址，过期后摄像头离线 → Mitigation: 接入前展示有效期约束；保存绑定时重新解析；离线时显示可读故障状态；本变更不实现后台自动刷新，后续可作为独立变更补充。
- [Risk] 凭据通过配置接口、日志、错误消息或导出泄露 → Mitigation: 复用 `redact_credential` 与掩码哨兵，错误消息清洗，并新增断言“响应与日志不含明文凭据”的测试。
- [Risk] 事件片段绕过媒体管理或按摄像头授权 → Mitigation: 只写导出媒体类型并登记记录，访问控制复用 `media_auth` 与现有角色校验，新增越权访问测试。
- [Risk] 新增来源类型破坏现有来源推断 → Mitigation: 品牌状态优先级明确且仅在状态命中时生效，无状态时保持现有推断与 custom 兜底，并为现有来源类型补回归测试。
- [Risk] 品牌流源被 go2rtc 受限源检查拒绝 → Mitigation: 只写非受限源（网络地址或 go2rtc 原生 scheme），不使用 `exec:`、`echo:`、`expr:` 与未声明的 `${VAR}`；接入前用现有写入路径预检。
- [Risk] provider 模块自行写 YAML 形成第二条写入路径 → Mitigation: 明确禁止，provider 只产出配置数据，写入统一走 `apply_config_set`。
- [Trade-off] 片段按需拉取而非自动同步 → 代价是管理员需要手动触发，收益是不引入新的后台任务、调度与配额治理。

## Migration Plan

1. 无数据迁移：新增配置段与状态文件都是可选的，缺省时系统行为与现状一致。
2. 上线顺序：配置模型与脱敏 → provider 注册表与约束 → 发现与接入接口 → 连接信息品牌分支 → 事件片段拉取 → 前端向导与连接信息界面。
3. 生成的产物必须同步：新增配置字段后运行 `python3 generate_config_translations.py`；新增或修改接口后运行 `python3 generate_api_auth_spec.py` 并用 `--check` 校验。
4. 回滚：删除 `brand_cameras` 配置段与品牌状态文件即可恢复原状；已创建的品牌摄像头需要先删除，其 go2rtc 流与摄像头配置是普通配置项，可通过现有删除流程清理。

## Open Questions

- 首批 provider 的具体品牌与各自接口形态（是否全部为云接口、是否需要额外依赖）尚未确定。该选择不改变能力契约与任务拆分，只影响注册表条目与约束文案。
- 是否需要为短期流源增加后台自动刷新，可以在后续独立变更中决定，本变更按“重新保存绑定时重新解析”交付。
- 事件片段是否需要周期性自动拉取与配额上限，同样可以在后续变更中决定。
