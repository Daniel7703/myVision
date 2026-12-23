# Tasks

## 1. 本地视频列表与路径约束

- [x] 1.1 新建 `myVision/api/local_video.py` 路由模块，定义受支持的视频扩展名、媒体根目录常量和仅供管理员使用的路由依赖，并在 `myVision/api/fastapi_app.py` 注册；验证：应用启动后 OpenAPI 中存在本地视频路由，且未登录请求返回 401
- [x] 1.2 实现本地视频路径校验辅助函数，使用真实路径、父目录相等、`lstat` 非符号链接、扩展名和可读性检查；验证：单测覆盖路径穿越、媒体根目录外路径、子目录文件、符号链接和不可读文件
- [x] 1.3 实现 `GET /local_videos`，只扫描媒体根目录第一层，跳过隐藏项、目录、符号链接和不支持的扩展名，返回名称、路径、大小和修改时间并按名称排序；验证：单测覆盖过滤、排序和空目录，HTTP 测试覆盖管理员访问
- [x] 1.4 统一本地视频接口的错误响应，区分路径无效、文件不存在、文件不可读和不支持的格式，且不泄露媒体根目录外的信息；验证：HTTP 测试断言各错误的状态码和消息，不包含服务器绝对目录内容

## 2. 视频探测与配置生成

- [x] 2.1 实现 `POST /local_videos/probe`，复用现有 `ffprobe_stream` 返回编码、宽高、帧率、时长和容器信息；验证：单测覆盖正常视频、损坏文件、纯音频文件和探测失败
- [x] 2.2 实现后端检测尺寸和帧率派生函数，短边目标 720 像素、不放大、宽高取偶数，帧率限制在 1 到 10；验证：单测覆盖 480p、720p、1080p、4K、竖屏和异常帧率
- [x] 2.3 实现本地视频摄像头配置构造，生成 `-stream_loop -1 -re`、`detect`/`record` 角色、`live.streams` 和同名 go2rtc 流；验证：单测断言完整配置结构和探测派生值
- [x] 2.4 实现 go2rtc 安全来源判断和内部符号链接别名，对包含空格、引号、`#` 或无法安全替换的文件名生成确定性别名，安全文件名直接使用原路径；验证：单测覆盖安全路径、空格路径、别名幂等、媒体根目录只读失败

## 3. 摄像头创建与原子写入

- [x] 3.1 从 `PUT config/set` 提取可复用的配置写入核心，保留文件锁、YAML 更新、解析校验、失败恢复和运行时配置切换，并让原接口改用该核心；验证：现有配置写入 HTTP 测试全部通过
- [x] 3.2 实现 `POST /local_videos/cameras`，校验摄像头名称、重复摄像头名和重复 go2rtc 流名，重新探测文件后在同一次配置写入中保存摄像头和 go2rtc 配置；验证：单测覆盖成功、重名 409、探测失败不写配置和无效名称
- [x] 3.3 创建配置写入成功后立即添加同名 go2rtc 流，更新失败时返回 `preview_ready: false` 和可见警告而不是回滚已保存配置；验证：HTTP 测试模拟 go2rtc 失败，断言配置已持久化且响应包含警告
- [x] 3.4 处理别名和配置写入失败时的清理，确认摄像头删除或禁用不会删除、移动或改写源视频；验证：单测覆盖配置失败删除新建别名、成功后保留别名，以及删除摄像头后源文件仍存在
- [x] 3.5 为列表、探测和创建接口补充管理员权限测试，并确认普通用户无法调用；验证：HTTP 测试覆盖管理员成功、未认证 401 和非管理员 403

## 4. 添加摄像头向导

- [x] 4.1 在 `web/src/types/cameraWizard.ts` 和前端 API 层增加本地视频列表、探测和创建类型及请求函数；验证：`npx tsc --noEmit` 通过
- [x] 4.2 在 `CameraWizardDialog.tsx` 第一步增加“网络摄像头”和“本地视频”来源选择，本地视频模式展示文件列表、大小、修改时间和空状态提示；验证：新增 E2E 覆盖来源切换、文件列表和空状态
- [x] 4.3 选择文件后自动调用探测接口，展示分辨率、帧率、时长和编码，并复用 `calculateDetectDimensions` 展示检测尺寸；验证：E2E 断言探测参数和检测尺寸展示
- [x] 4.4 本地视频保存分支调用 `POST /local_videos/cameras`，跳过前端单独的配置和 go2rtc 写入，展示重启提示和 `preview_ready` 警告；验证：E2E 断言请求体、成功提示、警告和失败时不关闭向导
- [x] 4.5 为本地视频模式补充英文和简体中文文案到 `views/settings`，不硬编码用户可见字符串；验证：`npm run i18n:extract:ci` 通过，E2E 覆盖中文界面无裸 key
- [x] 4.6 保持现有 RTSP、ONVIF、Reolink 和 PTZ 向导流程不变；验证：现有 `camera-wizard-step1`、Reolink 和 PTZ E2E 全部通过

## 5. 文档与 API 契约

- [x] 5.1 新增 `docs/docs/configuration/local_video.md` 并加入 `docs/sidebars.ts` 的 Cameras 分类，说明文件放置位置、仅第一层、支持格式、循环播放、源文件保留、重启要求、go2rtc 依赖和编码限制；验证：文档链接和侧边栏条目可解析，示例路径与配置可复制执行
- [x] 5.2 重新生成 API 文档，确保新增接口的管理员权限被记录；验证：`.venv/bin/python generate_api_auth_spec.py` 后 `.venv/bin/python generate_api_auth_spec.py --check` 通过
- [x] 5.3 检查新增接口不改变现有摄像头配置和 go2rtc 配置的公开契约；验证：现有 API 契约测试通过，文档中说明新增接口与现有接口的差异

## 6. 集成验证

- [x] 6.1 运行本地视频、配置写入和 go2rtc 相关后端测试，确认列表、探测、创建、权限、失败回滚和预览警告全部通过；验证：针对性 `unittest` 命令全部通过
- [x] 6.2 运行新增和现有摄像头向导 E2E，确认本地视频流程和网络摄像头流程都通过；验证：Playwright 桌面与移动项目全部通过
- [x] 6.3 运行 `uvx ruff format --check myVision/`、`uvx ruff check myVision/`、`.venv/bin/python -m mypy --config-file myVision/mypy.ini myVision`、`npm run lint` 和 `npx tsc --noEmit`；验证：全部命令通过
- [x] 6.4 运行完整后端测试和完整前端 E2E，确认没有跨模块回归；验证：`.venv/bin/python -u -m myVision.test` 和 `npm run e2e` 全部通过

## Workflow follow-up

- 在实现和验证完成后归档本变更。
- 归档后确认 `local-video-camera-source` 主规格已更新。
