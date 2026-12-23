# Proposal

## Why

人脸识别链路修复后，训练数据仍然带着修复前留下的污染：`train/` 目录里堆积了 107 张早期误识别产生的 `unknown-*` 尝试图，已注册的「鹏哥」参照集里混着 1 张并非本人的照片（与本人抓拍的余弦相似度只有 0.115 和 0.136，目前仅靠离群剔除才没有生效）。这些数据不会自动消失，前者会持续占用 `save_attempts` 的留存配额，把真正有用的新尝试挤掉；后者则是一颗随时可能在参照集变化后复发的雷。同时，决定识别松紧的三个阈值（`recognition_threshold`、`unknown_score`、`save_attempts`）全部依赖默认值，配置里看不到，无法审计也无法回滚。

## What Changes

- 清空 `debug/clips/faces/train/` 下的全部历史识别尝试图，保留目录本身，让留存配额从零开始计算。
- 从「鹏哥」参照集中删除那张非本人照片，使参照集只包含同一人的有效样本。
- 在 `config/config.yml` 的全局 `face_recognition` 段显式写入 `recognition_threshold`、`unknown_score`、`save_attempts` 三个值，取值保持与当前默认一致（0.9 / 0.8 / 200），仅把隐式默认改为显式声明，不改变识别行为。
- 不新增、不修改任何产品代码（`myVision/`、`web/src/` 保持原样）。

## Capabilities

### New Capabilities

- `face-recognition-training`: 已注册人脸的参照集质量约束、识别尝试样本的留存与清理规则，以及识别阈值的显式配置要求。

### Modified Capabilities

（无）

## Impact

- 运行时数据：`debug/clips/faces/train/`（清空 107 个文件）、`debug/clips/faces/鹏哥/`（删除 1 个文件）。两者都在 `.gitignore` 覆盖范围内，不入库。
- 配置：`config/config.yml` 的全局 `face_recognition` 段新增三个显式阈值字段；`config/config.example.yml` 同步。
- 代码与 API：无变更。阈值字段在 `FaceRecognitionConfig` 中本就存在，且支持通过 `config/face_recognition` 主题热更新。
- 行为影响：阈值取值不变，识别判定结果与清理前一致；唯一的可观察变化是 `train/` 从空目录重新开始累积。
