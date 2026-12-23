# Tasks

## 1. 配置模型

- [x] 1.1 在 `myVision/config/camera/` 新增计数线配置模型，包含名称、两个端点、方向名称、标签集合、锚点、迟滞与冷却参数
- [x] 1.2 在 `CameraConfig` 注册 `flow_counting` 段，默认关闭且不改变旧配置加载结果
- [x] 1.3 为端点数量、坐标范围、标签与方向名称补充校验与错误信息
- [x] 1.4 新增配置模型单测，覆盖合法配置、非法端点与坐标越界
- [x] 1.5 运行 `python3 generate_config_translations.py` 生成配置翻译
- [x] 1.6 在配置界面新增 `flow_counting` 分组，支持增删改计数线

## 2. 跨线判定

- [x] 2.1 新增 `myVision/track/flow_counter.py`，实现有符号侧值、锚点取点与方向映射
- [x] 2.2 实现迟滞带与冷却时间，按 `(line, object_id)` 保存判定状态
- [x] 2.3 在目标结束或消失时清理判定状态
- [x] 2.4 在 `myVision/track/object_processing.py` 的逐帧更新路径接入计数器
- [x] 2.5 新增单测，覆盖正向/反向跨越、标签过滤、抖动抑制、冷却与状态清理

## 3. 聚合存储

- [x] 3.1 新增 `FlowCount` 模型与 `(camera, line, direction, label, bucket_start)` 唯一索引
- [x] 3.2 新增摄像头进程到主进程的计数消息通道
- [x] 3.3 新增主进程 `FlowCountWriter`，内存累加并按小时桶批量 upsert
- [x] 3.4 在启动与关闭流程中正确启动和停止写入线程，确保退出前落盘
- [x] 3.5 新增单测，覆盖同小时累加、跨小时分行与重启后继续累加

## 4. 查询 API

- [x] 4.1 新增 `GET /api/flow/lines`，返回有权限摄像头的计数线定义
- [x] 4.2 新增 `GET /api/flow/summary`，支持摄像头、计数线、方向、标签、时间范围与按小时/按天聚合
- [x] 4.3 按请求时区换算小时桶并按天合并，正确处理夏令时切换
- [x] 4.4 复用摄像头权限过滤，确保越权数据不返回
- [x] 4.5 新增 API 单测，覆盖总量、方向拆分、按天聚合、夏令时与权限
- [x] 4.6 运行 `python3 generate_api_auth_spec.py` 更新 OpenAPI 规格

## 5. 实时推送

- [x] 5.1 在 `myVision/comms/ws.py` 出站分类器登记 `flow_counting` 为按摄像头限权主题
- [x] 5.2 每秒节流广播累计增量，载荷包含摄像头、计数线、方向、标签、时间桶与累计值
- [x] 5.3 在 MQTT 启用时发布 `frigate/<camera>/flow/<line>/<direction>` 保留消息
- [x] 5.4 新增测试，覆盖 WS 权限过滤与 MQTT 未启用时不影响计数

## 6. 清理与保留

- [x] 6.1 新增计数数据保留天数配置，默认与录像保留期一致
- [x] 6.2 在 `myVision/events/cleanup.py` 增加过期 `FlowCount` 删除逻辑
- [x] 6.3 新增清理单测，覆盖过期删除与保留期内不删除

## 7. 前端统计界面

- [x] 7.1 新增 `/flow` 路由与导航入口
- [x] 7.2 新增流量统计页面，包含摄像头、计数线、方向与时间范围筛选
- [x] 7.3 使用 `react-apexcharts` 展示时间序列与方向拆分，提供按小时/按天切换
- [x] 7.4 实现空状态与加载、错误状态
- [x] 7.5 新增 `views/flow` 命名空间的中英文文案
- [x] 7.6 运行 `npm run i18n:extract` 并检查 locale 文件同步

## 8. 画面叠加与配置编辑

- [x] 8.1 复用 `PolygonCanvas` 能力新增两点线段编辑模式
- [x] 8.2 在摄像头画面与配置画面叠加计数线与方向标识
- [x] 8.3 新增前端测试或 Playwright 用例覆盖计数线编辑与保存

## 9. 文档

- [x] 9.1 新增计数线配置文档，说明端点、方向、标签、锚点、迟滞与冷却
- [x] 9.2 新增指标口径文档，说明“tracked object 通过次数”的限制与去重边界
- [x] 9.3 在 GenAI 场景文档中补充广场与公路车流场景可搭配计数线使用的说明

## 10. 验证

- [x] 10.1 运行 `python3 -u -m myVision.test` 并确保新增用例通过
- [x] 10.2 运行 `uvx ruff format --check myVision/` 与 `uvx ruff check myVision/`
- [x] 10.3 运行前端 lint、prettier 与构建
- [x] 10.4 用开发环境实际验证：配置计数线、播放测试视频、确认计数与界面曲线一致
