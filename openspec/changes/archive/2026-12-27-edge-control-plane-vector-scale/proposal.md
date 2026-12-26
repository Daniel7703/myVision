# Proposal

## Why

当前项目主要面向单机、数十路摄像头场景：每路摄像头启动独立的追踪与采集 Python 进程并叠加 ffmpeg 子进程，共享内存按摄像头线性增长，对象处理、录像维护、统计和消息分发依赖全局单线程协调器，SQLite 单库承受多进程并发写入，配置、统计和 WebSocket 状态默认全量广播。语义搜索向量也集中在单个 SQLite 数据库和单个嵌入维护线程中，使用固定 768 维表结构，模型切换和重建会破坏性清空现有索引。

目标是在保留现有单机部署体验和兼容能力的基础上，支持 1000 路以上摄像头、带有 GPU/NPU 的边缘节点、动态伸缩与中心统一管理，并把语义搜索设计为覆盖事件保留期内全量可向量化事件、可通过开关控制的派生索引能力。

## What Changes

- 确立统一架构、两种部署形态：单机模式将控制面与本地边缘运行时合并部署，集群模式由多副本控制面和多个边缘节点组成；两者共享领域模型、接口、本地 reconciler、事件模型和 API 契约，通过数据库、消息总线、媒体存储等适配器切换部署形态。
- 引入一级站点模型：`site` 是可包含多路摄像头和多个边缘节点的逻辑分组，摄像头归属一个 site，现有 `camera_groups` 继续只承担前端分组展示，不承担调度、权限和搜索范围职责。
- 重构边缘运行时：将每路摄像头双 Python 进程改为节点级固定 worker pool、共享帧池和多路流监督器，拆采集、分析、检测、录像、事件上报和本地媒体服务，支持边缘在中心失联时继续本地采集、检测、录像并持久化缓存。
- 引入中心控制面的动态伸缩机制：节点注册与能力广告、版本化期望状态下发、边缘本地增量 reconciler、容量感知的摄像头调度、摄像头归属租约与 fencing、节点 cordon/drain 和摄像机平滑迁移。
- 重构事件和媒体数据路径：边缘产生事件、录像索引、快照和统计后通过本地持久化 outbox 幂等批量上报；媒体默认停留在边缘或对象存储，中心只保存索引和播放授权；控制面默认不承载原始视频数据面。
- 重构语义搜索与向量数据设计：向量定位为可重建的派生索引，功能开启时覆盖事件保留期内全部可向量化事件；支持全局、站点、摄像头三级开关与继承覆盖；支持索引状态上报、增量回填、模型版本化、影子索引和原子切换；查询时将摄像头、时间、标签和权限等过滤条件下推到 ANN 查询，并支持分页和多模态分数融合。
- 建立可扩展的数据与 API 基础：元数据存储通过 repository 抽象支持单机 SQLite 与集群 PostgreSQL，向量存储通过 `VectorStore` 抽象支持 SQLite-vec 与 PostgreSQL + pgvector，事件总线支持进程内与集群消息系统适配；控制面 API、WebSocket 网关和后台任务支持多副本运行，WebSocket 改为按摄像头和主题订阅的 snapshot + delta 模式，配置、统计和列表接口支持版本化、分页和字段裁剪。
- 建立容量和保留策略基线：提供 30 天、90 天、180 天保留模板，政企场景默认建议 90 天；基于 1000 路场景的规划事件量、边节点数量、GPU/NPU 算力、边缘热缓存、中央录像存储和向量索引存储建立可配置的容量预算与准入控制。
- 兼容现有单机行为和配置：新配置字段保持可选并带兼容默认值，现有 `semantic_search.enabled` 继续作为全局总开关；单机升级集群时提供元数据和配置迁移路径，不要求一次切换完成。

## Capabilities

### New Capabilities

- `deployment-topology`: 定义单机和集群两种部署形态、site/edge node/camera 的关系、服务边界和媒体数据面位置。
- `edge-desired-state`: 定义节点注册与能力广告、版本化期望状态、边缘本地 reconciler、增量生效和离线最近有效配置。
- `camera-placement-ownership`: 定义容量感知的摄像头调度、归属租约与 fencing、节点 cordon/drain、平滑迁移和失联处理。
- `edge-event-delivery`: 定义边缘自治、持久化 outbox、幂等批量上报、媒体定位与播放授权，以及边缘主动连接中心的数据通道假设。
- `semantic-search-index`: 定义全保留期事件向量索引的范围、三级开关与继承、索引状态、关闭与重建语义、模型版本化影子索引及保留期清理。
- `semantic-search-query`: 定义过滤与 ACL 下推、分页检索、多模态融合与分数版本化、索引进度返回和向量存储适配器行为。
- `capacity-retention-policy`: 定义保留周期模板、站点与摄像头覆盖、节点容量预算、准入控制和过载可见性。
- `scalable-control-api`: 定义控制面 API、WebSocket 和后台任务的无状态横向扩展、订阅式增量推送、分页查询和配置版本化。

### Modified Capabilities

无。

## Impact

- 后端：`myVision/app.py` 拆分部署入口与组合根；`myVision/camera/`、`myVision/video/`、`myVision/track/`、`myVision/object_detection/`、`myVision/record/`、`myVision/storage.py` 重构为边缘运行时和固定 worker pool；`myVision/models.py` 与数据库访问层引入 repository 抽象；`myVision/embeddings/`、`myVision/db/sqlitevecq.py`、`myVision/api/event.py`、`myVision/api/chat*.py`、`myVision/data_processing/post/semantic_trigger.py` 改造为可版本化、可回填、可过滤的向量索引与检索链路；`myVision/comms/` 与 `myVision/stats/` 改为消息总线和订阅式分发。
- 配置与数据模型：新增 site、节点、摄像头归属、容量预算、保留策略模板和三级语义搜索开关字段；现有 `SemanticSearchConfig` 与 `CameraSemanticSearchConfig` 扩展；旧配置默认值保持单机行为。新增元数据/向量 schema 迁移和单机到集群的迁移工具。
- API 与前端：新增节点、站点、调度、容量、索引状态和迁移管理接口；事件搜索、配置、统计和 WebSocket 使用分页、版本化、按需订阅；前端列表改为虚拟化、懒加载和按摄像头订阅，并增加节点与容量管理视图。
- 部署与运维：新增单机 all-in-one、控制面、边缘节点三种运行形态，引入可选的 PostgreSQL、消息总线、对象存储和集中录像存储依赖；现有单机镜像和配置升级路径保持可用。
- 容量与基准：补充 1000 路场景的事件量、向量存储、录像存储、边缘节点数量和 GPU/NPU 嵌入吞吐模型，并新增对应压测与容量验证任务。
