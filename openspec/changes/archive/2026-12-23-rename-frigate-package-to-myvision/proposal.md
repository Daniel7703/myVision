# Proposal

## Why

仓库里的 Python 包仍叫 `frigate`，与产品名 myVision 不一致，源码、测试、脚本、镜像、文档与 OpenSpec 里有数千处引用。统一改成 `myVision`，让仓库结构、导入名与运行时标识符都和对外名称对齐。

## What Changes

- 目录与包名一起改：`frigate/` 改为 `myVision/`，导入名变为 `myVision.*`，不加兼容别名。**BREAKING**（面向开发者与运维）：`python -m frigate` 变为 `python -m myVision`，`python3 -u -m frigate.test` 变为 `python3 -u -m myVision.test`。
- 运行时标识符全部跟随：日志器名、统计键 `frigate.full_system` 改为 `myVision.full_system`、日志服务名 `frigate` 改为 `myVision`、线程与进程名、schema id、动态导入的模块路径。**BREAKING**：`logger.logs` 里旧的 `frigate.*` 键不再生效；`GET /api/logs/{service}` 的 `frigate` 改为 `myVision`；通过 MQTT 发布的统计键随之变化。
- `FRIGATE_ROOT_SERVICES` 的匹配值严格改成 `myVision`。**BREAKING**：现有 `FRIGATE_ROOT_SERVICES=frigate` 不再生效；系统启动时对该环境变量里无法匹配任何已知服务标签的条目给出可读警告。
- 协议常量与部署身份保持不变：MQTT 主题与默认值（`topic_prefix`、`client_id`）、JSON-RPC 方法 `frigate/take_extra_user_messages`、Home Assistant 服务 `frigate.review_summarize`、文档域名、`FRIGATE_*` 变量名、Linux 用户 `frigate`、`/opt/frigate`、`/workspace/frigate`、`/media/frigate`、镜像 stage 与 tag、MCP 服务器名与 `mcp_frigate_` 工具前缀、磁盘数据目录 `share/frigate/runtimes`。
- 默认数据库文件改名为 `myVision.db`（`DEFAULT_DB_PATH`）。**BREAKING**（面向运维）：没有显式设置 `database.path` 的现有安装，首次启动时把配置目录里的 `frigate.db` 改名为 `myVision.db`（连同 `-wal` 与 `-shm` 伴随文件），只迁移一次；显式设置 `database.path` 的安装不受影响。迁移前的备份固定为数据库同目录的 `backup.db`。
- 路径引用全部更新：镜像的 `COPY` 与 `compileall`、devcontainer 软链、`Makefile`、CI 工作流、`.devrun`、`.gitignore`、`mypy.ini` 的模块段、ruff 与 mypy 的路径参数。
- 文档与 OpenSpec 同步：docs 路由目录 `docs/docs/frigate` 改为 `docs/docs/myVision`，`docs/sidebars.ts` 的文档 id、docs 内部链接与前端两处文档链接一并更新；主规格与归档变更里的 `frigate/` 源码路径引用同步更新。
- 不新增功能，不改变检测、录像与通知的行为。

## Capabilities

### New Capabilities

- `package-identity`: 包名与运行时标识符的命名契约，包括哪些标识符跟随包名、哪些协议常量与部署身份保持不变、默认数据库文件名与一次性迁移、旧配置键失效时的可读反馈。

### Modified Capabilities

- `activity-context-profiles`: "选择活动场景后填充提示词"需求里引用的源码路径改为 `myVision/activity_contexts.py`。

## Impact

- 后端：`myVision/`（原 `frigate/`，834 个 Python 文件，其中 721 个文件含导入，共 3271 行导入语句，另有 1248 处 `frigate.` 字面量）、`migrations/`、`scripts/`、`testing-scripts/`、根目录的 `generate_*.py`、镜像内 `docker/main/rootfs/usr/local/{ffmpeg,go2rtc,nginx}` 下的辅助脚本。数据库改名涉及 `myVision/const.py`（`DEFAULT_DB_PATH`）、`myVision/config/database.py`（默认值）、`myVision/app.py`（`init_database` 里的一次性改名）与 `myVision/genai/skill_runtime.py`（拒绝的输入根）。
- 镜像与开发环境：`docker/main/Dockerfile`、`docker/main/rootfs/etc/s6-overlay/s6-rc.d/frigate/run`、`docker/main/rootfs/etc/s6-overlay/s6-rc.d/prepare/run`（两条旧路径迁移要同时认得新旧数据库文件名）、`docker/main/rootfs/usr/local/bin/fix-ownership`（注释）、`docker/chat-agent/chat_harness/agents.py` 与 `docker/chat-agent/README.md`（`CONFIG_ROOT_MARKERS`）、`.devcontainer/devcontainer.json`、`docker-compose.yml`、`Makefile`、`.devrun/*`、`.github/workflows/{pull_request,ci}.yml`、`.github/pull_request_template.md`、`.gitignore`。
- 工具配置：`myVision/mypy.ini` 的模块段、CI 里 ruff 与 mypy 的路径参数。
- 前端：`web/src/components/Statusbar.tsx`（统计键）、`web/src/pages/Logs.tsx`（日志服务名）、`web/src/views/system/StorageMetrics.tsx` 与 `web/src/components/overlay/LogInfoDialog.tsx`（文档链接）、`web/e2e/specs/system-health.spec.ts`、源码注释里的路径。
- API：`GET /api/logs/{service}` 的枚举值变化，需要用 `python3 generate_api_auth_spec.py` 重新生成 `docs/static/frigate-api.yaml`。
- 文档：`docs/docs/frigate` 改为 `docs/docs/myVision`、`docs/sidebars.ts`、docs 内部链接、`docs/docs/configuration/advanced/system.md` 与 `docs/docs/configuration/authentication.md` 里的日志器名示例；默认数据库文件名出现在 `docs/docs/configuration/advanced/reference.md`、`docs/docs/configuration/advanced/system.md`、`docs/docs/configuration/genai/config.md`、`docs/docs/frigate/updating.md` 与 `docs/docs/troubleshooting/common_errors.md`。
- OpenSpec：`openspec/specs/activity-context-profiles/spec.md`、两个进行中的变更、193 个归档变更。
- 运维：现有 `logger.logs` 的 `frigate.*` 键需要改成 `myVision.*`，`FRIGATE_ROOT_SERVICES=frigate` 需要改成 `myVision`。没有显式设置 `database.path` 的安装不需要为数据库改名做任何动作，首次启动会自动把 `frigate.db` 改名为 `myVision.db`；显式设置 `database.path` 的安装不受影响。
