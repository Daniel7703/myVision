#!/usr/bin/env node
// 本地开发用反向代理：模拟 Docker 镜像里 nginx 的路由与 auth_request
//
// 同时监听两个端口，职责与镜像里的 nginx 一致：
//   内部端口（默认 5000）声明自己为 networking.listen.internal，免登录
//   对外端口（默认 8971）声明自己为 networking.listen.external，强制 JWT
//
// 路由：
//   /api/*            -> 127.0.0.1:5001（去掉 /api 前缀）
//   /ws               -> 127.0.0.1:5002（WebSocket）
//   /live/jsmpeg/*    -> 127.0.0.1:8082（去掉 /live/jsmpeg 前缀）
//   /live/*/api/ws    -> 127.0.0.1:1984/api/ws（go2rtc）
//   /api/go2rtc/webrtc -> 127.0.0.1:1984/api/webrtc
//   /clips|/recordings|/exports|/cache|/preview -> /media/frigate 下的静态文件
import http from "node:http";
import net from "node:net";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { handleVod } from "./vod.mjs";

const INTERNAL_PORT = Number(
  process.env.GATEWAY_INTERNAL_PORT || process.env.GATEWAY_PORT || 5000,
);
const EXTERNAL_PORT = Number(process.env.GATEWAY_EXTERNAL_PORT || 8971);
const API = { host: "127.0.0.1", port: 5001 };
const WS = { host: "127.0.0.1", port: 5002 };
const GO2RTC = { host: "127.0.0.1", port: 1984 };
const JSMpeg = { host: "127.0.0.1", port: 8082 };
// 网关跑在宿主机上，静态媒体实际位于仓库的 debug/（等价于镜像里的 /media/frigate）
const MEDIA_ROOT =
  process.env.GATEWAY_MEDIA_ROOT ||
  path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "debug");
const DEBUG = !!process.env.GATEWAY_DEBUG;
// GATEWAY_VOD=off 时 /vod/* 回到未实现状态（501）
const VOD_ENABLED = (process.env.GATEWAY_VOD || "on") !== "off";

// 对应 nginx 里 auth_request off 的三个 location，路径为剥掉 /api 后的形态。
// 按路径精确匹配、不限定方法：后端的 /logout 是 GET，登录是 POST，重置是 GET。
const AUTH_EXEMPT = new Set([
  "/login",
  "/logout",
  "/auth/first_time_login",
  "/phone_camera/pair",
]);

const MIME = {
  ".mp4": "video/mp4",
  ".m4s": "video/iso.segment",
  ".m4v": "video/mp4",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".png": "image/png",
  ".webp": "image/webp",
  ".gif": "image/gif",
  ".json": "application/json",
  ".m3u8": "application/vnd.apple.mpegurl",
  ".ts": "video/mp2t",
};

function pickPath(url) {
  const u = new URL(url, "http://localhost");
  const p = u.pathname;

  if (p.startsWith("/live/mse/api/ws") || p.startsWith("/live/webrtc/api/ws")) {
    return { target: GO2RTC, path: "/api/ws" + u.search, auth: true };
  }
  if (p.startsWith("/live/webrtc/webrtc.html")) {
    return { target: GO2RTC, path: "/webrtc.html", auth: true };
  }
  if (p.startsWith("/live/jsmpeg/")) {
    return {
      target: JSMpeg,
      path: p.slice("/live/jsmpeg".length) + u.search,
      auth: true,
    };
  }
  if (p === "/api/go2rtc/webrtc") {
    return { target: GO2RTC, path: "/api/webrtc" + u.search, auth: true };
  }
  if (p.startsWith("/ws")) {
    return { target: WS, path: p + u.search, auth: true };
  }
  if (p.startsWith("/vod/")) {
    if (VOD_ENABLED) return { target: null, vod: true, auth: true };
    return { target: null, status: 501, auth: true };
  }
  if (
    p.startsWith("/clips/") ||
    p.startsWith("/recordings/") ||
    p.startsWith("/exports/") ||
    p.startsWith("/cache/") ||
    p.startsWith("/preview/")
  ) {
    return { target: null, file: p, auth: true };
  }
  if (p.startsWith("/api/")) {
    return { target: API, path: p.slice(4) + u.search, auth: true };
  }
  return { target: API, path: p + u.search, auth: true };
}

// 白名单按"剥掉 /api 后的路径"精确匹配，避免前缀放行未来新增的路径
function isAuthExempt(method, url) {
  const p = new URL(url, "http://localhost").pathname;
  const apiPath = p.startsWith("/api/") ? p.slice(4) : p;
  const exempt = AUTH_EXEMPT.has(apiPath);
  if (DEBUG && exempt) {
    console.log(`[gateway] ${method} ${apiPath} -> auth exempt`);
  }
  return exempt;
}

// 模拟 nginx 的 auth_request /auth 子请求
// listenPort 决定声明自己是内部端口还是对外端口，必须取实际监听端口
function requestHost(req, listenPort) {
  const forwarded = req.headers["x-forwarded-host"];
  if (forwarded) return String(forwarded).split(",")[0].trim();
  return req.headers.host || `localhost:${listenPort}`;
}

function requestProto(req) {
  const forwarded = req.headers["x-forwarded-proto"];
  if (forwarded) return String(forwarded).split(",")[0].trim();
  return "http";
}

function authSubrequest(req, listenPort) {
  return new Promise((resolve) => {
    const host = requestHost(req, listenPort);
    const headers = {
      "x-original-method": req.method,
      "x-original-url": req.url,
      "x-server-port": String(listenPort),
      "x-forwarded-proto": requestProto(req),
      "x-original-host": host,
      "x-forwarded-host": host,
      "x-csrf-token": "1",
      "content-length": "0",
    };
    if (req.headers.origin) headers.origin = req.headers.origin;
    if (req.headers.upgrade) headers["x-original-upgrade"] = req.headers.upgrade;
    if (req.headers.authorization) {
      headers.authorization = req.headers.authorization;
    }
    if (req.headers.cookie) headers.cookie = req.headers.cookie;
    // Scoped phone publish credentials (only the go2rtc WHIP endpoint accepts
    // them). Mirrors auth_location.conf in the image's nginx config.
    if (req.headers["x-phone-camera-token"]) {
      headers["x-phone-camera-token"] = req.headers["x-phone-camera-token"];
    }

    const up = http.request(
      { host: API.host, port: API.port, path: "/auth", method: "GET", headers },
      (res) => {
        res.resume();
        res.on("end", () =>
          resolve({
            status: res.statusCode || 500,
            user: res.headers["remote-user"],
            role: res.headers["remote-role"],
            groups: res.headers["remote-groups"],
            name: res.headers["remote-name"],
            email: res.headers["remote-email"],
            setCookie: res.headers["set-cookie"],
            location: res.headers["location"],
          }),
        );
      },
    );
    up.on("error", () => resolve({ status: 502 }));
    up.end();
  });
}

function serveStatic(req, res, filePath) {
  const rel = decodeURIComponent(filePath).replace(/\.\./g, "");
  const abs = path.join(MEDIA_ROOT, rel);
  fs.stat(abs, (err, st) => {
    if (err || !st.isFile()) {
      res.writeHead(404, { "content-type": "application/json" });
      res.end(JSON.stringify({ success: false, message: "Not Found" }));
      return;
    }
    const type =
      MIME[path.extname(abs).toLowerCase()] || "application/octet-stream";
    const range = req.headers.range;
    if (range) {
      const m = /bytes=(\d*)-(\d*)/.exec(range);
      let start = m && m[1] ? Number(m[1]) : 0;
      let end = m && m[2] ? Number(m[2]) : st.size - 1;
      if (start >= st.size) {
        res.writeHead(416, { "content-range": `bytes */${st.size}` });
        res.end();
        return;
      }
      end = Math.min(end, st.size - 1);
      res.writeHead(206, {
        "content-type": type,
        "content-range": `bytes ${start}-${end}/${st.size}`,
        "accept-ranges": "bytes",
        "content-length": end - start + 1,
      });
      fs.createReadStream(abs, { start, end }).pipe(res);
      return;
    }
    res.writeHead(200, {
      "content-type": type,
      "accept-ranges": "bytes",
      "content-length": st.size,
    });
    fs.createReadStream(abs).pipe(res);
  });
}

function createGateway(listenPort) {
  const server = http.createServer(async (req, res) => {
    const hit = pickPath(req.url);
    const host = requestHost(req, listenPort);
    const exempt = isAuthExempt(req.method, req.url);

    let auth = null;
    if (hit.auth && !exempt) {
      auth = await authSubrequest(req, listenPort);
      if (DEBUG) {
        console.log(
          `[gateway:${listenPort}] ${req.method} ${req.url} -> /auth=${auth.status} user=${auth.user || "-"} role=${auth.role || "-"} cookie=${req.headers.cookie ? "yes" : "no"}`,
        );
      }
      if (auth.setCookie) res.setHeader("set-cookie", auth.setCookie);
      if (!(auth.status >= 200 && auth.status < 300)) {
        res.writeHead(auth.status, {
          "content-type": "application/json",
          ...(auth.location ? { location: auth.location } : {}),
        });
        res.end(
          JSON.stringify({ success: false, message: "Authentication required" }),
        );
        return;
      }
    } else if (!hit.auth && DEBUG) {
      console.log(`[gateway:${listenPort}] ${req.method} ${req.url} -> no auth`);
    }

    if (hit.vod) {
      const identity = {
        "remote-user": auth?.user,
        "remote-role": auth?.role,
        "remote-groups": auth?.groups,
        "remote-name": auth?.name,
        "remote-email": auth?.email,
      };
      handleVod(req, res, { url: req.url, identity }).catch((err) => {
        console.error("[gateway] vod handler error:", err);
        if (!res.headersSent) {
          res.writeHead(500, { "content-type": "application/json" });
        }
        res.end(JSON.stringify({ success: false, message: "vod handler error" }));
      });
      return;
    }

    if (!hit.target) {
      if (hit.status) {
        res.writeHead(hit.status, { "content-type": "application/json" });
        res.end(
          JSON.stringify({
            success: false,
            message: "Not implemented in dev proxy",
          }),
        );
        return;
      }
      serveStatic(req, res, hit.file);
      return;
    }

    const { host: targetHost, port } = hit.target;
    const headers = {
      ...req.headers,
      host: `${targetHost}:${port}`,
      "x-forwarded-host": host,
      "x-forwarded-proto": requestProto(req),
      "x-original-url": req.url,
    };
    if (auth && auth.user) headers["remote-user"] = auth.user;
    if (auth && auth.role) headers["remote-role"] = auth.role;
    if (auth && auth.groups) headers["remote-groups"] = auth.groups;
    if (auth && auth.name) headers["remote-name"] = auth.name;
    if (auth && auth.email) headers["remote-email"] = auth.email;

    const upstream = http.request(
      { host: targetHost, port, method: req.method, path: hit.path, headers },
      (ur) => {
        res.writeHead(ur.statusCode || 502, ur.headers);
        ur.pipe(res);
      },
    );
    upstream.on("error", (err) => {
      if (!res.headersSent) {
        res.writeHead(502, { "content-type": "application/json" });
      }
      res.end(
        JSON.stringify({ success: false, message: `upstream error: ${err.message}` }),
      );
    });
    req.pipe(upstream);
  });

  server.on("upgrade", async (req, socket, head) => {
    socket.on("error", () => {});
    const hit = pickPath(req.url);

    let auth = null;
    if (hit.auth && !isAuthExempt(req.method, req.url)) {
      auth = await authSubrequest(req, listenPort);
      if (DEBUG) {
        console.log(
          `[gateway:${listenPort}] upgrade ${req.url} -> /auth=${auth.status} user=${auth.user || "-"} role=${auth.role || "-"}`,
        );
      }
      if (!(auth.status >= 200 && auth.status < 300)) {
        socket.end(
          `HTTP/1.1 ${auth.status} Unauthorized\r\nConnection: close\r\n` +
            `Location: ${auth.location || "/login"}\r\nContent-Length: 0\r\n\r\n`,
        );
        return;
      }
    }

    const target = hit.target || API;
    const host = requestHost(req, listenPort);
    const upstream = net.connect(target.port, target.host, () => {
      const lines = [`${req.method} ${hit.path || req.url} HTTP/1.1`];
      const headers = {
        ...req.headers,
        host: `${target.host}:${target.port}`,
        "x-forwarded-host": host,
        "x-forwarded-proto": requestProto(req),
      };
      // jsmpeg 与服务端 WS 广播按 remote-role 判断摄像头可见性，
      // 升级请求不带身份头时后端会认为没有角色并丢弃所有帧
      if (auth && auth.user) headers["remote-user"] = auth.user;
      if (auth && auth.role) headers["remote-role"] = auth.role;
      if (auth && auth.groups) headers["remote-groups"] = auth.groups;
      for (const [k, v] of Object.entries(headers)) {
        if (k.toLowerCase() === "host") continue;
        lines.push(`${k}: ${Array.isArray(v) ? v.join(", ") : v}`);
      }
      lines.push(`host: ${target.host}:${target.port}`, "", "");
      upstream.write(lines.join("\r\n"));
      if (head && head.length) upstream.write(head);
      upstream.pipe(socket);
      socket.pipe(upstream);
    });
    upstream.on("error", () => socket.destroy());
    socket.on("error", () => upstream.destroy());
  });

  server.listen(listenPort, "127.0.0.1", () => {
    console.log(`[gateway] internal/external 监听 http://127.0.0.1:${listenPort}`);
  });

  return server;
}

createGateway(INTERNAL_PORT);
createGateway(EXTERNAL_PORT);
