// /vod 兼容层：用后端的 nginx-vod mapped JSON 现场生成 fMP4 HLS 分片
//
// 生产镜像里由 nginx 的 vod 模块读取 /api/vod/* 返回的 mapping，然后按需切片。
// 本地没有该模块，这里用 ffmpeg 做等价的事：
//   1. 带身份头向内部 API 取 mapping（顺带复用后端的 require_camera_access）
//   2. 逐片段 stat，跳过已被删除的录像文件
//   3. concat demuxer + -c copy 生成单一播放列表与 fMP4 分片
//   4. 结果写入 /tmp/myVision-vod/<hash>，按 TTL 与容量淘汰
import fs from "node:fs";
import fsp from "node:fs/promises";
import path from "node:path";
import http from "node:http";
import crypto from "node:crypto";
import { spawn } from "node:child_process";

const API = { host: "127.0.0.1", port: 5001 };
const MEDIA_ROOT =
  process.env.GATEWAY_MEDIA_ROOT ||
  path.join(path.dirname(new URL(import.meta.url).pathname), "..", "debug");
const CACHE_ROOT = process.env.GATEWAY_VOD_CACHE || "/tmp/myVision-vod";
const TTL_MS = Number(process.env.GATEWAY_VOD_TTL_MS || 30 * 60 * 1000);
const MAX_BYTES = Number(process.env.GATEWAY_VOD_MAX_BYTES || 2 * 1024 ** 3);
const MAX_WINDOW_S = Number(process.env.GATEWAY_VOD_MAX_WINDOW || 6 * 3600);
const MAX_GENERATIONS = Number(process.env.GATEWAY_VOD_CONCURRENCY || 2);
const HLS_TIME = 10;

const GENERATED_FILE = /^(master\.m3u8|index\.m3u8|init\.mp4|seg\d+\.m4s)$/;
const inFlight = new Map();
let running = 0;
const queue = [];

function withSlot(fn) {
  return new Promise((resolve, reject) => {
    const run = async () => {
      running += 1;
      try {
        resolve(await fn());
      } catch (err) {
        reject(err);
      } finally {
        running -= 1;
        const next = queue.shift();
        if (next) next();
      }
    };
    if (running < MAX_GENERATIONS) run();
    else queue.push(run);
  });
}

function sendJson(res, status, body) {
  const text = JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json",
    "cache-control": "no-store",
    "content-length": Buffer.byteLength(text),
  });
  res.end(text);
}

// 拆出"窗口基址"：生成的文件名不算键的一部分，便于分片请求命中同一目录
function splitVodPath(url) {
  const u = new URL(url, "http://localhost");
  const p = u.pathname;
  const base = p.slice(0, p.lastIndexOf("/"));
  const file = p.slice(p.lastIndexOf("/") + 1);
  if (GENERATED_FILE.test(file)) {
    return { base, file, query: u.search };
  }
  return { base: p, file: "master.m3u8", query: u.search };
}

function cacheDir(base, query) {
  const key = `${base}${query}`;
  return path.join(CACHE_ROOT, crypto.createHash("sha1").update(key).digest("hex"));
}

function fetchMapping(base, query, identity) {
  return new Promise((resolve) => {
    const headers = { host: `${API.host}:${API.port}` };
    for (const [k, v] of Object.entries(identity || {})) {
      if (v) headers[k] = v;
    }
    const up = http.request(
      { host: API.host, port: API.port, path: base + query, method: "GET", headers },
      (res) => {
        let body = "";
        res.setEncoding("utf8");
        res.on("data", (c) => (body += c));
        res.on("end", () =>
          resolve({ status: res.statusCode || 500, body, contentType: res.headers["content-type"] }),
        );
      },
    );
    up.on("error", (err) => resolve({ status: 502, body: String(err) }));
    up.end();
  });
}

function mapToHost(p) {
  if (p.startsWith("/media/frigate/")) {
    return path.join(MEDIA_ROOT, p.slice("/media/frigate/".length));
  }
  return p;
}

function buildConcatList(mapping) {
  const lines = [];
  const seq = mapping.sequences?.[0];
  if (!seq || !Array.isArray(seq.clips)) return { lines, total: 0, skipped: 0 };

  const durations = mapping.durations || [];
  let total = 0;
  let skipped = 0;
  let elapsed = 0;

  for (let i = 0; i < seq.clips.length; i += 1) {
    const clip = seq.clips[i];
    const durMs = durations[i] ?? durations[durations.length - 1] ?? 0;
    const durS = durMs / 1000;

    if (elapsed > MAX_WINDOW_S) {
      skipped += seq.clips.length - i;
      break;
    }

    const hostPath = mapToHost(clip.path);
    let ok = false;
    try {
      ok = fs.statSync(hostPath).isFile();
    } catch {
      ok = false;
    }

    if (!ok) {
      skipped += 1;
      elapsed += durS;
      continue;
    }

    const from = (clip.clipFrom ?? 0) / 1000;
    lines.push(`file '${hostPath.replace(/'/g, "'\\''")}'`);
    lines.push(`inpoint ${from.toFixed(3)}`);
    lines.push(`outpoint ${(from + durS).toFixed(3)}`);
    total += durS;
    elapsed += durS;
  }

  return { lines, total, skipped };
}

async function generate(cacheKeyDir, mapping, query, baseUrl) {
  const tmp = `${cacheKeyDir}.tmp-${process.pid}-${Date.now()}`;
  await fsp.mkdir(tmp, { recursive: true });

  const { lines, total, skipped } = buildConcatList(mapping);
  if (lines.length === 0) {
    await fsp.rm(tmp, { recursive: true, force: true });
    return { ok: false, reason: "no-source" };
  }

  const listFile = path.join(tmp, "list.txt");
  await fsp.writeFile(listFile, lines.join("\n") + "\n");

  const args = [
    "-hide_banner",
    "-loglevel",
    "error",
    "-f",
    "concat",
    "-safe",
    "0",
    "-i",
    listFile,
    "-c",
    "copy",
    "-f",
    "hls",
    "-hls_time",
    String(HLS_TIME),
    "-hls_segment_type",
    "fmp4",
    "-hls_playlist_type",
    "vod",
    "-hls_list_size",
    "0",
    "-hls_segment_filename",
    path.join(tmp, "seg%d.m4s"),
    path.join(tmp, "master.m3u8"),
  ];

  const result = await withSlot(
    () =>
      new Promise((resolve) => {
        const proc = spawn("ffmpeg", args, { stdio: ["ignore", "ignore", "pipe"] });
        let stderr = "";
        proc.stderr.setEncoding("utf8");
        proc.stderr.on("data", (c) => {
          if (stderr.length < 4000) stderr += c;
        });
        proc.on("error", (err) => resolve({ code: -1, stderr: String(err) }));
        proc.on("close", (code) => resolve({ code, stderr }));
      }),
  );

  if (result.code !== 0) {
    await fsp.rm(tmp, { recursive: true, force: true });
    return { ok: false, reason: "ffmpeg", stderr: result.stderr.slice(-1500) };
  }

  // 把播放列表内的相对 URI 改写成可选中的绝对路径，并保留原始 query
  const playlistPath = path.join(tmp, "master.m3u8");
  const text = await fsp.readFile(playlistPath, "utf8");
  const suffix = query || "";
  const rewritten = text
    .split("\n")
    .map((line) => {
      if (line.startsWith("#EXT-X-MAP:")) {
        return line.replace(/URI="([^"]+)"/, (_, uri) => `URI="${baseUrl}/${uri}${suffix}"`);
      }
      if (line.startsWith("#") || line.trim() === "") return line;
      return `${baseUrl}/${line.trim()}${suffix}`;
    })
    .join("\n");
  await fsp.writeFile(playlistPath, rewritten);

  // 原子替换：已存在同键目录时丢弃旧的
  await fsp.rm(cacheKeyDir, { recursive: true, force: true });
  await fsp.rename(tmp, cacheKeyDir);

  return { ok: true, duration: Math.round(total), skipped };
}

async function evict() {
  let entries;
  try {
    entries = await fsp.readdir(CACHE_ROOT);
  } catch {
    return;
  }

  const now = Date.now();
  const stats = [];
  for (const name of entries) {
    if (name.includes(".tmp-")) {
      const full = path.join(CACHE_ROOT, name);
      const st = await fsp.stat(full).catch(() => null);
      if (st && now - st.mtimeMs > TTL_MS) {
        await fsp.rm(full, { recursive: true, force: true });
      }
      continue;
    }
    const full = path.join(CACHE_ROOT, name);
    const st = await fsp.stat(full).catch(() => null);
    if (!st || !st.isDirectory()) continue;
    if (now - st.mtimeMs > TTL_MS) {
      await fsp.rm(full, { recursive: true, force: true });
      continue;
    }
    let bytes = 0;
    const files = await fsp.readdir(full).catch(() => []);
    for (const f of files) {
      const s = await fsp.stat(path.join(full, f)).catch(() => null);
      if (s) bytes += s.size;
    }
    stats.push({ full, bytes, mtime: st.mtimeMs });
  }

  let total = stats.reduce((sum, s) => sum + s.bytes, 0);
  if (total <= MAX_BYTES) return;

  stats.sort((a, b) => a.mtime - b.mtime);
  for (const s of stats) {
    if (total <= MAX_BYTES) break;
    await fsp.rm(s.full, { recursive: true, force: true });
    total -= s.bytes;
  }
}

function serveFile(res, filePath, contentType) {
  fs.stat(filePath, (err, st) => {
    if (err || !st.isFile()) {
      sendJson(res, 404, { success: false, message: "Not Found" });
      return;
    }
    res.writeHead(200, {
      "content-type": contentType,
      "cache-control": "no-store",
      "content-length": st.size,
      "accept-ranges": "bytes",
    });
    fs.createReadStream(filePath).pipe(res);
  });
}

function contentTypeFor(file) {
  if (file.endsWith(".m3u8")) return "application/vnd.apple.mpegurl";
  if (file.endsWith(".m4s")) return "video/iso.segment";
  if (file.endsWith(".mp4")) return "video/mp4";
  return "application/octet-stream";
}

export async function handleVod(req, res, { url, identity }) {
  if (req.method !== "GET" && req.method !== "HEAD") {
    sendJson(res, 405, { success: false, message: "Method Not Allowed" });
    return;
  }

  const { base, file, query } = splitVodPath(url);
  const dir = cacheDir(base, query);
  // ffmpeg 只产出 master.m3u8，index.m3u8 与 master.m3u8 是同一个播放列表的两种入口名
  const diskFile = file === "index.m3u8" ? "master.m3u8" : file;
  const target = path.join(dir, diskFile);

  if (!target.startsWith(dir + path.sep)) {
    sendJson(res, 400, { success: false, message: "Bad Request" });
    return;
  }

  // 命中缓存直接回，避免重复拉 mapping 与切片
  if (fs.existsSync(target)) {
    serveFile(res, target, contentTypeFor(file));
    return;
  }

  const key = `${base}${query}`;
  let job = inFlight.get(key);
  if (!job) {
    job = (async () => {
      await evict();
      const mapping = await fetchMapping(base, query, identity);
      if (mapping.status !== 200) {
        return { ok: false, status: mapping.status, body: mapping.body };
      }
      let parsed;
      try {
        parsed = JSON.parse(mapping.body);
      } catch {
        return { ok: false, status: 502, body: "invalid mapping json" };
      }
      const baseUrl = base;
      return generate(dir, parsed, query, baseUrl);
    })().finally(() => inFlight.delete(key));
    inFlight.set(key, job);
  }

  const result = await job;
  if (!result.ok) {
    if (result.status) {
      res.writeHead(result.status, {
        "content-type": "application/json",
        "cache-control": "no-store",
      });
      res.end(result.body);
      return;
    }
    if (result.reason === "no-source") {
      sendJson(res, 404, {
        success: false,
        message: "No recorded segments found for this window",
      });
      return;
    }
    console.error("[vod] ffmpeg failed:", result.stderr || result.reason);
    sendJson(res, 500, { success: false, message: "Failed to generate playlist" });
    return;
  }

  if (!fs.existsSync(target)) {
    sendJson(res, 404, { success: false, message: "Not Found" });
    return;
  }
  serveFile(res, target, contentTypeFor(file));
}
