# Design

## Context

当前已有 `myVision/test`、`myVision/test/http_api`、`docker/chat-agent/tests`、`web/e2e/specs` 和前端 lint/tsc 流程，但近期修复的验证多为针对性手工命令或局部补测。部分测试依赖宿主机 `/labelmap.txt` 等环境，导致全量组失败；某些修复只由临时 Playwright 脚本验证，没有进入仓库回归。

## Goals / Non-Goals

**Goals:**

- 为近期关键修复建立稳定的仓库内回归测试。
- 提供可重复、分层的验证命令和确定性 fixture。
- 降低测试对本地开发环境与网络的依赖。

**Non-Goals:**

- 不追求一次性覆盖整个项目所有历史代码。
- 不为所有外部服务建立真实集成测试。
- 不承诺测试运行时间无限降低，但需保持可分批执行。

## Decisions

1. 按风险分层：纯逻辑后端单测、HTTP 路由测试、sidecar 契约测试、前端组件测试、关键路径 Playwright E2E。
2. 统一测试 fixture：媒体样本、网络 route mock、配置 schema 与时间戳固定；E2E describe 标题遵循项目 `@mobile`/`@medium` 标签规范。
3. 将验证命令分组成快速检查与完整回归，CI 中至少运行受变更影响的分组和核心基线。
4. 对依赖外部模型的测试使用 mock 或可选标记，默认测试不得访问真实 API 或用户配置。

## Risks / Trade-offs

- 增加测试数量会延长本地/CI 时间，需要合理分组与并行。
- 浏览器 E2E 容易受时序影响，需要等待状态断言而非固定 sleep。
- 测试 fixture 维护成本上升，需要共享 helper 避免重复。

## Migration Plan

1. 盘点近期修复并建立覆盖清单。
2. 逐个补充确定性回归测试并接入分组命令。
3. 更新测试文档与 CI 检查，定期清理不稳定测试。
