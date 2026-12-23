# Tasks

## 1. 后端包改名与服务标签

- [x] 1.1 用 `git mv frigate myVision` 移动目录，并改写包内全部导入语句与 `frigate.` 字面量（`unittest.mock.patch` 目标、动态导入模块路径、线程名、进程名、日志器名、统计键、schema id）。验证：`python3 -c "import myVision"` 成功；`grep -rn "from frigate\|import frigate\|\"frigate\.\|'frigate\." myVision --include='*.py'` 无结果。
- [x] 1.2 把 `myVision/mypy.ini` 的模块配置段改为 `myVision.*`。验证：`python3 -u -m mypy --config-file myVision/mypy.ini myVision` 通过。
- [x] 1.3 把服务标签统一为 `myVision`：日志服务枚举与日志去重比较、`resolve_ffmpeg_path` 的默认值、`runtime_deps.py` 里写死的标签、镜像内 `get_ffmpeg_path.py` 的默认值、主线程名；日志目录 `/dev/shm/logs/frigate` 保持不变。验证：更新 `myVision/test/test_runtime_deps.py`、`myVision/test/test_analytics_collectors_health.py`、`myVision/test/test_go2rtc_pid_stats.py`、`myVision/test/test_genai_benchmark_results.py` 等用例后，`python3 -u -m unittest myVision.test.test_runtime_deps myVision.test.test_analytics_collectors_health myVision.test.test_go2rtc_pid_stats` 通过。
- [x] 1.4 新增启动警告：`FRIGATE_ROOT_SERVICES` 中无法匹配任何已知服务标签的条目、`logger.logs` 中以 `frigate.` 开头的键各打一条可读警告，且不阻止启动。验证：新增用例覆盖"旧值给出警告并继续启动"与"新值生效且无警告"，`python3 -u -m unittest myVision.test.test_runtime_deps myVision.test.test_config` 通过。
- [x] 1.5 日志服务枚举变化后重新生成 API 认证规格。验证：`python3 generate_api_auth_spec.py` 后 `python3 generate_api_auth_spec.py --check` 通过，`docs/static/frigate-api.yaml` 的日志枚举为 `myVision`。
- [x] 1.6 把 `myVision/const.py` 的 `DEFAULT_DB_PATH` 改为 `{CONFIG_DIR}/myVision.db`，并在 `myVision/app.py` 的 `init_database` 打开数据库之前实现一次性改名：`database.path` 未显式设置（`config.database.model_fields_set` 里没有 `path`）、默认路径不存在而同目录 `frigate.db` 存在时，把 `frigate.db` 连同存在的 `-wal` 与 `-shm` 改名为 `myVision.db` 并记录 info 日志；两个文件并存时保留两者、告警并使用 `myVision.db`；显式设置 `database.path` 时不改名；迁移前备份仍由 `database_backup_path()` 固定为同目录 `backup.db`。验证：`python3 -u -m unittest myVision.test.test_app_database_backup` 通过，新增用例覆盖未设置、显式设置、两个文件并存、伴随文件改名与默认路径为 `/config/myVision.db`。

## 2. 包外的 Python 引用

- [x] 2.1 改写 `migrations/`、`scripts/`、`testing-scripts/`、根目录 `generate_*.py`、`web/e2e/fixtures/mock-data/generate-mock-data.py`、`docker/main/rootfs/usr/local/{ffmpeg,go2rtc,nginx}` 下的辅助脚本、`docker/chat-agent/smoke/smoke_approval.py` 里的 `frigate` 导入与模块路径；sidecar 的 `DEFAULT_SERVER_NAME`、`mcp_frigate_` 前缀与 `frigate/take_extra_user_messages` 不动。验证：`grep -rn "from frigate\|import frigate\|\"frigate\." migrations scripts testing-scripts generate_*.py web/e2e/fixtures docker/main/rootfs docker/chat-agent/smoke` 无结果。
- [x] 2.2 更新 `scripts/run-regression-tests.sh` 的模块路径与用法说明。验证：`bash -n scripts/run-regression-tests.sh` 通过，且脚本里的模块前缀为 `myVision.test`；`python3 -u -m unittest myVision.test.test_regression_hardening` 通过。

## 3. 镜像、运行脚本与开发环境

- [x] 3.1 更新 `docker/main/Dockerfile`（`COPY myVision myVision/`、`compileall /opt/frigate/myVision`）、devcontainer 软链（`/workspace/frigate/myVision` 指向 `/opt/frigate/myVision`）、s6 启动脚本的参数与 `python3 -u -m myVision`。验证：`grep -n "frigate" docker/main/Dockerfile docker/main/rootfs/etc/s6-overlay/s6-rc.d/frigate/run` 只剩 stage、运行用户、镜像源等保持项；本地可用 Docker 时 `docker buildx build --target=frigate --file docker/main/Dockerfile .` 成功。
- [x] 3.2 更新 `Makefile`（`> myVision/version.py`、`python3 -u -m myVision.test`）、`.devrun/inner.sh`（`python -m myVision`）、`.devrun` 其余脚本、`.gitignore`（`myVision/version.py`）、`.devcontainer/devcontainer.json`（pytest 路径 `./myVision/test`）；`docker-compose.yml` 的挂载与容器名保持不变。验证：`grep -rn "frigate" Makefile .devrun .gitignore .devcontainer docker-compose.yml` 只剩保持清单内的字符串。
- [x] 3.3 更新 `.github/workflows/pull_request.yml`（ruff 与 mypy 的路径参数、`python3 -u -m myVision.test`）与 `.github/pull_request_template.md`；`.github/workflows/ci.yml` 的镜像 stage、容器名与运行用户保持不变。验证：`grep -n "frigate" .github/workflows/pull_request.yml .github/pull_request_template.md` 只剩 GitHub URL 等保持项。
- [x] 3.4 镜像与 sidecar 的数据库文件名：`prepare/run` 的两条旧路径迁移同时认得 `myVision.db` 与 `frigate.db`（优先新名字），`fix-ownership` 的注释不再写死 `frigate.db`，`docker/chat-agent/chat_harness/agents.py` 的 `CONFIG_ROOT_MARKERS` 增加 `myVision.db` 并保留 `frigate.db`，`docker/chat-agent/README.md` 同步。验证：`bash -n docker/main/rootfs/etc/s6-overlay/s6-rc.d/prepare/run` 通过；`grep -rn "frigate\.db" docker` 只剩 `CONFIG_ROOT_MARKERS` 里的旧名字与旧路径迁移的回退分支；`docker/chat-agent/tests` 相关用例通过。

## 4. 前端

- [x] 4.1 更新统计键与日志服务名：`web/src/components/Statusbar.tsx` 改为 `myVision.full_system`，`web/src/pages/Logs.tsx` 的默认服务名与请求路径改为 `myVision`，`web/e2e/specs/system-health.spec.ts` 同步。验证：`cd web && npx tsc --noEmit && npm run lint` 通过；`npx playwright test --config e2e/playwright.config.ts e2e/specs/system-health.spec.ts` 通过。
- [x] 4.2 更新前端源码注释里的 `frigate/...` 路径与两处文档链接（`StorageMetrics.tsx`、`LogInfoDialog.tsx` 改为 `myVision/installation#...`）；`/media/frigate` 与 GitHub 链接保持不变。验证：`grep -rn "frigate/" web/src` 只剩保持项，`cd web && npm run lint` 通过。

## 5. 文档

- [x] 5.1 把 `docs/docs/frigate` 改为 `docs/docs/myVision`，同步 `docs/sidebars.ts` 的文档 id、docs 内部的 `](/frigate/` 链接，以及 `docs/docs/configuration/advanced/system.md` 与 `docs/docs/configuration/authentication.md` 里的日志器名示例。验证：`cd docs && npm run build` 通过；`grep -rn "](/frigate/" docs/docs` 无结果。
- [x] 5.2 更新根目录文档（`AGENTS.md`、`CONTRIBUTING.md`、`CLAUDE.md`、`README*.md`）与 `notebooks/README.md`、`skills/*/SKILL.md` 里的包路径与命令。验证：`grep -rn "frigate/\|m frigate" AGENTS.md CONTRIBUTING.md CLAUDE.md README*.md notebooks skills` 只剩保持项。
- [x] 5.3 把文档里的默认数据库文件名改为 `myVision.db`：`docs/docs/configuration/advanced/reference.md`、`docs/docs/configuration/advanced/system.md`、`docs/docs/troubleshooting/common_errors.md`（备份仍为同目录 `backup.db`）、`docs/docs/myVision/updating.md`，并在 `docs/docs/configuration/genai/config.md` 说明 sidecar 同时拒绝 `frigate.db` 与 `myVision.db`。验证：`grep -rn "frigate\.db" docs/docs` 只剩 `genai/config.md` 里说明旧名字仍被拒绝的那一处；`cd docs && npm run build` 通过。

## 6. OpenSpec 文本

- [x] 6.1 更新两个进行中的变更与归档变更里的 `frigate/` 源码路径引用（`/media/frigate` 等保持项不动）。验证：`grep -rn "frigate/" openspec/changes | grep -v "/media/frigate"` 无结果；`openspec validate --all --strict` 通过。

## 7. 集成检查

- [x] 7.1 双向残留审计：清单之外不再有指向包的 `frigate` 引用，清单之内的字符串未被改动（部署路径、MQTT 主题与默认值、JSON-RPC 方法、Home Assistant 服务、MCP 服务器名与工具前缀、文档域名、`FRIGATE_` 变量名、Linux 用户、`share/frigate/runtimes`、s6 服务目录名）。旧数据库文件名 `frigate.db` 只出现在一次性迁移、镜像旧路径迁移的回退分支与 sidecar 的 `CONFIG_ROOT_MARKERS` 里。验证：`grep -rn "frigate" --include='*.py' --include='*.ts' --include='*.tsx' --include='*.yml' --include='*.yaml' --include='*.md' --include='Dockerfile*' .` 的结果逐条都能在保持清单里找到对应项。
- [x] 7.2 后端全量：`python3 -u -m myVision.test`、`ruff format --check myVision migrations docker *.py`、`ruff check myVision migrations docker *.py`、`python3 -u -m mypy --config-file myVision/mypy.ini myVision` 全部通过。
- [x] 7.3 前端与文档全量：`cd web && npx tsc --noEmit && npm run lint && npm run e2e:build && npm run e2e`、`cd docs && npm run build` 通过。
- [x] 7.4 镜像与开发环境冒烟：镜像构建成功且容器内 `python3 -u -m myVision --validate-config` 通过；`.devrun` 启动后主服务正常起来；如需重启，只重启 `frigate-dev`、`frigate-gateway`、`frigate-frontend`。

## Workflow follow-up

- 评审通过后执行 `openspec archive rename-frigate-package-to-myvision`，把增量规格同步到主规格（含 `activity-context-profiles` 的路径引用）。
- 归档后运行 `openspec validate --specs --strict` 确认主规格有效。
- 通知运维把 `logger.logs` 的 `frigate.*` 键改为 `myVision.*`、把 `FRIGATE_ROOT_SERVICES=frigate` 改为 `myVision`，并把日志接口路径改为 `/api/logs/myVision`。
