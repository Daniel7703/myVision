# Design

## Context

动机见 `proposal.md` 的 Why。这里只记录实现边界。

现状约束：

- 人脸参照集存放在 `FACE_DIR`（`/media/frigate/clips/faces`，本环境映射到仓库 `debug/clips/faces`），每人一个子目录，文件名形如 `<name>_<timestamp>.webp` 或 `<name>-<attempt_ts>.webp`。
- 识别尝试样本写入 `FACE_DIR/train/`，文件名带时间戳前缀与结果标签（如 `1795583394.415627-p0aiia-1795583395.378329-unknown-0.webp`），超过 `save_attempts` 时由 `trim_oldest_files` 删除最旧文件。
- 参照集的类均值由 `build_class_mean` 计算，样本数 ≥ 5 时按 `outlier_threshold=0.30` 做向量级离群剔除，至少保留 `min_keep_frac=0.7` 或上限 5 条。
- `config/config.yml` 的全局 `face_recognition` 段目前只写了 `enabled`、`model_size`、`device`，阈值三项走 `FaceRecognitionConfig` 的默认值。
- 相机级 `face_recognition` 只能通过配置文件维护（web 端没有这个开关），本环境已设为 `enabled: true`、`min_area: 5000`。

## Goals / Non-Goals

**Goals:**

- 让参照集与尝试样本目录回到干净状态，且不破坏现有识别结果。
- 把三个决定识别松紧的数值变成配置文件里的显式声明，取值不变。
- 所有操作可回滚，且不需要停机以外的额外工具。

**Non-Goals:**

- 不修改 `myVision/` 下的产品代码，不做数据迁移脚本，不做自动巡检任务。
- 不调整 `recognition_threshold` 的实际取值（实测本人得分 0.94，余量充足）。
- 不改变相机级 `min_area`、`model_size`、`device` 等已生效设置。

## Decisions

### 决策 1：直接操作运行时目录，不引入清理接口

删除 `train/` 内容与那张非本人照片都用文件系统操作完成，不新增 API。

理由：这些文件是纯数据产物，产品代码已有 `trim_oldest_files` 负责按上限裁剪，清理历史残留没有必须走 API 的理由；而且本仓库硬约束是不改产品代码。备选方案是调用 `POST /api/faces/{name}/delete` 删除单张参照图，但该接口的语义是整批删除并做路径清洗，处理单张离群样本时不如直接 `rm` 直观，也无法用来清空 `train/`（`train` 不是合法的人脸名）。

采用 API 删除的做法只在需要保留审计链路时才有价值，本场景无此要求。

### 决策 2：清空而非删除 `train/` 目录

只删目录内文件，保留目录本身。

理由：`FACE_DIR/train` 的存在与否不影响代码（写文件前会 `os.makedirs(folder, exist_ok=True)`），但保留空目录能让后续排查一眼看出「已清理过」，也避免因权限或挂载问题误判为目录缺失。

### 决策 3：参照集清理后不重建向量

删除那张非本人照片后，不触发重新训练或重新注册。

理由：`build_class_mean` 每次识别时按目录内容实时计算类均值，删除文件即刻生效，没有需要预先计算的持久化索引。剩余 7 张本人样本数 ≥ 5，仍会走离群剔除路径，行为一致。

### 决策 4：阈值显式写入全局 `face_recognition` 段，取值保持默认

写入 `recognition_threshold: 0.9`、`unknown_score: 0.8`、`save_attempts: 200`。

理由：三项都是 `FaceRecognitionConfig` 的正式字段，写入后行为完全等价于吃默认值，但可以让人从配置文件直接读出当前判定口径；同时 `config.example.yml` 同步，保证示例配置自解释。备选方案是只写注释说明默认值，但那在配置漂移时无法提供实际约束。

## Risks / Trade-offs

- **[误删有效参照样本]** 删除前先核对文件与其余样本的余弦相似度，只删确认离群的那一张；删除前记录文件名与判定依据。
- **[清空 `train/` 丢失有价值的失败样本]** → 这些样本全部是修复前「参照集被污染」时期的产物，其中没有可用于训练的正确标注；如需回溯，先把整个目录打包到 `/tmp/opencode/` 留档再清空。
- **[显式阈值与默认值未来分叉]** → 产品升级若改变默认值，显式配置不会跟随。缓解：在配置文件注释里标明这三项是「锁定当前口径」，升级时人工复核。
- **[运行中改配置触发重启]** → 阈值支持 `config/face_recognition` 主题热更新，`save_attempts` 与识别阈值都在该主题内；如果不生效再走一次重启。

## Migration Plan

1. 留档：把 `debug/clips/faces/train/` 整体复制到 `/tmp/opencode/face-train-backup/`。
2. 清空 `train/` 内文件，保留目录。
3. 删除「鹏哥」目录中那张非本人照片。执行前先 `ls` 核对文件名是否还存在：该离群样本可能在更早的参照集重建中已被替换掉，此时该步骤为 no-op，不要因为找不到文件就跳过旁边的余弦复核。
4. 编辑 `config/config.yml` 全局 `face_recognition` 段，追加三项阈值；同步 `config/config.example.yml`。
5. 重启后端（`kill` 5001 端口进程，supervisor 约 5 秒拉起），确认启动日志里 `Loaded arcface model on OpenVINO GPU` 出现且无 `Fatal Python error`。
6. 验证：`GET /api/config` 返回三项显式值；`POST /api/faces/recognize` 对本人抓拍返回 `鹏哥` 且 score 与清理前一致；`debug/clips/faces/train/` 为空目录。

回滚：把留档目录复制回 `train/`，还原被删的参照图（留档里同时保留一份），并从配置中移除那三行（或还原文件备份）。
