# Design

## Context

当前智能体输入区的回形针只支持附加事件 ID，`ChatComposer` 没有本地文件选择能力；`ChatMessage.content` 已允许任意 JSON，但前端 `MessageBubble` 目前按字符串渲染用户消息，后端 `ChatMessage.content` 也能存储列表。现有内置工具循环和 GenAI provider 已支持 OpenAI 风格的 `text` / `image_url` 内容部分（OpenAI、Gemini、Ollama、llama.cpp 均有对应处理或已通过统一层支持）。但 agent harness 路径当前在 `myVision/api/chat_harness.py` 用 `_message_text` 把非字符串内容序列化为字符串，sidecar 的 `RunMessage.content` 也是 `str`，因此多模态内容会被降级为文本。现有 skill 由 OpenJiuwen agent mode 读取，内置工具循环不读取 skill；因此视频分析会通过内置 `video-analysis` skill 与可直接调用的只读抽帧工具共同实现。`ChatArtifact` 面向工具生成产物并绑定助手消息，不适合作为用户上传输入的登记表。当前开发配置启用了 OpenJiuwen harness，所以必须同时打通内置循环与 harness。

## Goals / Non-Goals

**Goals:**

- 在智能体输入区支持本地图片/视频上传、待发送预览、移除、错误反馈和发送后清空。
- 上传文件由服务端校验、暂存、按用户和会话鉴权，并绑定到具体用户消息。
- 消息记录只存附件引用；刷新会话后可恢复附件卡片、图片预览和视频播放。
- 图片转为视觉内容部分；视频由服务端探测时长并展开为元数据与分析提示，由内置 `video-analysis` skill 引导 agent 通过只读工具按用户指令抽取帧（默认每分钟 8 帧，单视频单次最多 120 帧）；原视频不作为模型字节输入。
- 内置工具循环与 harness 使用同一套附件解析结果；harness 契约与 sidecar 支持多模态用户消息。

**Non-Goals:**

- 不支持音频、PDF、Office 文档、压缩包等非图片/视频附件。
- 不实现原生 `video_url` 模型输入、OCR、语音转写或后台离线分析。
- 不改变现有事件附件、工具产物面板、摄像头上传/评测接口的行为。
- 不新增独立的附件管理页面或配置表单字段；限制值作为服务端常量与前端提示保持一致。

## Decisions

### D1: 独立的 `ChatAttachment` 登记与文件存储

新增 `ChatAttachment` 模型和数据库迁移，保存 `id`、`user`、可空的 `conversation_id` 与 `message_id`、`kind`（image/video）、名称、媒体类型、字节数、服务端生成的文件名、`status`（pending/bound/failed）、预览元数据（图片宽高、视频时长与帧时间点等）、`created_at`、`expires_at`。附件文件放在 `BASE_DIR/chat-attachments/<attachment_id>/` 下，由服务端生成目录名和扩展名，拒绝路径穿越。暂存附件归属上传用户，TTL 24 小时；绑定时写入会话和消息 id；读取时校验用户归属、管理员角色、会话与摄像头访问范围。删除会话时在同一生命周期流程中删除附件登记与目录；启动与上传/读取时惰性清理过期 pending 附件。

不直接复用 `ChatArtifact`，因为其语义是“工具生成产物”、配额按会话统计且只能由受控工具写入；也不把附件放进消息 JSON 或消息表字段中存字节，避免数据库膨胀与重复读取。

### D2: 先上传暂存，发送时携带 `attachment_ids` 绑定

新增 `POST /chat/attachments`（multipart，单文件请求，前端可对多选文件依次或并发上传）返回附件 id、类型、名称、媒体类型、大小与访问 URL；新增 `GET /chat/attachments/{id}/content`（支持 `download=1`）按鉴权返回内容。`ChatCompletionRequest` 新增可选 `attachment_ids`（最多 8 个）。前端选择文件后立即上传以提前暴露格式/大小错误，并保留本地预览 URL；发送消息时把已就绪附件 id 与新消息一起提交。服务端在创建新会话或写入消息前校验全部 id 属于当前用户、状态为 pending、未过期且数量合规；若附件无法解析或模型明确不支持视觉则返回可读错误，不写入消息也不绑定附件。成功后把附件绑定到会话和消息，清空前端待发送列表；用户移除或放弃的暂存附件由 TTL 清理。

选择暂存两步而不是把 `File` 直接放进 `/chat/completion` multipart：聊天接口需要继续支持 JSON 客户端与 NDJSON 流式响应，暂存接口能复用已有请求模型与错误处理；暂存行也可支持会话尚未创建时先选附件。

### D3: 消息内容使用附件引用，模型调用前再展开

带附件的用户消息以 OpenAI 风格内容列表持久化：文本部分是 `{"type": "text", "text": ...}`，附件部分是 `{"type": "attachment", "attachment_id": ..., "kind": ..., "name": ..., "media_type": ..., "size_bytes": ...}`。消息记录、会话详情和流式 `messages` chunk 只包含引用元数据，前端按附件 id 请求鉴权内容 URL。后端在真正调用模型前把引用展开：图片使用原图校验后生成/直接缩编为 provider 可消费的 `image_url` 数据 URL（限制最长边 1536px，GIF 取首帧）；视频只展开为附件标识、名称、时长、尺寸和按需抽帧提示，不预先生成固定帧集合。展开在对话副本上进行，不修改持久化消息，因此流式输出与历史恢复都不会携带 base64。

内置循环每次模型调用前对 `conversation` 副本执行展开；工具返回图片产生的 `_image_url` 额外用户消息本来就是 `image_url` 内容，展开器保持原样。前端 `MessageBubble` 与 `ChatPage` 增加结构化内容解析，区分纯文本与图文消息；带附件消息渲染卡片/缩略图/视频，文本编辑仅对纯文本消息保留或仅编辑文本部分。

### D4: 视频分析 skill 与按指令抽帧工具

上传视频时用 ffprobe 校验容器与时长并生成元数据，同时用 ffmpeg 解码首帧生成缩略图验证存在有效画面；若探测失败、时长为 0 或无法解码任何画面，上传直接拒绝且不登记。发送视频消息时不自动抽取固定帧集合，只在消息展开中提供附件标识、名称、时长、尺寸和按需抽帧提示。

新增只读工具 `get_video_attachment_frames`（注册到统一工具表，因此内置循环与 harness MCP 都可用），参数为 `attachment_id` 以及可选的 `frame_count`、`interval_seconds`、`start_seconds`、`end_seconds`；`frame_count` 与 `interval_seconds` 互斥。未提供帧数或间隔时按所选时间范围每分钟 8 帧计算并至少取 1 帧（10 分钟视频默认 80 帧）；帧数范围 1 到 120，时间范围必须位于视频时长内。请求结果超过 120 帧、参数非法、附件不属于当前会话或不是视频时返回可读错误；工具不接受任何文件路径。抽帧按均匀时间点采样，最长边 1280px、JPEG quality 80，并缓存到附件目录，缓存键包含附件、采样参数与时间范围，供重复追问复用。工具返回视频元数据文本与按时间戳标注的多帧图片内容。

新增内置 `skills/video-analysis/SKILL.md`：description 说明在用户要求分析上传视频或追问视频画面时加载；正文要求 agent 先读取视频元数据，再从用户指令解析帧数、间隔或时间段并调用抽帧工具，未指定时使用每分钟 8 帧默认值，结果不足时可继续抽帧或如实说明限制。skill 仅在 agent mode 中自动加载；内置工具循环仍通过工具 schema 和消息中的分析提示使用同一工具。原视频保留在附件目录供 `<video controls>` 播放和下载，不把视频转成音频转写或整段 base64 放入模型请求。

### D5: 内置循环与 harness 共用附件展开，并扩展 harness 契约

- 内置循环：在流式与非流式模型调用前，用同一 `expand_attachments_for_model()` 把会话副本中的附件引用转换为 `image_url`/`text` 内容列表，保留纯文本消息字符串形状。
- Harness：`myVision/api/chat_harness.py` 的 `_run_payload` 不再用 `_message_text` 抹平结构化内容；扩展 `docker/chat-agent/chat_harness/contract.py` 的 `RunMessage.content` 为 `str | list[dict[str, Any]]`。Sidecar driver 对最后一条用户消息提取文本作为查询字符串，把其中的图片部分作为带说明文本的 `UserMessage` 内容列表写入 OpenJiuwen 会话上下文后再运行当前查询；历史多模态消息通过 `_to_message` 保留内容列表交给上下文引擎。纯文本消息仍按原字符串路径处理，不改变现有工具、审批、检查点行为。
- 视觉能力检查：发送带附件消息前，若当前配置或请求选择模型的能力信息明确标记不支持视觉（`supports_vision = false`），返回 `model_no_vision` 类可读错误；能力未知时允许尝试并由 provider 错误回传，避免误伤未暴露能力的兼容服务。
- 多帧工具图片透传：扩展现有 `myVision/genai/tool_images.py`，在保留单图 `_image_url` 兼容的同时支持多个带说明的 `image_url` 部分。内置循环把工具返回的帧作为额外多模态用户消息追加在工具结果之后；MCP 路径通过现有 `enqueue_extra_user_message` 队列按 run 传递，sidecar driver 在工具执行后调用 Frigate MCP 的 `frigate/take_extra_user_messages` 方法取出队列，并在下一次模型调用前以 `UserMessage` 多模态内容列表注入 OpenJiuwen 会话上下文，保留每帧时间戳说明，不把图片降级为文本。

### D6: 前端待发送附件状态与展示组件

`ChatPage` 统一持有待发送附件状态（上传中/就绪/失败、本地预览 URL、服务端附件元数据），通过 props 传入 `ChatComposer`，使新对话起始态和已有对话均支持同一上传入口，发送或开始新对话时统一清空并释放 object URL。`ChatComposer` 保留原事件回形针，新增独立的媒体上传按钮与隐藏 `<input type="file" multiple accept="...">`；选择时先做客户端数量/类型/大小预检，随后逐文件调用上传接口并显示进度/失败状态。附件卡片组件按类型渲染图片缩略图与视频预览；消息气泡复用同一卡片渲染，点击图片打开预览对话框，视频内联播放。所有新增文案进入 `views/chat` 的中英文翻译，按钮与移除/预览控件提供可访问名称。

### D7: 安全与性能边界

- 服务端用 Pillow/OpenCV 探测图片实际格式、尺寸与解码能力，用 ffprobe/ffmpeg 探测视频，拒绝 SVG、可执行文件、MIME 伪装、空文件与解析失败；文件名只作为显示名并做长度/控制字符清理。
- 上传大小限制为图片 20 MiB、视频 300 MiB、视频时长 10 分钟、单条消息最多 8 个附件；单视频单次抽帧最多 120 帧；流式读取请求体时即限制大小，避免一次性读入超大文件。
- 图片与视频分析内容在服务端从文件读取并转为 data URL，不把服务器路径暴露给前端或模型；附件读取响应使用 `X-Content-Type-Options: nosniff` 与正确 `Content-Type`/`Content-Disposition`。
- 同一会话的附件读取、绑定与清理保持现有同步数据库模式，路由采用普通 `def` 或线程池执行阻塞 I/O，不做事件循环内阻塞操作。

## Risks / Trade-offs

- [多模态消息增大 token 消耗或超过模型上下文] → 默认每分钟 8 帧且单次最多 120 帧，由 skill 引导按指令选择帧数与时间范围；帧图片限制最长边；provider 超限时返回模型错误且不崩溃。
- [不同 provider 对内容列表兼容性差异] → 复用现有 `text`/`image_url` OpenAI 兼容形状与 Ollama/Gemini 适配逻辑；对不支持视觉的已知模型提前报错，并补充各 provider 路径现有单测覆盖。
- [视频抽帧耗时影响发送延迟] → 上传时只生成缩略图并校验有效画面，抽帧在工具调用时按需执行并按下标缓存；限制时长、帧数与时间范围；抽帧失败返回可读工具错误。
- [harness 与内置循环行为不一致] → 共用服务端附件展开与抽帧工具；内置 skill 只有在 agent mode 自动加载，内置循环依靠工具 schema 与消息提示；sidecar 契约测试覆盖文本、当前图片、历史图片、工具多帧图片与纯文本回归，确保结构不被字符串化。
- [暂存上传泄漏磁盘或跨用户访问] → 24 小时 TTL 惰性/启动清理，所有读取与绑定校验所有者及会话权限，删除会话清理文件，路径完全由服务端生成。
- [视频/图片提示词注入或恶意内容] → 附件作为用户输入而非系统指令进入模型；不支持危险格式并在前端/服务端双重校验；错误响应不回显存储路径。

## Migration Plan

1. 新增数据库迁移创建 `chat_attachment` 表（含索引），更新 `myVision/models.py` 与清理/启动钩子；现有数据库可直接升级，无需迁移旧消息。
2. 后端先上线上传、读取、绑定、校验与附件展开；未携带 `attachment_ids` 的旧客户端请求保持字节级兼容。
3. 前端上线媒体上传入口、待发送卡片、消息附件渲染与国际化；旧纯文本和事件附件消息保持现有解析路径。
4. 更新 OpenJiuwen sidecar 契约与 driver，确保与 Frigate 同时部署；旧版 Frigate 发送字符串时 sidecar 仍可工作。若需要回滚，可先关闭/隐藏前端上传入口并回退 sidecar，已保存的附件引用消息仍可读取或按旧格式显示；数据库表可保留无害。
