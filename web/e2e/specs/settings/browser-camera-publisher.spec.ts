/**
 * Browser camera publishing -- MEDIUM tier.
 *
 * Exercises the WHIP publisher without a real camera. Media capture, codec
 * capabilities, and RTCPeerConnection are replaced in the page before the app
 * loads, and the publishing answer is mocked at the network layer.
 */

import { test, expect } from "../../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import type { CameraConnectionDetail } from "../../../src/types/cameraConnection";

const BROWSER_DETAIL: CameraConnectionDetail = {
  camera: "front_door",
  source_type: "browser",
  upstream: null,
  inputs: [],
  go2rtc_stream: null,
  webui_url: null,
  onvif_host: null,
  status: {
    configured: true,
    online: false,
    last_publish_at: null,
    never_published: true,
    error: null,
  },
  capabilities: {
    edit_source: false,
    read_only: true,
    credentials: false,
    clear_credential: false,
    manage_pairing: false,
    manage_publish: true,
    requires_restart: false,
  },
};

async function installBrowserMocks(
  page: Page,
  options: {
    denied?: boolean;
    h264?: boolean;
    hidden?: boolean;
  } = {},
) {
  await page.addInitScript(
    ({ denied, h264, hidden }) => {
      const canvas = document.createElement("canvas");
      canvas.width = 1280;
      canvas.height = 720;
      const stream = canvas.captureStream(10);

      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: {
          getUserMedia: async () => {
            if (denied) {
              throw new DOMException("denied", "NotAllowedError");
            }
            return stream;
          },
        },
      });

      const codec = h264 ? "video/H264" : "video/VP8";
      const sdp = h264
        ? "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n"
        : "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 VP8/90000\r\n";

      (
        window as unknown as {
          RTCRtpSender: { getCapabilities: () => unknown };
        }
      ).RTCRtpSender.getCapabilities = () => ({
        codecs: [{ mimeType: codec, clockRate: 90000, channels: 0 }],
        headerExtensions: [],
      });

      class FakePeerConnection {
        iceGatheringState = "complete";
        localDescription = { type: "offer", sdp };

        addTransceiver() {
          return { setCodecPreferences: () => {} };
        }

        async createOffer() {
          return this.localDescription;
        }

        async setLocalDescription() {}

        async setRemoteDescription() {}

        addEventListener() {}

        removeEventListener() {}

        close() {}
      }

      (
        window as unknown as { RTCPeerConnection: typeof FakePeerConnection }
      ).RTCPeerConnection = FakePeerConnection;

      if (hidden) {
        Object.defineProperty(document, "hidden", {
          configurable: true,
          value: true,
        });
      }
    },
    {
      denied: options.denied ?? false,
      h264: options.h264 ?? true,
      hidden: options.hidden ?? false,
    },
  );
}

async function openPublisher(page: Page) {
  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: {} }),
  );
  await page.route("**/api/local_cameras/cameras", (route) =>
    route.fulfill({ json: { cameras: [] } }),
  );
  await page.route("**/api/cameras/front_door/connection", (route) =>
    route.fulfill({ json: BROWSER_DETAIL }),
  );
  await page.route(
    "**/api/local_cameras/cameras/front_door/publish-token",
    (route) =>
      route.fulfill({
        json: {
          success: true,
          camera: BROWSER_DETAIL,
          device_token: "publish-token",
          token_type: "Bearer",
          expires_at: Math.floor(Date.now() / 1000) + 600,
          publish_path: "/api/go2rtc/webrtc?src=front_door",
        },
      }),
  );
  await page.route("**/api/go2rtc/webrtc**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/sdp",
      body: "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n",
    }),
  );

  await page.goto("/settings?page=cameraManagement");
  await expect(
    page.getByRole("heading", { name: /Manage Cameras/i }),
  ).toBeVisible();
  const row = page.getByText("Front Door", { exact: true }).locator("..");
  await row.getByRole("button", { name: "Edit camera details" }).click();
  const dialog = page.getByRole("dialog");
  await dialog
    .getByRole("button", { name: "Publish from this browser" })
    .click();
  await expect(dialog.getByTestId("browser-camera-publisher")).toBeVisible();
  return dialog;
}

test.describe("browser camera publisher @medium @mobile", () => {
  test("publishes and stops", async ({ frigateApp }) => {
    await installBrowserMocks(frigateApp.page);
    const dialog = await openPublisher(frigateApp.page);

    await dialog.getByRole("button", { name: "Start publishing" }).click();

    await expect(
      dialog.getByRole("button", { name: "Stop publishing" }),
    ).toBeVisible();
    await dialog.getByRole("button", { name: "Stop publishing" }).click();
    await expect(dialog.getByText("Stopped")).toBeVisible();
  });

  test("shows a translated permission error", async ({ frigateApp }) => {
    await installBrowserMocks(frigateApp.page, { denied: true });
    const dialog = await openPublisher(frigateApp.page);

    await dialog.getByRole("button", { name: "Start publishing" }).click();

    await expect(
      dialog.getByText(
        "Camera permission was denied. Allow camera access in the browser and try again.",
      ),
    ).toBeVisible();
  });

  test("rejects a browser without H.264", async ({ frigateApp }) => {
    await installBrowserMocks(frigateApp.page, { h264: false });
    const dialog = await openPublisher(frigateApp.page);

    await dialog.getByRole("button", { name: "Start publishing" }).click();

    await expect(
      dialog.getByText(
        "This browser cannot provide an H.264 stream. Use a browser with H.264 support.",
      ),
    ).toBeVisible();
  });

  test("refuses to publish from a hidden page", async ({ frigateApp }) => {
    await installBrowserMocks(frigateApp.page, { hidden: true });
    const dialog = await openPublisher(frigateApp.page);

    await dialog.getByRole("button", { name: "Start publishing" }).click();

    await expect(
      dialog.getByText(
        "Keep this tab in the foreground while publishing. The stream stops when the tab is hidden.",
      ),
    ).toBeVisible();
  });
});
