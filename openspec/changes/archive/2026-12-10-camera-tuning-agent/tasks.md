# Tasks

## 1. 白名单与配置读取

- [x] 1.1 在 `myVision/genai/camera_tuning.py` 定义白名单、类型、上下界与路径解析，拒绝绝对路径、`..` 和数组下标（验证：单测覆盖每个允许字段、非法路径、越界值与 `detect` 宽高成对规则）。
- [x] 1.2 在 `myVision/genai/tool_registry.py` 增加 `get_camera_config` 只读工具，按分区返回白名单叶子与范围（验证：单测断言返回不含 `mask`、`ffmpeg`、`onvif`、`record`、`live`，且越权摄像头被拒绝）。
- [x] 1.3 在 `myVision/api/chat.py` 注册 `get_camera_config` 实现，读取运行时配置并按 `allowed_cameras` 过滤（验证：工具执行测试覆盖正常摄像头、越权摄像头与非法分区）。

## 2. 健康观测

- [x] 2.1 实现 `get_camera_health` 的数据聚合：当前 `/stats` 快照、窗口内 `/stats/history` 样本、检测器耗时与 review 计数（验证：单测用固定样本断言字段、窗口过滤与 `history_complete` 标记）。
- [x] 2.2 注册工具并限制 `window_minutes` 为 1 到 1440（验证：工具测试覆盖默认值、边界值、非法值，断言不启动后台线程）。
- [x] 2.3 确保只返回允许摄像头的数据且不返回图像或日志正文（验证：单测断言响应键集合与越权拒绝）。

## 3. 试参生命周期

- [x] 3.1 实现 `TrialRegistry`：登记、查询、按 run 回滚、惰性过期清理与每摄像头单活跃试参约束（验证：单测覆盖创建、重复创建、过期、按 run 清理与线程安全）。
- [x] 3.2 实现 `apply_camera_trial`：admin 校验、白名单校验、抓取基线、走 `skip_save` 内存路径应用、返回 trial_id 与过期时间（验证：工具测试断言 `config.yml` 未变、内存值更新、非 admin 拒绝）。
- [x] 3.3 实现 `end_camera_trial` 的 `keep` 与 `discard`，并接入 run 终态回滚（验证：单测断言 discard 恢复基线、keep 保留内存、run 结束后自动回滚）。
- [x] 3.4 增加 `chat.camera_tuning.trial_timeout_minutes` 配置与默认值 30（验证：配置解析测试覆盖默认值、边界与非法值）。

## 4. 补丁产物

- [x] 4.1 实现 `create_config_patch`：校验 admin、会话上下文、白名单与摄像头权限，计算 before/after（验证：工具测试覆盖成功、无会话、非白名单字段、无权限）。
- [x] 4.2 生成补丁 YAML 与结构化预览，复用变更 A 的产物存储登记为 `kind: "yaml"`（验证：单测断言产物行、文件存在、预览含 `category/config_patch/changes/requires_restart/status`）。
- [x] 4.3 实现后端重启映射，输出 `requires_restart` 与 `restart_fields`（验证：表驱动测试覆盖 motion/objects/review 热应用与 detect 维度需要重启）。

## 5. 应用端点与备份

- [x] 5.1 为 `apply_config_set` 增加内部 `backup` 参数，在 `FileLock` 内写盘前备份 `config.yml` 并保留最近 5 份（验证：单测断言备份内容、时间戳命名、超过 5 份时最旧被删、复制失败不写配置）。
- [x] 5.2 新增 `POST /camera_tuning/patches/{artifact_id}/apply`：admin、会话归属、摄像头范围、漂移检查、已应用冲突与成功标记（验证：HTTP 测试覆盖成功、403、409 漂移、重复应用与产物状态更新）。
- [x] 5.3 应用失败时保持配置不变并保留备份（验证：HTTP 测试注入校验失败，断言 YAML 原样、备份存在、产物仍 pending）。
- [x] 5.4 重新生成 API 认证 spec（验证：`python3 generate_api_auth_spec.py` 后 `python3 generate_api_auth_spec.py --check` 通过）。

## 6. 实时开关修正与调参 skill

- [x] 6.1 修正 `set_camera_state` 枚举为 `recordings`，移除 mask/zone 子命令宣称并返回可读错误（验证：工具测试断言录像开关成功、`record` 不再出现、`motion_mask` 被拒绝）。
- [x] 6.2 新增 `skills/camera-tuning/SKILL.md`，写明流程、白名单、回滚与人工应用规则（验证：现有 skill 发现测试通过，新增断言该 skill 可加载且 front matter 合法）。
- [x] 6.3 更新 `docs/docs/configuration/genai/config.md` 的调参与工具说明（验证：文档链接检查通过，工具名与白名单一致）。

## 7. 前端补丁预览与应用

- [x] 7.1 在 `ChatArtifactPanel` 识别 `preview.category === "config_patch"`，渲染变更表格、理由、观测指标与重启提示（验证：组件测试或 e2e 断言表格与提示可见）。
- [x] 7.2 增加「应用补丁」按钮，调用应用端点并处理成功、漂移、失败三种结果（验证：e2e 模拟 200/409/400，断言状态变化与错误展示）。
- [x] 7.3 非管理员不显示应用按钮，所有文案走 `views/chat` 并补齐可访问名称（验证：e2e 断言非 admin 无按钮、文案来自翻译键、按钮有可访问名称）。

## 8. 测试与文档

- [x] 8.1 补齐后端单测与 HTTP 测试，覆盖白名单、试参、补丁、应用与备份（验证：相关测试文件全部通过）。
- [x] 8.2 补齐前端 e2e 与类型检查（验证：`npm run lint`、`npm run build` 与目标 e2e 通过）。
- [x] 8.3 更新配置文档与示例，说明试参不落盘、补丁需人工应用、备份位置与保留数量（验证：文档内容与实现常量一致）。

## 9. 集成检查

- [ ] 9.1 运行后端全量测试与格式检查（验证：`python3 -u -m myVision.test`、`uvx ruff@0.17.6 check myVision/`、`uvx ruff@0.17.6 format --check myVision/` 通过）。
- [x] 9.2 手工链路验证：读配置、采基线、试参、采样、生成补丁、在面板应用、确认备份与热应用（验证：记录每步输出与配置差异）。
- [x] 9.3 运行 OpenSpec 校验（验证：`openspec validate --change camera-tuning-agent --strict` 通过）。
