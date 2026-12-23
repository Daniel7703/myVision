# Proposal

## Why

`/vod/*` 是 Frigate 回放、事件回放、导出预览的统一入口，生产环境由 nginx 的 vod 模块把 `myVision/api/media.py` 输出的 mapping JSON 切成 HLS 分片。本地没有 nginx-vod，网关对 `/vod/*` 直接返回 501，导致所有播放器黑屏，回放与导出链路无法体验。

好消息是缺的只有最后一步：后端已经实现了完整的 nginx-vod mapped 协议（`_vod_response()`），实测用 mapping JSON 驱动一次 `ffmpeg -c copy -f hls` 生成 90 秒范围只需 0.073 秒、1 小时范围 0.397 秒。

## What Changes

- 网关新增 `/vod/*` 处理器：从后端取 mapping JSON，用 concat demuxer + `ffmpeg -c copy` 按需生成 fMP4 HLS，写入本地缓存目录后返回 `master.m3u8` / `index.m3u8`
- 对 mapping 中的每个 `path` 做存在性检查，缺失片段跳过而不是整段失败
- 生成结果带 TTL 与容量上限的缓存，避免播放器 seek 反复重算，也避免磁盘无限增长
- `/api/vod/*` 直连后端且不缓存，语义与 nginx 的 `proxy_cache off` 一致
- 保证 `.m3u8` / `.m4s` 的 URI 携带原始 query，并同时支持 `master.m3u8` 与 `index.m3u8` 两种入口
- 顺带修复：`myVision/record/export.py` 的 `_vod_url()` 走 `127.0.0.1:5000` 内部端口拉流，因此导出链路随本 change 一并可用
- 清理 demo 库中指向已删除文件的陈旧 recording 行，作为验证前置条件

## Capabilities

### New Capabilities

- `dev-harness/vod-playback`: 本地体验环境对 `/vod/*` 的 HLS 点播服务，包括 mapping JSON 消费、按需切片、缓存与缺失片段容错

### Modified Capabilities

（无。）

## Impact

- `.devrun/gateway.mjs`：`/vod/*` 与 `/api/vod/*` 路由实现，从 501 占位改为实际处理器
- 缓存目录（建议 `/tmp/frigate-vod` 或项目内 `.devrun/cache/vod`），需要清理策略
- 依赖宿主 `ffmpeg`（已确认存在，8.0.1）
- 鉴权：`/vod/*` 需按已登录角色做摄像头级校验，与 `dev-harness/authentication` 的 `remote-role` 语义对齐
- 不修改 `myVision/` 与 `web/src/`；验证覆盖事件回放、录像回放、导出预览三处播放器
