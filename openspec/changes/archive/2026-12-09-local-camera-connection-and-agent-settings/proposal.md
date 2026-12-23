# Proposal

## Why

当前添加摄像头向导只提供网络摄像头、本地视频和手机摄像头三种来源，无法直接使用运行 myVision 的服务器上的 USB/内置摄像头，也无法使用打开设置页的电脑浏览器摄像头。摄像头创建后，编辑弹窗只能修改友好名称、WebUI 地址和少量 UI 开关，管理员看不到 RTSP 地址、本地视频路径、go2rtc 流名等关键连接信息，也无法在弹窗内修正这些信息。

聊天智能体方面，仓库已经包含 openjiuwen sidecar 和 `chat` 配置模型，但所有设置都要手工编辑 YAML；模型供应商、API Key 和运行参数只能通过 sidecar 环境变量在启动时固定，已安装 skill 也没有管理界面。管理员无法在 myVision 中完成连接检查、模型验证和 skill 启停，配置错误只能在聊天失败后排查。

本变更把这三项需求收敛为一组可独立验收的能力：本机摄像头来源、摄像头连接信息编辑、OpenJiuwen 智能体设置界面。三者共享现有的摄像头向导、配置写入和聊天 harness 基础设施，但不改变既有网络摄像头、本地视频摄像头和手机摄像头的行为。

## What Changes

### 本机摄像头来源

- 添加摄像头向导在现有来源之外增加“本机摄像头”，并允许选择两种模式：
  - **服务器设备**：枚举运行 myVision 的服务器上可用的 `/dev/video*` 设备，显示设备名称、可用状态和支持的分辨率/帧率，选择一个设备后探测并创建摄像头。
  - **浏览器摄像头**：使用当前打开设置页的电脑摄像头，通过浏览器采集并推送到 myVision，创建与手机摄像头类似的 restream 摄像头。
- 服务器设备来源 MUST 只接受后端枚举出的 `/dev/videoN` 路径，不得接受任意设备路径或命令；设备不存在、未映射进容器或不可读时 MUST 显示可操作的空状态或错误，不得影响其他摄像头。
- 服务器设备摄像头 MUST 由 myVision 管理的 go2rtc 流把设备画面统一转换为 H.264 RTSP，摄像头本身消费本地 restream，使 detect 与 record 都能工作。
- 浏览器摄像头 MUST 复用现有的受限发布凭据、WHIP 发布和 go2rtc restream 机制；仅在安全上下文（HTTPS 或 localhost）可用，优先 H.264，页面隐藏或关闭时停止发布并显示离线状态。
- 本机摄像头创建、探测、删除和状态查询 MUST 为管理员接口；删除摄像头 MUST 清理对应的摄像头配置、go2rtc 流和发布凭据，MUST NOT 影响设备本身或其他摄像头。
- 向导 MUST 说明服务器设备需要把设备映射进容器并授予权限，浏览器摄像头需要保持页面打开，且浏览器摄像头不是 7x24 无人值守方案。

### 摄像头连接信息

- 编辑摄像头弹窗增加“连接信息”区域，至少展示来源类型、主连接地址或本地视频路径、ffmpeg 输入角色、go2rtc 流名、WebUI 地址和 ONVIF 主机等适用字段。
- 网络摄像头的 RTSP/HTTP 输入地址、本地视频摄像头的视频文件或目录来源、服务器设备摄像头的设备选择 MUST 可在弹窗内编辑；修改后 MUST 先校验再保存，失败时保留原配置并显示具体原因。
- 通过 go2rtc restream 接入的摄像头在修改上游地址前 MUST 检查流是否被其他摄像头共享；共享流 MUST 在弹窗中标为共享并拒绝单摄像头直接修改，避免静默影响其他摄像头。
- 手机摄像头和浏览器摄像头的连接由配对或发布流程管理，弹窗 MUST 展示其 restream 地址、在线状态和最后推流时间，但属主连接凭据 MUST 保持只读，避免在普通编辑表单中泄露或破坏配对状态。
- 凭据 MUST 默认打码；管理员可以显式显示或替换，未修改的已保存凭据 MUST NOT 被空值或打码占位符覆盖。后端 MUST 继续使用现有的打码路径恢复和配置写入校验机制。
- 网络输入地址变更 SHALL 通过现有 ffmpeg 配置更新通道即时生效；需要重建 go2rtc 流、重新生成循环播放清单或变更设备的选择 MUST 明确提示所需的重启或服务重载，不得把未生效的变更报告为已生效。
- 本地视频来源变更 MUST 重新探测并重建该摄像头的循环生成物；源文件不被修改或删除。生成失败时 MUST 回滚摄像头配置和生成物。

### OpenJiuwen 智能体设置

- 在设置页新增管理员可见的智能体设置界面，覆盖连接、模型、skill 和运行参数，不再要求手工编辑 YAML。
- 连接设置 SHALL 包括启用开关、harness 地址、agent 类型（react/deep）、权限模式（只读/完全）、MCP 地址以及连接测试；测试 MUST 显示 harness 是否可达、当前模型和可读错误。
- 模型设置 SHALL 包括 OpenAI 兼容的 base URL、模型名和 API Key；API Key MUST 使用密码输入并默认打码，保存后不得以明文回显或写入日志。未填写模型设置时 MUST 继续使用 sidecar 环境变量，并在界面明确说明回退行为。
- skill 管理 SHALL 列出已安装 skill 的名称、描述、来源（内置/用户）和加载问题，并允许启用全部或选择部分 skill；保存后后续 run MUST 使用新的启用集合，无需重启 myVision。
- 运行参数 SHALL 包括模型温度、最大输出 token、超时和重试次数；这些参数 MUST 随 run 下发给 sidecar，MUST NOT 要求重建 sidecar 容器。sidecar 未收到 run 级参数时 MUST 使用现有环境变量默认值。
- 设置保存 SHALL 使用现有配置写入接口并即时应用到后续请求；MCP 监听地址或端口等需要重启的字段 MUST 明确标注，并在保存后提示重启。
- 新增设置界面、连接测试、skill 列表和模型探测 MUST 仅管理员可访问；非管理员 MUST 收到 403，且不得看到 API Key 或原始错误中的敏感信息。

### 兼容与边界

- 现有网络摄像头、本地视频摄像头、手机摄像头和内置聊天回退路径 MUST 保持不变；本机摄像头是新增来源，不替换手机摄像头。
- 模型配置和 run 级参数是现有 harness 契约的向后兼容扩展；旧 sidecar 或未配置模型时 MUST 继续按环境变量工作。
- 本变更不引入新的模型供应商 SDK，不管理 sidecar 容器生命周期，不提供远程手机摄像头的新配对方式，也不支持在编辑弹窗中增删 ffmpeg 输入或修改输入角色。

## Capabilities

### New Capabilities

- `local-camera-source`: 定义“本机摄像头”来源的两种模式、服务器设备枚举与探测、浏览器摄像头发布、创建/删除/状态生命周期，以及向导集成和安全边界。
- `camera-connection-info`: 定义编辑摄像头弹窗中的连接信息展示、可编辑范围、凭据打码与恢复、保存校验和生效/重启提示。
- `chat-agent-settings`: 定义 OpenJiuwen 智能体设置界面的连接、模型、skill、运行参数、健康检查、密钥保护和管理员权限。

### Modified Capabilities

- `chat-agent-harness`: 增加 run 级模型配置的契约要求，使 Frigate 可以把界面配置的模型参数随 run 下发给 sidecar，并在缺省时回退到 sidecar 环境变量。
- `chat-agent-skills`: 增加管理界面读取已安装 skill 清单的只读接口要求，使设置界面可以展示内置/用户 skill 及加载问题，同时不暴露 skill 文件内容或配置根。

## Impact

- 前端向导：`web/src/components/settings/wizard/Step1NameCamera.tsx`、`Step4Validation.tsx`、`web/src/components/settings/CameraWizardDialog.tsx`、`web/src/types/cameraWizard.ts`，新增本机摄像头面板、设备/浏览器模式组件和 API 客户端。
- 前端摄像头管理：`web/src/views/settings/CameraManagementView.tsx` 的 `CameraDetailsEditor`，新增连接信息区域、凭据显示/替换交互和保存分支。
- 前端设置：`web/src/types/settings.ts`、`web/src/pages/Settings.tsx`，新增智能体设置视图与导航项；新增 `web/src/views/settings` 下的智能体设置组件、模型/连接/skill 表单和状态卡片。
- 前端 API 与类型：新增本机摄像头、连接信息、skill 列表、harness 健康/探测的类型与客户端；扩展 `web/src/types/frigateConfig.ts` 的 `chat` 配置类型。
- 后端摄像头：新增本机摄像头枚举/探测/创建/删除/状态接口，新增设备与浏览器来源的配置写入和清理逻辑；复用 `myVision/phone_camera` 的发布凭据、状态和 go2rtc restream 机制。
- 后端连接信息：扩展摄像头详情/探测接口，复用 `myVision/api/config_write.py`、`myVision/config/camera/updater.py` 和 `myVision/api/local_video.py` 的校验、回滚与本地视频生成能力。
- 后端智能体：扩展 `myVision/config/chat.py` 的模型与运行参数、`myVision/api/chat_harness.py` 的 run 负载、新增管理员 skill/健康/探测接口；扩展 `myVision/api/app.py` 的 `/config` 脱敏和配置写入的密钥占位符处理。
- sidecar：扩展 `docker/chat-agent/chat_harness/contract.py` 的 run 请求模型、`driver.py` 的按 run 模型构建与缓存、`gateway.py` 的模型探测接口；保持环境变量回退兼容。
- 国际化：在 `web/public/locales/en` 与 `web/public/locales/zh-CN` 增加本机摄像头、连接信息、智能体设置相关文案，并运行 i18n 提取与一致性检查。
- 测试：新增后端单元/HTTP 测试、前端组件/e2e 测试和 sidecar 契约测试；覆盖无设备、无权限、无浏览器摄像头、无效模型、密钥打码、配置回滚和管理员权限。
- 文档：更新 `docker/chat-agent/README.md` 和设置/摄像头相关文档，说明本机摄像头映射、浏览器摄像头限制、模型配置与环境变量回退。
- 不构成 **BREAKING**：现有配置键、API 路径、MQTT 主题和手机摄像头流程保持不变；新增配置字段均可缺省。
