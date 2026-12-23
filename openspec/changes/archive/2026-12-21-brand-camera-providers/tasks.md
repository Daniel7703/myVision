# Tasks

## 1. 配置模型、provider 注册表与脱敏

- [x] 1.1 新增 `myVision/config/brand_camera.py`，定义 `BrandCamerasConfig` 与 `BrandAccountConfig`（`provider`、按 provider 声明的类型化凭据字段、敏感字段使用与 `EnvString` 相同 `{FRIGATE_*}` 解析但校验错误不回显值的凭据类型、可选区域或主机），在 `myVision/config/__init__.py` 导出并在 `FrigateConfig` 增加顶层字段；对未知 provider、缺失必填凭据、非法主机给出可读校验错误。验证：新增 `myVision/test/test_config.py` 用例覆盖合法配置、未知 provider、缺字段、非法主机、旧配置不受影响，并运行 `.venv/bin/python3 -u -m unittest myVision.test.test_config` 通过。
- [x] 1.2 新增 `myVision/brand_camera/registry.py`，实现静态 provider 注册表：每个条目包含标识、显示名、能力集合（发现、实时流、事件片段）、发现作用域、凭据字段定义、接口来源与约束元数据，并提供按 provider 查询能力与约束的只读函数。验证：新增单元测试覆盖注册表标识唯一、能力查询、未知 provider、约束元数据完整性。
- [x] 1.3 扩展 `myVision/api/app.py` 的 `GET /api/config` 与 `myVision/util/config.py` 的脱敏逻辑，对 `brand_cameras.accounts.*` 的每个凭据字段调用 `redact_credential`，掩码沿用 `REDACTED_CREDENTIAL_SENTINEL`；确认 `apply_config_set` 对未修改掩码保持原值。验证：新增 HTTP 测试断言响应使用掩码且不含明文，新增配置写入测试断言未修改掩码不写入 YAML、替换与显式清除可保存。
- [x] 1.4 运行 `python3 generate_config_translations.py` 更新 `web/public/locales/en/config/*.json`，并同步 zh-CN 配置文案。验证：`rg` 确认新增配置字段说明存在，diff 只包含预期变化。

## 2. 账号管理与摄像头发现

- [x] 2.1 新增 `myVision/brand_camera/state.py`，实现 `/config/.brand_camera_state.json` 的读取、加锁写入、原子替换、版本号与孤儿条目忽略，提供按摄像头、按账号、按设备占用查询的函数。验证：新增单元测试覆盖并发写、损坏文件、旧版本、删除与孤儿条目忽略。
- [x] 2.2 新增 `myVision/api/brand_camera.py` 的 provider 与账号查询接口：列出注册表中的 provider、能力与约束，列出已配置账号及其脱敏凭据，全部仅管理员可访问。验证：新增 `myVision/test/http_api/test_http_brand_camera.py` 覆盖列表、约束内容、非管理员 403、响应不含凭据。
- [x] 2.3 实现发现接口：按账号与 provider 声明的作用域发现摄像头，返回稳定设备标识、显示名称与可用状态；失败按认证失败、网络不可达、账号下无设备、能力不支持、约束不满足分类返回可读原因，错误消息清洗凭据，请求带超时。验证：新增测试覆盖发现成功、认证失败、超时、能力不支持、约束不满足，并断言错误与日志不含凭据。
- [x] 2.4 为账号与发现接口补齐 `myVision/api/defs` 请求/响应模型，在 `myVision/api/fastapi_app.py` 注册路由并把新路由加入 `generate_api_auth_spec.py` 的 `ROUTERS`，然后运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`。验证：`python3 generate_api_auth_spec.py --check` 通过，新接口标注 admin 权限。

## 3. 实时流接入与故障隔离

- [x] 3.1 新增 `myVision/brand_camera/config.py`，实现品牌摄像头创建：把 provider 解析出的非受限流源写入 `go2rtc.streams.<name>`，创建消费 `rtsp://127.0.0.1:8554/<name>` 的摄像头配置（restream 预设、`detect` 与 `record` 角色），并写入状态条目；名称或同名流冲突时拒绝。验证：新增单元测试覆盖创建成功、名称冲突、解析失败，并断言写入的流源不是 `exec:`、`echo:`、`expr:` 或未声明的 `${VAR}`。
- [x] 3.2 接入与删除统一走 `apply_config_set` 加 `restart_go2rtc()`，失败时用第二次 `apply_config_set` 回滚并恢复旧服务状态；删除时移除摄像头配置、go2rtc 流与状态条目，且不影响其他摄像头。验证：新增测试覆盖 go2rtc 重启失败回滚、配置校验失败不写入、删除清理且其他摄像头保持可用。
- [x] 3.3 实现 provider 故障隔离与状态呈现：provider 异常只写入该账号与摄像头的最近错误状态，不影响其他摄像头的实时流、检测与录像；服务恢复或凭据更新后重新解析即可恢复，无需重建摄像头配置。验证：新增测试覆盖单账号失效、单 provider 超时不阻塞其他操作、恢复后重新建立流。
- [x] 3.4 实现首批 provider 适配（至少一个），以注册表条目加独立适配模块交付，适配只使用官方或文档化接口，能力缺失时显式报告。验证：新增测试覆盖该 provider 的发现、解析流源、能力声明与约束文案，并断言接口不可用时不返回空结果或模拟数据。

## 4. 事件片段拉取与媒体管理复用

- [x] 4.1 实现按需事件片段拉取：片段下载到 `EXPORT_DIR`（路径由 `export_video_path` 生成）并登记 `Export` 记录，使其纳入 `sync_exports` 与 `reset_exports` 生命周期；下载中断或 provider 报错时删除部分文件且不登记记录。验证：新增测试覆盖成功登记、媒体同步不误删、重置会清理、失败不留孤立文件。
- [x] 4.2 片段访问复用现有导出接口与 `myVision/api/media_auth.py` 的按摄像头授权，不新增媒体目录或旁路下载接口。验证：新增测试断言无权访问该摄像头媒体的用户被拒绝，管理员与有该摄像头权限的用户可访问。
- [x] 4.3 未声明事件片段能力的 provider 或接口不可用时拒绝拉取并给出可读原因。验证：新增测试覆盖能力不支持与接口不可用两种拒绝路径，并断言不产生任何媒体文件。

## 5. 连接信息品牌分支

- [x] 5.1 扩展 `myVision/api/camera_connection.py` 的 `_resolve_source`、`_stream_source_type`、`_capabilities` 与 `_connection_target`：品牌状态命中时返回品牌来源类型、provider 身份、账号标识与设备标识，实际消费的输入地址、go2rtc 流名与输入角色照常返回；无品牌状态时保持现有推断与自定义来源兜底（非网络 scheme 仍归为 custom）。验证：新增单元测试覆盖品牌来源，并回归网络、本地视频文件、本地视频目录、设备、手机、浏览器与自定义来源。
- [x] 5.2 实现 `PUT /cameras/{camera}/connection` 的品牌分支：只接受账号与设备绑定变更，保存时重新解析流源、保留输入角色、走 `apply_config_set` 加 `restart_go2rtc()` 并在失败时回滚；账号不存在、凭据失效或设备不在账号下时拒绝并保留原配置；共享 go2rtc 流拒绝修改并列出引用摄像头。验证：新增测试覆盖更换设备、账号或设备无效、共享流拒绝、独占流允许、失败回滚。
- [x] 5.3 品牌账号凭据沿用现有打码与显式显示路径：`GET /cameras/{camera}/connection` 只返回掩码，`/connection/raw` 仅管理员且带 `Cache-Control: no-store`；变更日志只记录摄像头名称、来源类型与字段类别。验证：新增 HTTP 测试断言默认打码、显式显示、非管理员 403，且响应与日志不含原始凭据。

## 6. 前端向导与连接信息界面

- [x] 6.1 扩展 `web/src/types/cameraWizard.ts` 的 `CameraSourceType` 与 `web/src/components/settings/CameraWizardDialog.tsx`：新增品牌来源分支与步骤（选择 provider、填写账号凭据、发现并选择设备、命名与确认），展示 provider 约束与不支持的能力，创建失败时保留已输入内容。验证：新增组件测试或 e2e 覆盖来源选项、约束展示、发现失败、名称冲突与创建成功。
- [x] 6.2 在 `web/src/components/settings/connection/CameraConnectionSection.tsx` 实现品牌展示与绑定编辑，并扩展 `web/src/types/cameraConnection.ts` 的来源类型联合体：来源类型、provider 身份、账号与设备、实际消费的输入地址与流名、共享流标记与拒绝提示、保存后的生效与重启提示。验证：e2e 覆盖展示、绑定更换、共享流拒绝与保存失败保留输入。
- [x] 6.3 凭据显示与隐藏复用现有 raw 接口交互并在关闭弹窗后重置；所有用户可见字符串使用 `t()`，补齐 `web/public/locales/en` 与 `zh-CN` 文案，包括 `views/settings.json` 的 `cameraManagement.connection.sourceTypes.*`。验证：`npm run i18n:extract` 后 `npm run i18n:extract:ci` 通过，e2e 断言默认打码、临时显示与关闭重置。

## 7. 集成校验

- [x] 7.1 运行后端静态检查：`ruff format --check myVision/`、`ruff check myVision/`、`.venv/bin/python3 -u -m mypy --config-file myVision/mypy.ini myVision`、`python3 generate_api_auth_spec.py --check`。验证：全部通过。
- [x] 7.2 运行后端测试分组：配置、品牌摄像头、连接信息、配置写入、媒体同步、导出与媒体授权相关模块。验证：`.venv/bin/python3 -u -m unittest` 指定模块全部通过，测试不依赖真实品牌账号或外网。
- [x] 7.3 运行前端检查与目标 e2e：`npm run lint`、`npm run build`，以及品牌摄像头与摄像头管理相关 spec 的 desktop 与 mobile 项目。验证：全部通过，现有摄像头向导与连接信息 spec 无回归。
