# Design

## Context

现有本地视频摄像头只支持媒体根目录第一层的单个文件。`myVision/api/local_video.py` 负责路径校验、ffprobe 探测、5 秒间隙生成和配置写入；`myVision/util/local_video_loop.py` 负责 concat 播放列表和重复次数计算。单文件摄像头把 `loop.ffconcat` 作为 ffmpeg 输入，播放列表由“源文件 + 间隙媒体”交替组成。

目录来源需要在同一套管理目录、清理逻辑和 Live 预览路径上扩展，同时保留单文件行为。目录内视频参数可能不一致，因此不能直接把源文件放进同一个 concat 播放列表，必须先统一参数。目录内容还会变化，需要在每次 Frigate 启动时重建播放列表。

约束：

- 来源只能是媒体根目录 `/media/frigate` 的第一层子目录，不能递归，不能是任意容器路径。
- 源文件和来源目录永远不被修改、移动或删除。
- 目录来源不写 go2rtc 流，沿用内置 jsmpeg Live 预览。
- 单文件来源的现有行为、API 响应字段和配置格式保持兼容。

## Goals / Non-Goals

**Goals:**

- 管理员可以在添加摄像头时选择第一层子目录，按文件名自然顺序循环播放目录内的视频。
- 每个视频之间和每轮循环之间都有 5 秒黑色静音间隔。
- 不同编码、分辨率、帧率或音频参数通过统一转码兼容，源文件保持不变。
- 每次 Frigate 启动时按目录当前内容重建播放列表，未变化的文件复用已有中间文件。
- 列表、探测、创建、向导、文档和测试完整覆盖目录来源。

**Non-Goals:**

- 不递归扫描子目录，不允许媒体根目录之外的路径。
- 不在运行中监听目录变化；新增或删除文件需要重启 Frigate 才能生效。
- 不提供播放顺序编辑、单文件排除或按修改时间排序。
- 不为单文件来源增加转码。
- 不引入后台任务、进度轮询或断点续传；创建和启动重建都是同步完成。
- 不管理、修改或删除用户的 go2rtc 流。

## Decisions

### 1. 来源校验与目录扫描

新增 `validate_local_video_source(raw_path)`，返回 `(Path, "file" | "directory")`。校验规则沿用现有单文件校验，并扩展目录分支：

- 路径必须是绝对路径，不能包含 `..`。
- 使用 `resolve(strict=True)` 规范化，并用 `lstat` 拒绝符号链接。
- 文件来源：父目录必须等于媒体根目录，必须是普通文件、受支持扩展名、非空且可读。
- 目录来源：父目录必须等于媒体根目录，必须是普通目录、非隐藏且可读，并且至少包含一个可播放视频。
- 目录内容只读取第一层，使用 `os.scandir()`；跳过隐藏项、符号链接、非普通文件和不受支持扩展名。空文件或不可读的受支持视频会使目录来源被拒绝，并指出具体文件，避免静默遗漏。

新增共享工具模块 `myVision/util/local_video_directory.py`，集中存放目录扫描、自然排序、探测聚合、转码、清单和重建逻辑。API 模块负责 HTTP 校验和响应，`myVision/app.py` 在启动时调用重建函数。这样避免启动代码依赖 API 模块，也避免循环导入。

自然排序键把文件名拆成数字段和非数字段：

- 非数字段使用 `casefold()` 比较。
- 数字段转为整数比较，例如 `clip2.mp4` 排在 `clip10.mp4` 前。
- 自然键相同时使用原始文件名作为稳定排序依据。

替代方案：严格字典序实现简单，但 `clip10` 会排在 `clip2` 前，不符合用户预期。按修改时间排序不能保证可重复，因此不采用。

### 2. API 设计

保持现有端点和权限不变，只做增量扩展：

- `GET /api/local_videos`
  - 保留 `videos`、`media_root`、`supported_extensions`。
  - 新增 `directories`，每项为 `{name, path, video_count}`，只包含第一层、非隐藏、非符号链接且至少有 1 个可播放视频的目录。
- `POST /api/local_videos/probe`
  - 请求体仍为 `{path}`，路径可以是文件或目录。
  - 文件响应保持现有字段，新增 `source_type: "file"`。
  - 目录响应新增 `source_type: "directory"`、`directory`、`files` 和汇总字段：
    - `files`：按播放顺序排列，每项包含 `name`、`path`、`size`、`modified_at` 以及现有视频和音频探测字段。
    - `video`：参考分辨率和帧率，用于预填检测参数。
    - `total_duration`：所有文件时长之和，不含间隔。
  - 任何文件不可读、探测失败或不含视频流时返回 400，消息中包含失败文件名。
- `POST /api/local_videos/cameras`
  - 请求体保持 `{name, path, friendly_name}`，由服务端根据路径推断来源类型。
  - 目录响应新增 `source_type` 和 `file_count`；`path` 返回来源目录，`playlist` 返回生成的播放列表。
- 错误码新增 `not_a_directory`、`empty_directory`、`unreadable_directory`、`transcode_failed`、`source_changed`，沿用现有的 `invalid_path`、`not_found`、`unsupported_format` 等错误。

创建接口仍在同步处理函数中完成探测、转码、播放列表生成和配置写入。理由是现有接口就是同步的，向导也需要在保存时得到确定结果。大目录的首次创建可能耗时较长，这作为已知限制记录。

### 3. 管理目录与重建清单

目录来源继续使用 `/config/.local_video_loop/<camera>/`，新增以下布局：

```text
/config/.local_video_loop/<camera>/
  manifest.json
  gap.mkv
  media/
    <fingerprint>-<slug>.mkv
  loop.ffconcat
```

`manifest.json` 记录重建所需的最小信息：

```json
{
  "version": 1,
  "source_type": "directory",
  "source_path": "/media/frigate/clips",
  "gap_seconds": 5,
  "target": {
    "width": 1920,
    "height": 1080,
    "fps": 30,
    "video_codec": "h264",
    "pixel_format": "yuv420p",
    "audio_codec": "aac",
    "sample_rate": 48000,
    "channels": 2
  },
  "files": [
    {
      "name": "clip1.mp4",
      "size": 1234567,
      "mtime_ns": 1700000000000000000,
      "duration": 12.5,
      "intermediate": "media/<fingerprint>-<slug>.mkv"
    }
  ],
  "updated_at": "2026-12-08T00:00:00+00:00"
}
```

中间文件名使用源文件名、大小、`mtime_ns`、目标参数和转码版本计算的短哈希，再加上去掉扩展名后的安全文件名片段。指纹已经包含源文件名，因此插入一个更早的文件不会改变其他文件的中间文件名，便于复用和清理。文件顺序不依赖中间文件名，仍由源文件名自然排序决定。

清单写入使用临时文件加 `os.replace`。重建时先在同一个管理根目录下创建临时目录，复用旧中间文件时优先创建硬链接，失败则复制；新文件在临时目录内转码。播放列表写入最终路径，最后替换正式目录。任何失败都删除临时目录，保留旧播放列表。

单文件来源不写清单，保持现有目录布局和生成逻辑不变。启动时只有存在 `manifest.json` 且 `source_type` 为 `directory` 的管理目录才参与重建。

### 4. 统一转码参数

参考参数取播放顺序中的第一个视频：

- 分辨率：取参考视频分辨率，保持宽高比缩小到不超过 1920x1080，不放大，宽高取偶数。
- 帧率：取参考视频帧率，限制在 1 到 30 之间，保留最多 3 位小数。
- 其他视频按比例缩放后补黑边到目标分辨率，并统一 `setsar=1`。
- 视频编码统一为 H.264，`yuv420p`，`libx264`，`-preset veryfast`，`-crf 20`，恒定帧率。
- 音频统一为 AAC，48 kHz，双声道；没有音频的视频使用 `anullsrc` 生成静音音轨，并用 `-shortest` 对齐视频时长。
- 中间容器使用 Matroska (`.mkv`)。相同编码参数下，MKV 比 MP4 更适合 concat，减少时间基和 extradata 差异。

转码命令的核心参数：

```text
ffmpeg -i <source> \
  -vf "scale=w:h:force_original_aspect_ratio=decrease,pad=w:h:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=<fps>" \
  -c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p -fps_mode cfr \
  -c:a aac -ar 48000 -ac 2 [-shortest] \
  media/<fingerprint>-<slug>.mkv
```

没有音频时额外加入 `-f lavfi -i anullsrc=channel_layout=stereo:sample_rate=48000` 并映射为唯一音轨。

所有中间文件生成后用 ffprobe 校验编码、分辨率、帧率、像素格式、音频编码、采样率和声道数。任何一项不一致或转码失败都终止创建并清理临时目录，不写配置。

替代方案：只转码参数不一致的文件。这样能减少部分转码工作，但需要复杂的兼容性判断，且间隙媒体必须兼容多种参数，容易出现 concat 播放异常。统一转码更可预测。

替代方案：固定输出 1280x720。实现更简单，但会无谓降低高分辨率素材的画质。采用参考视频参数并限制上限更合理。

### 5. 间隙媒体与播放列表

目录来源的 `gap.mkv` 使用与中间文件相同的目标参数：5 秒黑色画面、静音 AAC 音频、相同的 H.264 编码和分辨率帧率。只生成一次，所有文件共享。

播放列表条目顺序为：

```text
clip1 中间文件
gap
clip2 中间文件
gap
...
clipN 中间文件
gap
```

每个文件后都插入间隙，最后一个文件后也有间隙，因此循环回到第一个文件前同样停顿 5 秒。

在 `myVision/util/local_video_loop.py` 中新增多条目播放列表写入函数和通用重复次数计算：

- 周期时长 = 所有中间文件时长之和 + 文件数量 × 5 秒。
- 重复次数 = `ceil(7 天 / 周期时长)`，限制在 1 到 100000 之间。
- 任一文件时长未知时使用现有的安全回退次数。

单文件播放列表继续使用现有的两条目写入函数。

### 6. 启动时重建

在 `FrigateApp.start()` 中、`start_camera_processor()` 之前调用 `rebuild_directory_loops(self.config.ffmpeg, self.config.cameras)`。调用位置放在 profile 恢复之后，确保使用当前生效的摄像头配置。

重建流程：

1. 遍历配置中的摄像头，识别 `ffmpeg.inputs` 中 path 指向 `/config/.local_video_loop/<camera>/loop.ffconcat` 且管理目录存在 `manifest.json` 的条目。
2. 重新校验清单中的 `source_path` 必须是媒体根目录第一层的普通目录，拒绝被篡改或越界的路径。
3. 扫描目录当前内容并按自然顺序排列。
4. 对每个文件计算指纹，复用已存在且指纹匹配的中间文件，转码新增或变化的文件。
5. 重建 `gap.mkv`（参数变化或缺失时）和 `loop.ffconcat`。
6. 删除不再被清单引用的旧中间文件。
7. 单个摄像头失败时记录错误并保留旧播放列表，继续处理其他摄像头。

目录缺失、为空或没有可播放文件时记录警告并保留旧播放列表，不删除管理目录。这样媒体挂载暂时不可用时，摄像头仍能使用上一次的播放列表。

替代方案：每次启动全部重新转码。实现简单，但启动时间和磁盘写入不可接受。指纹复用把工作限制在新增和变化的文件上。

替代方案：运行中监听目录变化。用户体验更好，但需要文件监听、并发重建和播放列表热替换，复杂度和风险明显更高。当前需求只要求重启后生效。

### 7. 前端向导

`Step1NameCamera.tsx` 在本地视频来源下增加“单个文件 / 目录”切换，默认仍为单个文件：

- 文件模式保持现有列表、探测和预览行为。
- 目录模式显示 `directories` 列表，包含目录名、可播放文件数量和容器内路径。
- 选择目录后调用现有 `probeLocalVideo(path)`，展示按播放顺序排列的文件名、数量、参考分辨率和帧率。
- 说明目录视频会统一转码，每个文件之间停顿 5 秒，保存后需要重启。
- 目录探测失败时显示失败文件和原因，并禁止继续。

`Step4Validation.tsx` 复用 `localVideoMetadata.video` 计算检测分辨率，目录来源显示目录名和文件数量。`CameraWizardDialog.tsx` 提交时仍调用 `POST /local_videos/cameras`，请求体不变，不额外调用配置或 go2rtc 接口。

类型定义在 `web/src/types/cameraWizard.ts` 增加 `LocalVideoDirectory`、扩展现有列表和探测响应；`web/src/api/localVideos.ts` 的签名不变。

### 8. 清理与生命周期

现有 `cleanup_local_video_loop_path()` 会删除整个 `/config/.local_video_loop/<camera>/` 管理目录，目录来源的 `manifest.json`、`media/`、`gap.mkv` 和播放列表都会被清理，源目录不受影响。创建失败时同样删除临时目录和已生成的正式目录。

删除摄像头只在路径确实位于管理根目录下时触发清理，继续保持现有的路径约束，防止误删用户文件。

### 9. 测试与文档

- 后端单元测试：目录路径校验、自然排序、目录列表、探测聚合、转码参数、播放列表顺序、启动重建、指纹复用、目录不可用时保留旧列表、清理范围。
- HTTP API 测试：目录列表、目录探测、目录创建、权限、错误码和单文件兼容。
- 前端端到端测试：目录列表展示、顺序展示、创建请求路径、无配置和 go2rtc 写入。
- 文档：更新 `docs/docs/configuration/local_video.md`，说明目录来源的限制、排序规则、转码、5 秒间隔、启动重建和磁盘占用。
- 接口变更后运行 `python3 generate_api_auth_spec.py` 更新 OpenAPI 文档。
- 前端新增文案后运行 `npm run i18n:extract`，并补齐英文和中文翻译。

## Risks / Trade-offs

- [首次创建或启动重建需要同步转码，可能耗时较长] → 复用未变化文件的中间文件；限制输出为 1080p/30fps；使用 `veryfast` 预设；在文档中说明大目录会增加创建和启动时间。
- [中间文件占用额外磁盘空间] → 只保留当前目录文件的一份中间副本，不复制 7 天播放列表；重建时删除不再引用的旧文件；文档说明磁盘占用与源视频总时长相关。
- [转码造成画质损失] → 使用 CRF 20、不放大、保持宽高比；单文件来源不转码。
- [启动时目录不可用可能导致摄像头不可播放] → 保留上一次成功生成的播放列表并记录警告，不删除管理目录。
- [创建请求可能超过反向代理超时] → 当前选择同步创建以保证结果确定；后续可以引入后台任务和进度接口，本次不实现。
- [目录内容在创建过程中变化] → 转码前重新校验文件和指纹；文件消失或变化时返回 `source_changed` 并清理生成物；启动重建会修复后续变化。
- [清单被篡改指向媒体根目录之外] → 启动重建时重新校验 `source_path`，只接受媒体根目录第一层普通目录。
- [不同文件的 concat 仍可能失败] → 统一使用相同编码参数并在写入播放列表前用 ffprobe 校验；失败时阻止创建并给出文件名。

## Migration Plan

1. 部署后，现有单文件摄像头无需迁移，继续使用原有播放列表；旧 `-stream_loop -1` 配置仍由现有迁移逻辑处理。
2. 新建目录来源摄像头时生成清单、中间文件和播放列表；保存配置后提示重启。
3. 每次启动按清单重建目录来源播放列表，单文件摄像头不受影响。
4. 回滚时恢复旧代码即可；目录来源生成的 `manifest.json` 和 `media/` 不再被读取，单文件摄像头仍正常工作。需要时手动删除 `/config/.local_video_loop/<camera>/` 下的目录来源生成物。
