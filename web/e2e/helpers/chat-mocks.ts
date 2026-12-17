/**
 * Deterministic chat completion and attachment routes shared by E2E specs.
 *
 * The chat stream mock records request bodies and completion counters on
 * `window.__chatRequests` / `window.__chatStreamsDone` so tests can assert
 * attachment binding and stream completion without relying on timing.
 */

import type { FrigateApp } from "../fixtures/frigate-test";
import { PLACEHOLDER_PNG } from "./api-mocker";

export type ChatRequestRecord = {
  url: string;
  body: Record<string, unknown> | null;
};

export type AttachmentRecord = {
  id: string;
  kind: "image" | "video";
  name: string;
  media_type: string;
};

export type ChatStreamOptions = {
  status?: number;
  errorMessage?: string;
  chunkDelayMs?: number;
};

export function installChatStreamOverride(
  app: FrigateApp,
  chunks: Record<string, unknown>[],
  options: ChatStreamOptions = {},
) {
  const status = options.status ?? 200;
  const errorMessage = options.errorMessage ?? "boom";
  const chunkDelayMs = options.chunkDelayMs ?? 0;

  return app.page.addInitScript(
    ({
      chunks: streamChunks,
      status: responseStatus,
      errorMessage: error,
      chunkDelayMs: delay,
    }) => {
      const state = window as unknown as {
        __chatRequests: ChatRequestRecord[];
        __chatStreamsDone: number;
        fetch: typeof fetch;
      };
      state.__chatRequests = [];
      state.__chatStreamsDone = 0;
      const originalFetch = window.fetch.bind(window);

      window.fetch = async (
        input: RequestInfo | URL,
        init?: RequestInit,
      ): Promise<Response> => {
        const url =
          typeof input === "string"
            ? input
            : input instanceof URL
              ? input.toString()
              : input.url;

        if (!url.includes("chat/completion")) {
          return originalFetch(input, init);
        }

        let body: Record<string, unknown> | null = null;
        if (typeof init?.body === "string") {
          try {
            body = JSON.parse(init.body) as Record<string, unknown>;
          } catch {
            body = null;
          }
        }
        state.__chatRequests.push({ url, body });

        if (responseStatus !== 200) {
          return new Response(JSON.stringify({ error }), {
            status: responseStatus,
            headers: { "Content-Type": "application/json" },
          });
        }

        const encoder = new TextEncoder();
        const stream = new ReadableStream({
          async start(controller) {
            for (const chunk of streamChunks) {
              if (delay > 0) {
                await new Promise((resolve) => setTimeout(resolve, delay));
              }
              controller.enqueue(encoder.encode(`${JSON.stringify(chunk)}\n`));
            }
            controller.close();
            state.__chatStreamsDone += 1;
          },
        });

        return new Response(stream, {
          status: 200,
          headers: { "Content-Type": "application/x-ndjson" },
        });
      };
    },
    { chunks, status, errorMessage, chunkDelayMs },
  );
}

export type AttachmentRouteState = {
  uploadRequests: number;
  uploads: AttachmentRecord[];
  failNextUpload: boolean;
  uploadGate: Promise<void> | null;
};

export function installAttachmentRoutes(app: FrigateApp): AttachmentRouteState {
  const state: AttachmentRouteState = {
    uploadRequests: 0,
    uploads: [],
    failNextUpload: false,
    uploadGate: null,
  };

  return (
    void app.page.route("**/api/chat/attachments**", async (route) => {
      const request = route.request();
      const url = request.url();

      const contentMatch = url.match(
        /\/api\/chat\/attachments\/([^/]+)\/content(?:\?.*)?$/,
      );
      if (request.method() === "GET" && contentMatch) {
        const meta = state.uploads.find((item) => item.id === contentMatch[1]);
        await route.fulfill({
          body:
            meta?.kind === "video"
              ? Buffer.from("video-placeholder")
              : PLACEHOLDER_PNG,
          contentType: meta?.media_type ?? "image/png",
        });
        return;
      }

      if (
        request.method() === "POST" &&
        /\/api\/chat\/attachments\/?(?:\?.*)?$/.test(url)
      ) {
        state.uploadRequests += 1;
        if (state.uploadGate) {
          const gate = state.uploadGate;
          state.uploadGate = null;
          await gate;
        }

        if (state.failNextUpload) {
          state.failNextUpload = false;
          await route.fulfill({
            status: 500,
            json: { error: "upload failed" },
          });
          return;
        }

        const rawBody = request.postData() ?? "";
        const fileNameMatch = rawBody.match(/filename="([^"]+)"/);
        const name = fileNameMatch?.[1] ?? "upload.png";
        const lower = name.toLowerCase();
        const kind: "image" | "video" =
          lower.endsWith(".mp4") ||
          lower.endsWith(".webm") ||
          lower.endsWith(".mov") ||
          lower.endsWith(".mpeg") ||
          lower.endsWith(".mpg") ||
          lower.endsWith(".mkv")
            ? "video"
            : "image";
        const id = `att-${state.uploadRequests}`;
        const mediaType = kind === "image" ? "image/png" : "video/mp4";
        state.uploads.push({ id, kind, name, media_type: mediaType });
        await route.fulfill({
          status: 201,
          json: {
            attachment: {
              id,
              kind,
              name,
              media_type: mediaType,
              size_bytes: Math.max(1, rawBody.length),
              status: "pending",
              preview: { width: 100, height: 80 },
              url: `/api/chat/attachments/${id}/content`,
            },
          },
        });
      }
    }),
    state
  );
}

export function imageFile(name: string) {
  return {
    name,
    mimeType: "image/png",
    buffer: Buffer.from(PLACEHOLDER_PNG),
  };
}
