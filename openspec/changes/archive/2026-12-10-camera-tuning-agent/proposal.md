# Proposal

## Why

聊天智能体目前看不到摄像头配置，也拿不到 fps、丢帧、跳过帧、检测帧率与 review 数量等诊断信息；它唯一能改的是几个实时开关，既不能试参也不能落盘。用户希望智能体能通过调整配置参数把检测与分析效果调到最佳，同时避免不可逆地把摄像头调坏。

## What Changes

- 新增只读工具 `get_camera_config` 与 `get_camera_health`，分别返回白名单内的配置路径与观测窗口内的健康指标。
- 新增试参工具 `apply_camera_trial` 与 `end_camera_trial`：先在内存中应用候选参数并记录基线，模型反复采样健康指标后选择保留或丢弃；试参不写 `config.yml`，run 结束或超时自动回滚。
- 新增 `create_config_patch` 工具，把试参结果整理成待应用的配置补丁产物，包含目标摄像头、变更前后值、理由、观测指标与重启要求。
- 补丁复用产物登记表与右侧面板；管理员在面板中点击应用后，服务端先备份 `config.yml`，再走现有 `apply_config_set` 的校验与原子写入路径。
- 调参范围限定为窄白名单：`motion.threshold`、`motion.contour_area`、`motion.improve_contrast`、`detect.fps`、`detect.width`、`detect.height`、`objects.filters.<label>` 的 `threshold`、`min_area`、`max_area`、`min_score`，以及 `review.alerts.cutoff_time`、`review.detections.cutoff_time`。zones、masks、ffmpeg、record、live、onvif 等结构性分区与凭据永久禁止。
- 修正 `set_camera_state` 的工具枚举与 dispatcher 键不一致问题，并明确不暴露 mask/zone 子命令。
- 新增内置 `camera-tuning` skill，指导模型按「读配置 → 采基线 → 试参 → 采样 → 生成补丁」的顺序工作。

## Capabilities

### New Capabilities

- `chat-camera-tuning`: 配置读取白名单、健康观测、内存试参生命周期、配置补丁产物、补丁应用与备份、重启标注与调参 skill。

### Modified Capabilities

无。

## Impact

- 后端：新增 `myVision/genai/camera_tuning.py`（白名单、上下界、试参登记、补丁构造）、`myVision/api/camera_tuning.py`（补丁应用端点）；修改 `myVision/genai/tool_registry.py`、`myVision/api/chat.py`、`myVision/api/config_write.py`（备份辅助）、`myVision/api/chat.py` 的 `set_camera_state` 枚举。
- 前端：`ChatArtifactPanel` 增加配置补丁预览与「应用补丁」动作，新增 `views/chat` 文案。
- 资源：新增 `skills/camera-tuning/SKILL.md`。
- API：新增补丁应用端点，需要重新生成 `docs/static/frigate-api.yaml` 并通过 `--check`。
- 测试：白名单与上下界、试参回滚、补丁构造与应用备份、端点权限与漂移检测、前端面板应用流程。
