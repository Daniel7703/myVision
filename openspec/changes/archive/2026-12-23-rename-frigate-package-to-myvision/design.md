# Design

## Context

当前状态（动机见 `proposal.md` 的 Why）：

- `./frigate` 是 Python 包：834 个 `.py` 文件，含 `__init__.py`、`__main__.py` 与生成的 `version.py`。它从不 pip 安装（`.venv` 的 site-packages 里没有 `frigate`，`pyproject.toml` 只有 ruff 配置），只从工作目录导入。
- 引用规模：721 个文件、3271 行导入语句；1248 处 `"frigate.<...>"` 字面量（多数是 `unittest.mock.patch` 目标与动态导入模块路径，另有线程名、进程名、日志器名、统计键）；`frigate/mypy.ini` 用模块路径做配置段。
- 镜像用 `COPY frigate frigate/` 与 `compileall /opt/frigate/frigate` 部署；devcontainer 用软链；`.devrun` 把仓库挂到 `/opt/frigate` 并执行 `python -m frigate`；`Makefile` 写 `frigate/version.py` 并执行 `python3 -u -m frigate.test`；CI 把 `frigate` 当作 ruff 与 mypy 的路径参数。
- 多进程：`frigate/app.py` 在 forkserver 下启动多个 `Process` 子类，子进程按模块名导入；配置与 Plus 客户端会被 pickle 传给工作进程。
- 动态导入点：品牌摄像头 provider、检测训练 runner 与 evaluation、GenAI 插件、检测器插件、运行时依赖清单。
- 对外可见标识符：日志器名；统计键 `frigate.full_system`（前端 `Statusbar.tsx` 用可选链读取，不匹配时静默失效）；日志服务枚举 `["frigate", "nginx", "go2rtc"]` 映射到 `/dev/shm/logs/frigate/current`；线程与进程名；基准测试 schema id；`FRIGATE_ROOT_SERVICES` 的服务标签（`service_is_granular_root` 精确比对，调用方是 `resolve_ffmpeg_path` 的默认值与 s6 启动脚本参数，以及 `runtime_deps.py` 里写死的标签）。
- 必须保持的字符串：部署身份（`/opt/frigate`、`/workspace/frigate`、`/media/frigate`、镜像 stage 与 tag、Linux 用户 `frigate`、`/tmp/frigate-root`、`/dev/shm/.frigate-is-stopping`、`/etc/letsencrypt/live/frigate`）、协议常量（MQTT 主题与默认值、JSON-RPC 方法、Home Assistant 服务、MCP 服务器名与 `mcp_frigate_` 前缀、文档域名、`FRIGATE_` 开头的变量名）、磁盘数据目录 `share/frigate/runtimes`、s6 服务目录名与日志目录 `/dev/shm/logs/frigate`。
- 数据库：`frigate/const.py` 的 `DEFAULT_DB_PATH` 是 `{CONFIG_DIR}/frigate.db`，同时是 `DatabaseConfig.path` 的默认值；`frigate/app.py` 的 `init_database` 用 `database_backup_path()` 把迁移前备份固定为数据库同目录的 `backup.db`（已实现，不依赖数据库文件名，所以改名后不会被复制到自身）；`frigate/genai/skill_runtime.py` 把 `DEFAULT_DB_PATH` 列为拒绝的输入根。仓库里写死 `frigate.db` 的位置：`docs/docs/configuration/advanced/{reference,system}.md`、`docs/docs/configuration/genai/config.md`、`docs/docs/frigate/updating.md`、`docs/docs/troubleshooting/common_errors.md`、`docker/main/rootfs/etc/s6-overlay/s6-rc.d/prepare/run`（Home Assistant add-on 与 `/media/frigate` 两条旧路径迁移）、`docker/main/rootfs/usr/local/bin/fix-ownership`（注释）、`docker/chat-agent/chat_harness/agents.py` 与 `docker/chat-agent/README.md`（`CONFIG_ROOT_MARKERS`）。
- 文档：`docs/docs/frigate` 是路由目录（9 个页面），`docs/sidebars.ts` 用文档 id 引用，docs 里有 47 处 `](/frigate/` 内部链接，前端有两处 `frigate/installation#...` 链接；Docusaurus 构建遇到断链会失败。
- OpenSpec：201 个文件引用 `frigate/`，主规格里只有 `activity-context-profiles` 的一行需要改，`dev-harness` 与 `flow-counting` 的两处在保持清单内。

约束：不加兼容别名；`FRIGATE_ROOT_SERVICES` 严格改名；协议常量不变；不引入新依赖；用户的 `config/config.yml` 只有 `/media/frigate` 路径，没有 `frigate.*` 日志键。

## Goals / Non-Goals

**Goals:**

- 一次机械、可审计的改名，配一份必须保持的字符串清单。
- 默认数据库文件改名为 `myVision.db`，没有显式设置 `database.path` 的现有安装自动迁移一次。
- 检测、录像、通知、MQTT 与对话行为零变化。
- 残留审计可重复执行，验证命令覆盖导入、多进程、镜像、前端与文档。

**Non-Goals:**

- 不改部署身份、协议常量、磁盘数据目录与 s6 服务目录名。
- 不加导入别名或过渡垫片。
- 不改前端测试夹具名（`frigate-test`、`frigateApp`）、cspell 词典名、docs 插件 id 与文档站的品牌文案。
- 不改 API 路径，只有日志服务枚举值变化。

## Decisions

### 1. 先移动目录，再按类别改写，不做全局替换

用 `git mv frigate myVision` 保留历史，然后按类别改写：导入语句、`frigate.` 字面量、动态导入模块路径、mypy 配置段、镜像与开发环境的路径引用、文档与 OpenSpec 文本。替换用带边界的模式（`from frigate`、`import frigate`、`"frigate.`、`'frigate.`、路径边界上的 `frigate/`），不用无边界的大小写不敏感替换。

理由：1248 处字面量多数是 patch 目标与模块路径，只改导入语句会漏掉；无边界替换会破坏必须保持的字符串。

备选方案：对所有文件做一次 sed（拒绝，会改坏 MQTT 默认值、镜像 stage、sidecar 协议名）；手工逐文件改（拒绝，规模太大且容易漏）。

### 2. 双向残留审计

审计同时检查两个方向：清单之外不应再有指向包的 `frigate` 引用；清单之内的字符串不应被改动。清单写在本设计里，审计用固定的 grep 集合执行。

理由：单向审计只能发现漏改，发现不了误改。

### 3. 服务标签统一为 `myVision`，并对失效配置给出警告

服务名在四处统一为 `myVision`：日志服务枚举与日志去重比较、`resolve_ffmpeg_path` 的默认值与 s6 启动脚本参数、`runtime_deps.py` 里写死的标签、镜像内 `get_ffmpeg_path.py` 的默认值。`FRIGATE_ROOT_SERVICES` 严格只匹配 `myVision`；启动时对无法匹配任何已知标签的条目，以及 `logger.logs` 里以 `frigate.` 开头的键，各打一条可读警告，不阻止启动。

理由：严格改名会让现有运维配置静默失效，警告把静默失效变成可见失效。

备选方案：同时接受 `frigate` 与 `myVision`（拒绝，用户选择严格改名）；不做警告（拒绝，失效无迹可循）。

### 4. 日志目录路径不动，只改枚举与映射键

`/dev/shm/logs/frigate` 由 s6 的 `log-prepare` 与 `frigate-log` 服务维护，属于部署路径，保持不变；只把接口枚举与映射键从 `frigate` 改为 `myVision`。

理由：改目录要动 s6 接线，收益只是名字一致。

### 5. 动态导入与多进程靠运行时验证兜底

模块路径字面量随包名改写；验证用 pickle 往返测试、forkserver 子进程启动、插件加载测试。仓库里没有落盘的 pickle，所以没有数据迁移。

理由：模块名只在运行时进入 pickle，不存在历史数据。

### 6. 文档路由改为 `/myVision/`

`docs/docs/frigate` 改为 `docs/docs/myVision`，同步 `docs/sidebars.ts` 的文档 id、docs 内部链接与前端两处链接，用 `cd docs && npm run build` 验证（断链即失败）。

理由：用户要求路径引用全部更新；文档构建能把漏改的链接暴露出来。

备选方案：保留旧路由并加跳转（拒绝，会留下 `frigate` 路由）。

### 7. OpenSpec 文本同批更新

主规格的改动已写成 `activity-context-profiles` 的增量；两个进行中的变更与 193 个归档变更里的 `frigate/` 源码路径引用用同一套带边界的模式更新，`dev-harness` 与 `flow-counting` 的两处在保持清单内。

理由：用户要求含归档在内全部更新；归档内容只改路径前缀，语义不变。

### 8. 前端与生成文件跟随

`Statusbar.tsx` 的统计键、`Logs.tsx` 的默认服务名与请求路径、`system-health.spec.ts` 一并更新；日志枚举变化后用 `python3 generate_api_auth_spec.py` 重新生成 API 认证规格。配置标签不变，所以不需要重新生成配置翻译。

理由：统计键用可选链读取，不更新会静默失效；API 规格由 CI 的 `--check` 校验。

### 9. 验证按成本从低到高

导入审计 → `python3 -u -m myVision.test` → ruff → mypy → pickle 与 forkserver 用例 → 前端类型检查、lint 与相关 E2E → 文档构建 → 镜像构建 → `.devrun` 冒烟。

理由：先跑便宜的检查，避免在镜像构建上浪费失败循环。

### 10. 默认数据库文件改名为 `myVision.db`，并自动迁移一次

`DEFAULT_DB_PATH` 改为 `{CONFIG_DIR}/myVision.db`。`init_database` 在打开数据库之前做一次性迁移，条件是 `database.path` 没有被显式设置（用 `config.database.model_fields_set` 判断，仓库里已有同样的用法）：默认路径 `myVision.db` 不存在、同目录的 `frigate.db` 存在时，把 `frigate.db` 改名为 `myVision.db`，`-wal` 与 `-shm` 伴随文件存在时一并改名，并记录一条 info 日志。两个文件同时存在时不改名也不删除，只打一条警告并使用 `myVision.db`。显式设置 `database.path` 时不做任何改名。迁移前的备份仍由 `database_backup_path()` 固定为同目录的 `backup.db`。

理由：用户选择"自动迁移一次"。只改默认值会让现有安装静默使用新的空库，旧事件与录像元数据留在 `frigate.db` 里读不到；启动时改名让升级无感，并且只移动文件，不改内容。伴随文件一并改名是为了不丢掉只存在于 WAL 里的事务。

备选方案：只改默认值并打警告（拒绝，用户选择自动迁移）；保留 `frigate.db` 作为默认（拒绝，用户要求改名）；同时接受两个名字（拒绝，与严格改名一致）。

镜像里两条旧路径迁移（Home Assistant add-on 配置目录与 `/media/frigate`）在应用启动前运行，脚本要同时认得 `myVision.db` 与 `frigate.db`，否则旧目录里的数据库不会被搬到 `/config`，应用随后会在 `/config` 建一个空库。sidecar 的 `CONFIG_ROOT_MARKERS` 增加 `myVision.db` 并保留 `frigate.db`，两个名字都继续被拒绝。

## Risks / Trade-offs

- [无边界替换改坏必须保持的字符串] → 带边界模式加双向审计；重点复核 `mqtt.py`、`Dockerfile`、s6 脚本与 `docker/chat-agent`。
- [统计键不匹配导致界面静默失效] → 后端测试断言键名，E2E 健康页断言该键存在。
- [现有 `FRIGATE_ROOT_SERVICES=frigate` 静默失效] → 启动警告，文档写明新值 `myVision`。
- [现有 `logger.logs` 的 `frigate.*` 键失效] → 启动警告；用户当前配置没有这类键。
- [日志接口枚举变化影响外部调用方] → 作为破坏性变更写入提案与文档，前端同步更新，API 规格重新生成。
- [动态导入或 forkserver 子进程仍引用旧模块路径] → 字面量审计加运行时用例（子进程启动、插件加载）。
- [文档路由改名后构建因断链失败] → 一次性改完所有链接并跑文档构建。
- [混合大小写包名在大小写不敏感的文件系统上出问题] → 后端只支持 Linux；旧目录名已不存在，不会出现同名冲突。
- [改动面过大难以评审] → 机械改写按类别复核 `git diff --stat`，不含逻辑改动。
- [改写历史归档] → 只改路径前缀，内容语义不变。
- [现有安装的 `frigate.db` 没被读到] → 没有显式设置 `database.path` 时启动自动改名；两个文件并存时保留两者并告警。
- [改名时数据库还在打开状态或伴随文件丢失] → 迁移在 `init_database` 打开数据库之前执行，并一并改名 `-wal` 与 `-shm`。
- [回滚后默认路径找不到数据库] → 迁移计划写明回滚时把文件改回 `frigate.db` 或设置 `database.path`。

## Migration Plan

- 除数据库文件的一次性改名外没有数据迁移：没有落盘 pickle，新名字在重启后生效。没有显式设置 `database.path` 且配置目录里有 `frigate.db` 的安装，首次启动时该文件被改名为 `myVision.db`；显式设置 `database.path` 的安装不受影响。
- 顺序：后端包与测试 → 镜像与开发环境文件 → 前端 → 文档与 OpenSpec 文本 → 生成文件（`python3 generate_api_auth_spec.py`）。
- 运维动作：`logger.logs` 的 `frigate.*` 键改为 `myVision.*`；`FRIGATE_ROOT_SERVICES=frigate` 改为 `myVision`；MQTT 主题前缀与客户端标识不变；日志接口路径由 `/api/logs/frigate` 变为 `/api/logs/myVision`。
- 回滚：回退该提交即可，旧包名立即恢复可用；数据库文件已在首次启动时改名为 `myVision.db`，回滚后默认路径回到 `frigate.db`，需要把文件改回 `frigate.db` 或在配置里设置 `database.path`。
- 部署身份不变，卷、镜像 tag 与运行用户都不需要调整。
