# Tasks

## 1. 可行性 spike

- [x] 1.1 在运行中的 go2rtc 上验证空 stream 创建方式，尝试 `PUT /api/streams/<name>` 无 `src` 请求，确认 `GET /api/streams` 能看到该 stream；验证：记录请求、响应和 `GET` 结果，若失败则记录配置写入加重启的回退步骤
- [x] 1.2 在本地 Chromium 上用 Playwright 假摄像头验证 `getUserMedia`、`RTCPeerConnection` 和 WHIP 发布到临时 go2rtc，确认 go2rtc 出现 producer 且 RTSP 输出 H.264；验证：记录 SDP codec、201、producer 和 ffprobe 结果
- [x] 1.3 在目标鸿蒙浏览器上重复 1.2，并验证 Wake Lock、自签名或受信任 TLS、页面隐藏时停止轨道；验证：记录首帧、延迟、发热、断线和浏览器版本
- [x] 1.4 验证现有 `/auth` 对 `dst` 发布请求的行为，确认新增 scoped token 分支不会影响普通 JWT 和受限角色；验证：用 admin、受限角色、无 token 三种请求复现当前结果并记录
- [x] 1.5 记录目标浏览器能力矩阵和 Go/No-Go 结论；验证：`spike.md` 明确 H.264、WHIP、Wake Lock、TLS 结论，并决定继续 Web-only 还是回退到方案 A

## 2. 后端状态与配对 API

- [x] 2.1 实现 `/config/.phone_camera_state.json` 的读取、写入、进程内锁和临时文件原子替换；验证：单测覆盖文件缺失、损坏、并发写入和版本号更新
- [x] 2.2 实现一次性 pairing code 的生成、hash 存储、10 分钟过期和单次使用；验证：单测覆盖正常换取、重复使用、过期和错误 code
- [x] 2.3 实现设备 token 的签发和校验，claims 包含 `scope=phone_publish`、`camera`、`ver`、`exp`；验证：单测覆盖有效 token、篡改签名、过期、错误 scope、错误 camera 和错误 ver
- [x] 2.4 实现管理员 API：创建、列表、详情、删除、撤销和重新配对手机摄像头，并限制为 admin；验证：API 测试覆盖 200、403、404 和名称冲突
- [x] 2.5 实现 `POST /api/phone_camera/pair` 配对码换取设备 token，加入基本限流和明确错误码；验证：用 curl 走通配对流程，并测试过期、重放和错误 code
- [x] 2.6 更新 OpenAPI 鉴权说明并运行 `python3 generate_api_auth_spec.py`；验证：`python3 generate_api_auth_spec.py --check` 通过，新增端点出现在 `docs/static/frigate-api.yaml`
- [x] 2.7 在 `docs/docs/configuration/phone_camera.md` 记录配对 API、token 安全边界和 curl 示例；验证：按文档命令实际调用一次配对和撤销接口

## 3. 发布鉴权与 go2rtc 接入

- [x] 3.1 在 `myVision/api/auth.py` 增加 phone token 分支，只允许 `/api/go2rtc/webrtc` 且 `dst` 与 token 的 camera 一致；验证：单测覆盖有效请求、错误 dst、缺失 token、过期 token、已撤销 token 和非 webrtc 路径
- [x] 3.2 在 token 校验通过后更新 `last_publish_at`，并在撤销时递增版本号使旧 token 立即失效；验证：单测覆盖撤销后旧 token 被拒绝、重新配对后新 token 可用
- [x] 3.3 确认现有 `src` 检查和受限角色逻辑不会误伤 `dst` 发布；验证：集成测试同时请求 `src` 直播和 `dst` 发布，两者按预期分别放行或拒绝
- [x] 3.4 为发布鉴权补充日志和失败原因，避免记录完整 token；验证：日志测试确认只出现 camera、结果和截断标识，不出现 token 原文
- [x] 3.5 在 nginx 增加 `/api/phone_camera/pair` 公开 location（`auth_request off` 加 `limit_req`），并在 `auth_location.conf` 转发 `X-Phone-Camera-Token`；验证：未登录配对可通、发布 token 可被 `/auth` 读取、缺失或错误 token 被拒绝

## 4. 摄像头配置与 stream 生命周期

- [x] 4.1 实现创建手机摄像头配置：写入 `go2rtc.streams.<name>: null`、`rtsp://127.0.0.1:8554/<name>` 的 `preset-rtsp-restream` 输入、detect/record 角色和 `live.streams`；验证：配置单测断言 YAML 结构，并用 Frigate 配置校验器加载通过
- [x] 4.2 实现 go2rtc stream 生命周期：创建时写入 `phone:` 配置并重启 go2rtc，删除时移除配置并重启；验证：本地 go2rtc 上确认 stream 出现和消失
- [x] 4.3 实现删除和撤销时的清理：移除 camera 配置、go2rtc stream、状态文件和配对 code；验证：集成测试确认删除后没有孤立 stream、token 或配置项
- [x] 4.4 实现手机摄像头状态查询：在线/离线、最后推流时间和从未推流状态；验证：启动和停止 WHIP 发布后，API 返回值随之变化
- [x] 4.5 在 `docs/docs/configuration/phone_camera.md` 补充手写 YAML 示例和 `phone:` 不能写成 `phone: []` 的原因；验证：按文档示例启动一个测试摄像头，Frigate 能加载并显示

## 5. 前端 Phone Camera 向导与配对页

- [x] 5.1 在 Add Camera 流程中增加 Phone Camera 入口和对应路由/组件；验证：组件测试能打开入口，`npm run lint` 无新增错误
- [x] 5.2 实现创建流程：输入名称、调用创建 API、展示二维码或指向 `/phone-camera.html?code=...` 的配对链接并支持复制；验证：mock API 组件测试覆盖成功、名称冲突和网络错误
- [x] 5.3 实现配对详情：显示在线状态、最后推流时间、重新配对、撤销和删除操作；验证：组件测试覆盖各操作和确认对话框
- [x] 5.4 在配对页明确展示“必须保持浏览器前台和屏幕常亮、不支持锁屏/后台/7x24”的限制，以及 TLS 和 8555 网络提示；验证：快照或 E2E 断言文案存在，en 和 zh-CN 翻译键完整
- [x] 5.5 运行 `npm run i18n:extract:ci`、`npm run lint` 和 `npm run build`；验证：三条命令全部通过，新增文案只存在于 locale 文件
- [x] 5.6 增加 Playwright 用例覆盖创建、显示配对页、打开发布页和撤销入口；验证：`npx playwright test --config e2e/playwright.config.ts --grep="phone camera"` 通过

## 6. Web 发布页

- [x] 6.1 新增 `web/public/phone-camera.html` 及必要的静态 JS/CSS，作为独立发布页，不经过 React `ProtectedRoute`，使用相对 API 路径；验证：Vite build 后文件出现在构建根目录，nginx 可直接访问
- [x] 6.2 实现配对码读取或输入、`POST /api/phone_camera/pair`、设备 token 存储和地址栏 code 清理；验证：有效 code 换取 token，过期、重复和错误 code 显示明确错误
- [x] 6.3 实现 `getUserMedia({ facingMode: "environment" })`、H.264 优先、`RTCPeerConnection`、等待 ICE、POST SDP 到 `/api/go2rtc/webrtc?dst=` 并应用 answer；验证：SDP 为 H.264，ICE 为 connected，go2rtc producer 出现
- [x] 6.4 实现 Wake Lock、`visibilitychange` 停止轨道和关闭 PeerConnection、回前台重新确认；验证：切后台或锁屏后摄像头停止，回前台不自动恢复
- [x] 6.5 实现连接状态、码率、错误提示和断线重连，覆盖 TLS 不受信任、8555 不可达、H.264 不支持；验证：通过故障注入或改端口复现错误提示
- [x] 6.6 在目标鸿蒙浏览器上完成端到端验证：配对、WHIP 发布、Frigate detect/record、撤销后停止；验证：录制文件可回放，撤销后发布被拒绝，记录延迟和发热数据
- [x] 6.7 在 `docs/docs/configuration/phone_camera.md` 或发布页帮助区记录打开链接、配对、前台亮屏和故障排查步骤；验证：按文档从零完成一次推流

## 7. 集成验证

- [x] 7.1 端到端走通创建、配对、发布、检测、录像、撤销、重新配对和删除；验证：每一步的 API 返回、Frigate 状态和录像回放均符合预期
- [x] 7.2 验证两路手机摄像头同时在线，以及其中一路离线不影响另一路；验证：两路分别产生事件和录像，离线一路状态变为离线
- [x] 7.3 验证安全边界：错误 dst、过期 token、撤销 token、token 访问管理 API、HTTP 访问和 8555 不可达；验证：全部被拒绝或给出明确错误，不产生媒体会话
- [x] 7.4 运行后端定向测试、前端 lint/build/E2E 和目标浏览器兼容性验证；验证：所有命令通过，记录浏览器版本和结果
- [x] 7.5 检查文档中的命令、限制说明和实际行为一致，特别是前台亮屏、TLS 和端口要求；验证：按文档执行关键命令并对照 UI 文案

## Workflow follow-up

- 在实现和验证完成后，按项目流程归档该 change。
- 如果 Web-only spike 失败，先更新 `design.md` 和 `proposal.md` 的回退决策，再决定是否回退到方案 A 的手机 RTSP App。
- 归档前运行 `npx --no-install openspec validate "phone-camera-cplus" --strict`。
