# Design

## Context

参见 proposal.md 的 Why。当前工作区中，手机摄像头配置和配对 URL 解析相关源码已经接入运行时导入链，但对应源文件与测试仍未跟踪；两个已归档 OpenSpec change 以及 `chat-event-video` 主 spec 也未入库。同时 `.gitignore` 未覆盖根目录 `logs/`、宿主机侧 `docker/chat-agent/logs/` 和 `.playwright-mcp/`，这些运行产物都出现在未跟踪列表中。

`.devrun/` 已有部分文件被 Git 跟踪，目录内 `.gitignore` 负责忽略 `logs/`、`bin/`、`models/`、`webcam-args` 和 `go2rtc.local.yaml`。`run-chat-agent.sh` 是本地启动脚本，内含硬编码的解释器路径 `/home/peng/ojw/bin/python`，目前未被忽略。

## Goals / Non-Goals

**Goals:**

- 确保所有被代码导入、测试引用或文档引用的源码、测试和规格文件进入 Git 跟踪范围。
- 将日志、Playwright 快照和遗留空文件从工作区可见的未跟踪列表中移除。
- 通过忽略规则防止同类本地运行产物再次污染工作区。

**Non-Goals:**

- 不修改任何运行时逻辑、API、配置模型或前端行为。
- 不改写历史提交，也不清理已有提交历史中的文件。
- 不引入新的开发脚本或统一 `.devrun/` 目录结构。

## Decisions

### 显式添加交付文件，而不是直接 `git add -A`

在添加忽略规则并清理运行产物后，再显式 `git add` 关键源文件、测试和归档目录，并逐个确认剩余改动属于本次已有功能。原因是工作区同时包含大量已修改文件和本地产物，先清理再显式暂存可以避免把敏感日志扫进提交。

### 在根 `.gitignore` 忽略日志和 Playwright 快照

新增 `/logs/`、`/docker/chat-agent/logs/` 和 `.playwright-mcp/` 规则。使用前导 `/` 限定根目录日志，避免误伤代码中可能存在的同名测试数据目录。Playwright MCP 快照属于本地调试产物，可直接忽略；工作区现有文件在实施时清理。

### 将本地启动脚本限制在 `.devrun/.gitignore`

不跟踪 `.devrun/run-chat-agent.sh`，而是在 `.devrun/.gitignore` 增加同名规则。原因是脚本硬编码了开发机专用 Python 路径，直接入库会让其他环境无法使用。替代方案是把路径改为环境变量并入库，但这超出本次卫生整理范围。

### 空文件 `300000` 直接删除

该文件不是源码、配置或测试，属于误产生的空文件；删除即可，不需要加入忽略规则。

### 已归档 change 一并入库

两个归档 change 目录属于 OpenSpec 历史记录，和主 spec 一起入库，保证规格与归档审计链完整。

## Risks / Trade-offs

[日志中仍有排查所需信息] → 清理前可由开发者按需保留到 `/tmp`，Git 不跟踪即可；删除后应用运行时会重新生成。

[`.playwright-mcp/` 旧快照被删除] → 快照是临时调试数据，可重新运行 Playwright 生成。

[仍有未跟踪文件被遗漏] → 提交前使用 `git status --short` 与 `git ls-files` 核对 proposal 中列出的关键路径全部被跟踪。

## Migration Plan

无需运行时迁移。实施阶段先更新忽略规则并清理运行产物，再暂存并提交全部功能改动；如需回滚，仅需恢复 `.gitignore` 和 `.devrun/.gitignore` 的对应行。
