# Design

## Context

`myVision/chat_attachments/lifecycle.py` 提供 `purge_expired_pending` 与 `purge_orphan_files`，但前者仅在上传/绑定请求与启动时调用，后者仅在 `cleanup_on_startup()` 调用。长期运行的上传空闲磁盘可能积累孤儿目录；同时 `ChatAttachment` 未加入 `FrigateApp.bind_database()` 曾造成运行时上传失败。

## Goals / Non-Goals

**Goals:**

- 周期性清理过期暂存附件与孤儿目录。
- 保证清理失败不影响主服务，且日志可观测。
- 用测试固定数据库绑定与生命周期行为。

**Non-Goals:**

- 不改变附件上传/内容接口协议。
- 不引入外部对象存储或跨进程分布式清理。
- 不删除已绑定会话的历史附件。

## Decisions

1. 在应用启动流程注册附件维护线程或定时任务，按配置周期执行 `purge_expired_pending` 与 `purge_orphan_files`，启动时仍立即执行一次。
2. 维护任务使用独立存储会话，单条异常捕获记录，批量统计已清理数量；应用停止事件用于优雅退出。
3. 保留请求路径的轻量过期清理用于即时回收，但周期性任务是主要保障。
4. 新增应用启动数据库绑定回归测试，验证 `ChatAttachment` 与现有聊天模型一起被绑定。

## Risks / Trade-offs

- 后台任务与上传并发时需要避免删除正在写入的临时目录，使用目录年龄阈值与创建时注册顺序保护。
- 周期过短会增加 IO，周期过长会延迟回收；选择保守周期并提供配置覆盖。
- 启动测试需要避免依赖外部真实数据库，使用临时 SQLite 与测试客户端。

## Migration Plan

1. 抽取清理执行器并接入应用生命周期。
2. 添加配置项、日志和关闭逻辑。
3. 补充测试并验证已有上传/绑定/删除流程不回归。
