# Tasks

## 1. 配置模型、发布状态与 sidecar 契约

- [x] 1.1 扩展 `myVision/config/chat.py`：新增 `ChatModelConfig`（`base_url`、`model`、`api_key: EnvString | None`）和 `ChatRuntimeConfig`（`temperature`、`max_tokens`、`timeout_seconds`、`max_retries`），在 `ChatHarnessConfig` 增加可选的 `model` 与默认 `runtime`，并添加范围校验和“配置模型时必填字段”校验。验证：在 `myVision/test/test_config.py` 增加旧配置解析、`model=None`、完整模型、缺字段、越界运行参数的测试，运行 `.venv/bin/python3 -u -m unittest myVision.test.test_config` 通过。
- [x] 1.2 扩展 `myVision/util/config.py` 的脱敏逻辑和 `myVision/api/app.py` 的 `/config` 响应，对 `chat.harness.model.api_key` 使用 `redact_credential`；确认非管理员仍看不到原始密钥。验证：新增 HTTP 测试断言 `/config` 返回 `REDACTED_CREDENTIAL_SENTINEL`，日志和响应不含测试密钥。
- [x] 1.3 扩展 `myVision/api/config_write.py`，在扁平化前处理 `chat.harness.model.api_key` 的未修改占位符：从已保存配置解析原值并移除该字段，无法解析时返回可读错误；补充测试确保占位符不会写入 YAML，且替换和显式清除密钥都能保存。验证：运行配置写入相关单元测试和 HTTP 测试。
- [x] 1.4 扩展 `docker/chat-agent/chat_harness/contract.py`、`chat_harness/config.py`、`chat_harness/driver.py` 和 `chat_harness/gateway.py`：增加可选的 run 级 `model` 与 `runtime` 字段、按非 secret 指纹构建的有界模型缓存、`POST /v1/model/probe` 和可读错误；没有 run 级配置时继续使用环境变量。验证：新增 sidecar 单元测试覆盖携带配置、缺省回退、无效配置、并发不同模型、日志和检查点不含密钥；运行 sidecar 测试套件通过。
- [x] 1.5 扩展 `myVision/api/chat_harness.py` 的 `HarnessSettings` 和 `_run_payload`，把 `config.chat.harness.model/runtime` 转换为契约字段；保持未配置时发送 `None` 或省略字段。验证：新增单元测试断言 run 请求包含配置值、缺省时不含密钥，并运行 `myVision.test.test_chat_harness` 相关测试。
- [x] 1.6 新增本机摄像头发布令牌和状态支持：复用现有 JWT 签发/校验方式但使用独立的 `local_camera_publish` scope、独立状态和默认 10 分钟 TTL；在认证中间件按 scope 分派到手机或本机摄像头状态。验证：新增测试覆盖浏览器令牌签发、过期、撤销、跨摄像头越权，并确认手机摄像头状态、令牌和配对流程未改变。

## 2. 本机摄像头来源后端

- [x] 2.1 新增 `myVision/local_camera/state.py`，实现 `/config/.local_camera_state.json` 的读取、加锁写入、原子替换、版本号和孤儿条目忽略；提供按摄像头查询、按设备查占用、创建/更新/删除条目的函数。验证：新增单元测试覆盖并发写、损坏文件、旧版本、删除和孤儿条目。
- [x] 2.2 新增 `myVision/api/local_camera.py` 的设备枚举与探测接口：扫描 `/sys/class/video4linux/videoN`，用 `VIDIOC_QUERYCAP` 判断采集能力，用 ffprobe 获取宽高、帧率和格式；只允许 `^/dev/video[0-9]+$` 且必须在当前枚举集合内。验证：新增 `myVision/test/http_api/test_http_local_camera.py`，用 mock sysfs/ioctl/ffprobe 覆盖正常设备、不可读设备、非采集节点、任意路径、路径穿越、非管理员 403。
- [x] 2.3 新增 `myVision/local_camera/config.py`，实现服务器设备摄像头的创建、更新和删除：写入受控 `go2rtc.streams.<name>` 的 V4L2 转 H.264 exec 源和消费本地 restream 的 camera 配置，复用 `update_yaml_file_bulk`、`FrigateConfig.parse`、`restart_go2rtc` 和回滚模式。验证：新增单元测试覆盖创建、名称冲突、设备冲突、go2rtc 写入失败回滚、删除清理和采集进程停止。
- [x] 2.4 在 `myVision/api/local_camera.py` 实现浏览器摄像头创建、发布令牌签发/撤销、状态查询和删除：创建空 go2rtc 流与 restream 摄像头，签发绑定摄像头、默认 10 分钟、可撤销的发布令牌，记录 `last_publish_at`，删除时清理配置、流、状态和令牌。验证：新增 HTTP 测试覆盖创建、令牌越权、过期、撤销、删除和非管理员 403。
- [x] 2.5 扩展 `myVision/api/auth.py` 的发布路径校验，使 `local_camera_publish` 令牌只能访问对应摄像头的 `/api/go2rtc/webrtc?dst=<camera>`，且不会获得普通会话权限；确认手机 `phone_publish` 令牌行为不变。验证：新增认证测试覆盖浏览器令牌、手机令牌、错误 dst、过期和撤销。
- [x] 2.6 实现本机摄像头状态聚合：设备可用性、go2rtc 流是否存在、浏览器最后发布时间、最近错误；在 `GET /local_cameras/cameras/{camera}` 和摄像头管理列表中使用。验证：新增测试覆盖设备拔出、流缺失、从未发布、发布中断和状态恢复。
- [x] 2.7 为创建、编辑、删除和发布流程补充失败路径测试：go2rtc 不可用、配置文件只读、设备在写入前消失、浏览器权限被拒绝、第二个发布者被拒绝、清理失败不影响其他摄像头。验证：上述测试全部通过，且测试不依赖主机真实 `/dev/video*`。
- [x] 2.8 在 `myVision/api/defs` 增加请求/响应模型，注册路由和 OpenAPI 标签；运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，确认新接口标注 admin 权限。验证：`python3 generate_api_auth_spec.py --check` 通过。

## 3. 摄像头连接信息后端

- [x] 3.1 新增 `myVision/api/camera_connection.py` 或等价模块，实现 `GET /cameras/{camera}/connection`：归一化来源类型、上游源、ffmpeg 输入、go2rtc 流、WebUI、ONVIF、状态和可编辑能力；来源识别顺序按设计 D5 实现。验证：新增单元测试覆盖网络直连、网络 restream、本地视频文件、本地视频目录、设备、手机、浏览器和自定义来源。
- [x] 3.2 在本地视频创建流程中写入循环目录 `source.json`（`source_path`、`source_type`、`created_at`），并在编辑和清理流程中维护；旧目录来源读取 `manifest.json`，旧单文件来源从 `loop.ffconcat` 推断。验证：新增测试覆盖新文件、旧目录、旧单文件、缺失/损坏元数据和删除清理。
- [x] 3.3 实现 `GET /cameras/{camera}/connection/raw`，仅管理员可访问，返回原始上游和输入地址，设置 `Cache-Control: no-store`；普通详情接口始终打码。验证：HTTP 测试断言管理员可读取、非管理员 403、普通详情不含原始凭据、响应头正确。
- [x] 3.4 实现 `PUT /cameras/{camera}/connection` 的网络分支：先检查 go2rtc 流是否被其他摄像头共享，共享流拒绝单摄像头直接修改并返回引用列表；独占流更新源并重启 go2rtc；直接 ffmpeg 输入通过 `config/set` 的 ffmpeg 更新主题热应用；未修改打码占位符从旧配置恢复；协议校验和可选探测。验证：新增测试覆盖两种网络路径、共享流拒绝、无效协议、探测失败确认保存、占位符保留、配置回滚和 go2rtc 重启失败。
- [x] 3.5 实现 `PUT /local_videos/cameras/{camera}/source`：同类型替换、重新探测、重新生成间隔/中间文件/播放清单、更新 `source.json`、检测宽高和帧率、清理旧生成物和失败回滚。验证：新增测试覆盖文件到文件、目录到目录、类型切换拒绝、无效来源、生成失败回滚和源文件不变。
- [x] 3.6 实现设备来源编辑分支：校验新设备在枚举集合内且未被占用，更新 go2rtc 设备源、检测宽高和帧率，重启 go2rtc，失败恢复旧流和旧配置。验证：新增测试覆盖成功、设备冲突、设备消失、go2rtc 失败回滚和检测参数更新。
- [x] 3.7 为手机和浏览器摄像头实现只读连接详情和 409 编辑拒绝，返回配对/发布状态与最后时间，不返回原始凭据；非管理员统一 403。验证：HTTP 测试覆盖三种来源的只读行为和权限。
- [x] 3.8 补充变更日志：记录摄像头名称、来源类型和字段类别，不记录完整 URL 用户信息、密码、令牌或 API Key；验证日志捕获测试。

## 4. 智能体设置后端

- [x] 4.1 新增 `GET /chat/skills` 管理员接口，调用 `myVision.genai.agent_skills.default_roots()` 和 `discover_skills` 返回有效 skill 与问题项，只返回名称、描述、来源和问题原因，不返回正文或配置根内容。验证：新增 HTTP 测试覆盖内置/用户覆盖、损坏 skill、刷新、非管理员 403 和不泄露正文。
- [x] 4.2 新增 `GET /chat/harness/status`，返回启用状态、可达状态、模型来源（`config` 或 `env`）、模型名、skill 数量、MCP 地址和最近错误；不得返回 API Key。验证：新增测试覆盖未启用、可达、不可达、配置模型和环境模型。
- [x] 4.3 新增 `POST /chat/harness/probe`，接受临时连接、模型和运行参数，调用 harness `/healthz` 和 sidecar `/v1/model/probe`，不写配置、不创建 run、不记录密钥；返回成功、模型名、延迟和可读错误。验证：新增测试覆盖连接成功、连接失败、模型无效、密钥错误信息清洗和非管理员 403。
- [x] 4.4 扩展 `myVision/api/chat_harness.py` 的 `_run_payload` 和配置读取，确认模型和运行参数随 run 下发，`chat.skills.enabled` 仍按现有 `resolve_enabled_skills` 解析；没有模型配置时不发送密钥。验证：单元测试断言 payload 字段、缺省行为和 enabled skill 名称。
- [x] 4.5 扩展 sidecar 的模型探测和缓存测试：同一指纹复用、不同指纹隔离、缓存上限、构建失败不污染缓存、检查点不含密钥。验证：sidecar 测试套件通过。
- [x] 4.6 验证 `PUT /config/set` 保存 `chat.harness`、`chat.harness.model`、`chat.harness.runtime` 和 `chat.skills.enabled` 的完整流程：成功即时生效、失败回滚、环境变量模式清除模型覆盖、MCP 主机/端口变更返回重启提示。验证：新增 HTTP 测试和配置写入测试通过。

## 5. 本机摄像头前端

- [x] 5.1 扩展 `web/src/types/cameraWizard.ts` 的 `CameraSourceType`、模式类型、设备/探测/创建/状态类型；在 `Step1NameCamera.tsx` 增加“本机摄像头”来源选项和服务器设备/浏览器摄像头模式选择，补充模式说明和不可用状态。验证：组件测试或 e2e 断言来源选项、模式切换和现有来源不受影响。
- [x] 5.2 新增服务器设备面板：加载设备列表、刷新、显示不可读原因、选择设备、自动探测并展示分辨率/帧率/格式；创建时调用本机摄像头 API，成功后展示后续步骤。验证：新增 e2e 覆盖有设备、无设备、设备不可读、探测失败和创建成功。
- [x] 5.3 新增浏览器摄像头面板：安全上下文和媒体能力检查、权限请求、H.264 协商、WHIP 发布、状态/分辨率/帧率显示、停止和页面隐藏处理；复用 `phone-camera.js` 的发布逻辑并抽取可共享的 SDP/编码辅助函数。验证：新增组件测试或 e2e 使用 mock `getUserMedia`/`RTCPeerConnection` 覆盖成功、权限拒绝、仅 VP8/VP9、隐藏页面和停止。
- [x] 5.4 在 `CameraWizardDialog.tsx` 接入 `local_device` 与 `browser` 分支的保存、错误处理、状态刷新和完成流程；确保创建失败保留名称和模式，成功后刷新摄像头列表。验证：新增 e2e 覆盖名称冲突、设备冲突、创建失败、成功和完成。
- [x] 5.5 在 `Step4Validation.tsx` 展示本机摄像头摘要：来源模式、设备路径或浏览器发布说明、检测参数、重启/前台限制提示。验证：e2e 断言摘要内容和限制提示。
- [x] 5.6 增加本机摄像头状态的摄像头管理页展示：来源模式、设备/restream、在线状态、最后发布时间和错误。验证：组件测试或 e2e 断言状态和空状态。

## 6. 摄像头连接信息前端

- [x] 6.1 在 `CameraManagementView.tsx` 的 `CameraDetailsEditor` 增加“连接信息”区域，加载 `GET /cameras/{camera}/connection`，展示来源类型、上游源、ffmpeg 输入与角色、go2rtc 流、WebUI、ONVIF、状态和可编辑能力；凭据默认打码。验证：组件测试或 e2e 覆盖网络、本地视频、设备、手机和自定义来源。
- [x] 6.2 实现网络连接编辑表单：显示上游源和实际输入，支持编辑 go2rtc 源或直接 ffmpeg 输入，展示协议校验、探测结果、确认保存和生效/重启提示；保存调用 `PUT /cameras/{camera}/connection`。验证：e2e 覆盖 go2rtc 源修改、直接输入修改、无效协议、探测失败确认和保存失败回滚提示。
- [x] 6.3 实现本地视频连接编辑：文件/目录选择或路径输入、同类型校验、重新探测和生成中的加载状态、检测参数更新提示、失败保留旧值。验证：e2e 覆盖文件到文件、目录到目录、类型切换拒绝、无效路径和生成失败。
- [x] 6.4 实现服务器设备连接编辑：设备下拉、刷新、不可用原因、冲突提示、保存和重启提示。验证：e2e 覆盖成功、设备冲突、设备消失和服务失败。
- [x] 6.5 实现手机和浏览器摄像头的只读连接区域：状态、配对/发布信息、最后时间、进入现有配对或重新发布流程的入口，不显示编辑控件。验证：e2e 断言只读字段和入口。
- [x] 6.6 实现凭据显示/隐藏、替换和显式清除：显示时调用 raw 接口，关闭弹窗重置；保存未修改占位符时不提交密钥；清除需要确认。验证：e2e 覆盖默认打码、临时显示、替换、未修改保存、显式清除和非管理员。
- [x] 6.7 补充保存后的配置刷新和错误处理：调用 `onConfigChanged()`，保留弹窗和用户输入，显示字段错误、冲突和回滚结果。验证：组件测试或 e2e 覆盖成功、409、500 和网络错误。

## 7. 智能体设置前端

- [x] 7.1 在 `web/src/types/settings.ts` 的 `enrichments` 组增加 `integrationChatAgent`，在 `Settings.tsx` 映射新视图并补充导航图标；新增 `ChatAgentSettingsView` 壳、状态卡和加载/错误状态。验证：e2e 断言管理员可见入口、非管理员不可见、页面可打开。
- [x] 7.2 实现连接设置区域：启用开关、harness 地址、agent、权限模式、MCP 地址和高级 MCP 主机/端口；保存走 `config/set`，连接测试走 `POST /chat/harness/probe`，显示可达、模型、延迟和重启提示。验证：e2e 覆盖保存、无效地址、测试成功、测试失败和 MCP 重启警告。
- [x] 7.3 实现模型设置区域：环境变量/配置模式切换、base URL、模型名、API Key 密码输入和已保存状态；模型探测按钮和错误清洗。验证：e2e 覆盖环境模式、配置模式、缺字段、探测成功、探测失败、密钥不回显和环境模式清除覆盖。
- [x] 7.4 实现 skill 管理区域：加载 `GET /chat/skills`、显示名称/描述/来源/问题、刷新、启用全部或部分、保存 `chat.skills.enabled`、失效 skill 禁用。验证：e2e 覆盖列表、问题项、全选、部分选择、刷新和非管理员。
- [x] 7.5 实现运行参数区域和范围校验，保存后刷新状态并确认后续 run 使用新参数；错误时保留表单值。验证：e2e 覆盖有效值、越界值、未配置默认值和保存失败。
- [x] 7.6 实现保存成功/失败、状态刷新、页面重新加载和密钥占位符处理；确保关闭页面不会把未保存值当作已生效配置。验证：组件测试或 e2e 覆盖保存成功、校验失败、harness 不可达时保存、重新加载和状态刷新失败。
- [x] 7.7 补充智能体设置的可访问性和响应式布局：标签、帮助文本、错误关联、键盘操作和移动端布局。验证：运行前端 lint，并用 desktop/mobile e2e 或人工检查确认无布局溢出。

## 8. 国际化、生成文件与验证

- [x] 8.1 在 `web/public/locales/en` 和 `web/public/locales/zh-CN` 增加本机摄像头、连接信息、智能体设置相关文案，所有用户可见字符串使用 `t()`，不硬编码。验证：`npm run i18n:extract` 后 `npm run i18n:extract:ci` 通过，`npm run i18n:check-languages` 通过。
- [x] 8.2 运行 `.venv/bin/python3 generate_config_translations.py` 更新 `web/public/locales/en/config/*.json`，并同步 zh-CN 配置翻译；只修改生成的英文文件，不手改。验证：`rg` 确认新增配置字段说明存在，diff 只包含预期变化。
- [x] 8.3 运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，确保新增接口的 admin 权限标注正确；运行 `--check` 通过。验证：生成的 API 规范包含本机摄像头、连接信息和智能体设置接口，未手改生成文件。
- [x] 8.4 运行后端检查：`uvx ruff format --check myVision/`、`uvx ruff check myVision/`、`.venv/bin/python3 -u -m mypy --config-file myVision/mypy.ini myVision`、`python3 generate_api_auth_spec.py --check`。验证：全部通过。
- [x] 8.5 运行后端测试分组：本机摄像头、连接信息、本地视频、配置写入、聊天 harness、skill 列表、认证和 sidecar 契约测试；至少覆盖设计中的失败路径。验证：`.venv/bin/python3 -u -m unittest` 指定模块全部通过，未见真实设备依赖。
- [x] 8.6 运行前端检查：在 `web/` 下执行 `npm run lint` 和 `npm run build`；运行本机摄像头、连接信息、智能体设置相关组件测试和 e2e。验证：全部通过。
- [x] 8.7 运行 e2e 构建与目标 spec：`npm run e2e:build`，然后运行本机摄像头、摄像头管理、设置页和聊天相关 spec 的 desktop/mobile 项目。验证：目标 spec 全部通过，现有摄像头向导和手机摄像头 spec 无回归。
- [ ] 8.8 手工验收：在映射了 `/dev/videoN` 的环境创建服务器设备摄像头；在 HTTPS 或 localhost 浏览器创建并发布浏览器摄像头；对网络、本地视频、设备和手机摄像头分别打开连接信息并验证打码/编辑/回滚；配置 OpenJiuwen 模型、skill 和运行参数并执行连接/模型探测；检查非管理员权限和日志无密钥。验证：记录每个场景的结果和已知限制。
- [x] 8.9 更新文档：`docker/chat-agent/README.md` 增加 run 级模型、探测接口和环境变量回退；摄像头设置文档说明设备映射、视频组权限、浏览器摄像头 HTTPS/H.264/前台限制和连接信息编辑。验证：文档命令和字段与实际实现一致，链接有效。

## Workflow follow-up

- 完成实现与验证后，运行 `openspec validate local-camera-connection-and-agent-settings --strict`，确认 spec、design、tasks 一致。
- 先提交变更评审，再按项目流程归档；未得到用户明确要求前，不提交、不推送。
- 若实现阶段发现侧车契约、本机摄像头发布状态或连接信息编排超出本 change 的边界，先更新 proposal、design 和 tasks，再继续实现，避免代码与规格漂移。
