/**
 * Phone camera E2E tests.
 *
 * Covers the settings wizard and the standalone publish page. WebRTC tests
 * use a local loopback answerer so the page can reach connectionState
 * "connected" without a real go2rtc instance.
 */

import { test, expect, type Page } from "../fixtures/frigate-test";

const PAIRING_EXPIRES = Math.floor(Date.now() / 1000) + 600;

function summary(overrides: Record<string, unknown> = {}) {
  return {
    camera: "phone",
    version: 1,
    configured: true,
    online: false,
    paired: true,
    pairing_active: false,
    pairing_expires_at: null,
    last_publish_at: null,
    never_published: true,
    ...overrides,
  };
}

function pairingResponse(
  code = "123456",
  overrides: Record<string, unknown> = {},
) {
  const pairingUrl = `https://nvr.example.com:8971/phone-camera.html?camera=phone&code=${code}`;
  return {
    success: true,
    camera: summary({ paired: false, pairing_active: true }),
    pairing_code: code,
    pairing_expires_at: PAIRING_EXPIRES,
    pairing_url: pairingUrl,
    pairing_url_status: "ready",
    pairing_url_options: [
      {
        url: pairingUrl,
        source: "public_url",
        interface: null,
        secure: true,
        usable: true,
      },
    ],
    ...overrides,
  };
}

async function openPhoneCameraWizard(page: Page) {
  await page.goto("/settings?page=cameraManagement");
  await expect(
    page.getByRole("heading", { name: /Manage Cameras/i }),
  ).toBeVisible();
  await page.getByRole("button", { name: /Add New Camera/i }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await dialog.getByRole("radio", { name: /Phone camera/i }).click();
  await expect(dialog.getByTestId("phone-camera-picker")).toBeVisible();
  return dialog;
}

async function openPairingPanel(page: Page, response: unknown) {
  await page.route(/\/api\/phone_camera(\/|$)/, async (route) => {
    const request = route.request();
    if (request.url().endsWith("/phone_camera") && request.method() === "GET") {
      return route.fulfill({ json: { cameras: [] } });
    }
    if (
      request.url().endsWith("/phone_camera") &&
      request.method() === "POST"
    ) {
      return route.fulfill({ json: response });
    }
    return route.fallback();
  });

  const dialog = await openPhoneCameraWizard(page);
  await dialog.getByPlaceholder(/front_door/i).fill("phone");
  await dialog.getByRole("button", { name: /^Continue$/i }).click();
  await dialog.getByRole("button", { name: /^Create$/i }).click();
  await expect(dialog.getByTestId("phone-pairing-view")).toBeVisible();
  return dialog;
}

async function installLoopbackAnswerer(page: Page) {
  await page.addInitScript(() => {
    const target = window as unknown as {
      __phoneTestAnswer: (offer: string) => Promise<string>;
    };
    target.__phoneTestAnswer = async (offer: string) => {
      const pc = new RTCPeerConnection();
      (
        window as unknown as { __phoneTestRemotePC: RTCPeerConnection }
      ).__phoneTestRemotePC = pc;
      await pc.setRemoteDescription({ type: "offer", sdp: offer });
      const answer = await pc.createAnswer();
      await pc.setLocalDescription(answer);

      if (pc.iceGatheringState !== "complete") {
        await new Promise<void>((resolve) => {
          const timeout = window.setTimeout(resolve, 2000);
          pc.addEventListener("icegatheringstatechange", () => {
            if (pc.iceGatheringState === "complete") {
              window.clearTimeout(timeout);
              resolve();
            }
          });
        });
      }

      return pc.localDescription?.sdp ?? "";
    };
  });
}

async function installFakeCamera(page: Page) {
  await page.addInitScript(() => {
    navigator.mediaDevices.getUserMedia = async () => {
      const canvas = document.createElement("canvas");
      canvas.width = 1280;
      canvas.height = 720;
      const context = canvas.getContext("2d");
      let frame = 0;
      const draw = () => {
        if (context) {
          context.fillStyle = frame % 2 === 0 ? "#123456" : "#654321";
          context.fillRect(0, 0, canvas.width, canvas.height);
        }
        frame += 1;
        requestAnimationFrame(draw);
      };
      draw();
      return canvas.captureStream(10);
    };
  });
}

async function installStoredCredential(page: Page) {
  await page.addInitScript(() => {
    localStorage.setItem(
      "frigate.phoneCamera.phone",
      JSON.stringify({
        token: "test-device-token",
        expires_at: Math.floor(Date.now() / 1000) + 3600,
      }),
    );
  });
}

test.describe("Phone camera settings @medium @mobile", () => {
  test("opens the phone camera source from the camera wizard", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await page.route(/\/api\/phone_camera$/, (route) =>
      route.fulfill({ json: { cameras: [] } }),
    );

    await expect(
      page.getByRole("button", { name: /Add Phone Camera/i }),
    ).toHaveCount(0);

    const dialog = await openPhoneCameraWizard(page);

    await expect(
      dialog.getByRole("radio", { name: /Phone camera/i }),
    ).toBeChecked();
    await expect(dialog.getByTestId("phone-camera-picker")).toContainText(
      /Important limitations/i,
    );
    await expect(dialog.getByTestId("phone-camera-picker")).toContainText(
      /Keep the phone browser in the foreground/i,
    );
    await expect(dialog.getByTestId("phone-camera-picker")).toContainText(
      /port 8555 over TCP and UDP/i,
    );
    await expect(dialog.getByTestId("phone-camera-empty")).toContainText(
      /No phone cameras configured/i,
    );
  });

  test("creates a camera and shows a copyable pairing code and link", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const created: unknown[] = [];

    await page.route(/\/api\/phone_camera(\/|$)/, async (route) => {
      const request = route.request();
      if (
        request.url().endsWith("/phone_camera") &&
        request.method() === "GET"
      ) {
        return route.fulfill({ json: { cameras: [] } });
      }
      if (
        request.url().endsWith("/phone_camera") &&
        request.method() === "POST"
      ) {
        created.push(request.postDataJSON());
        return route.fulfill({ json: pairingResponse() });
      }
      return route.fallback();
    });

    const dialog = await openPhoneCameraWizard(page);
    await dialog.getByPlaceholder(/front_door/i).fill("phone");
    await dialog.getByRole("button", { name: /^Continue$/i }).click();

    await expect(dialog.getByTestId("phone-camera-summary")).toContainText(
      "phone",
    );
    await dialog.getByRole("button", { name: /^Create$/i }).click();

    await expect(dialog.getByTestId("phone-pairing-view")).toBeVisible();
    await expect(
      dialog.getByRole("heading", { name: /Pair your phone/i }),
    ).toBeVisible();
    await expect(dialog.getByText("123456", { exact: true })).toBeVisible();
    await expect(
      dialog.getByText(/phone-camera\.html\?camera=phone&code=123456/),
    ).toBeVisible();
    expect(created).toEqual([{ name: "phone" }]);
  });

  test("warns about an HTTP pairing address and accepts an HTTPS base URL", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const code = "123456";
    const insecureUrl = `http://192.168.1.20:8971/phone-camera.html?camera=phone&code=${code}`;
    const response = pairingResponse(code, {
      pairing_url: null,
      pairing_url_status: "insecure",
      pairing_url_options: [
        {
          url: insecureUrl,
          source: "request",
          interface: null,
          secure: false,
          usable: false,
        },
      ],
    });

    const dialog = await openPairingPanel(page, response);

    await expect(dialog.getByText(/is not HTTPS/i)).toBeVisible();
    await expect(dialog.getByText(/A LAN address was detected/i)).toBeVisible();
    await expect(
      dialog.locator("code").filter({ hasText: insecureUrl }),
    ).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: /^Copy link$/i }),
    ).toBeDisabled();
    await expect(
      dialog.getByRole("button", { name: /^Open pairing page$/i }),
    ).toBeDisabled();

    const baseUrlInput = dialog.getByLabel(/Phone-accessible base URL/i);
    await expect(baseUrlInput).toHaveValue("http://192.168.1.20:8971/");
    await baseUrlInput.fill("https://nvr.example.com:8971/");
    await dialog.getByRole("button", { name: /^Use this address$/i }).click();

    await expect(
      dialog
        .locator("code")
        .filter({ hasText: "https://nvr.example.com:8971/phone-camera.html" }),
    ).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: /^Copy link$/i }),
    ).toBeEnabled();
    await expect(
      dialog.getByRole("button", { name: /^Open pairing page$/i }),
    ).toBeEnabled();
  });

  test("switches between detected pairing addresses", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const code = "123456";
    const secureUrl = `https://nvr.example.com:8971/phone-camera.html?camera=phone&code=${code}`;
    const insecureUrl = `http://192.168.1.20:8971/phone-camera.html?camera=phone&code=${code}`;
    const response = pairingResponse(code, {
      pairing_url: secureUrl,
      pairing_url_options: [
        {
          url: secureUrl,
          source: "public_url",
          interface: null,
          secure: true,
          usable: true,
        },
        {
          url: insecureUrl,
          source: "interface",
          interface: "eth0",
          secure: false,
          usable: false,
        },
      ],
    });

    const dialog = await openPairingPanel(page, response);
    const picker = dialog.getByLabel(/^Pairing address$/i);
    const copyLink = dialog.getByRole("button", { name: /^Copy link$/i });

    await expect(picker).toBeVisible();
    await expect(picker.locator("option")).toHaveCount(2);
    await expect(copyLink).toBeEnabled();

    await picker.selectOption(insecureUrl);
    await expect(
      dialog.locator("code").filter({ hasText: insecureUrl }),
    ).toBeVisible();
    await expect(dialog.getByText(/is not HTTPS/i)).toBeVisible();
    await expect(copyLink).toBeDisabled();
    await expect(
      dialog.getByRole("button", { name: /^Open pairing page$/i }),
    ).toBeDisabled();

    await picker.selectOption(secureUrl);
    await expect(
      dialog.locator("code").filter({ hasText: secureUrl }),
    ).toBeVisible();
    await expect(dialog.getByText(/is not HTTPS/i)).toHaveCount(0);
    await expect(copyLink).toBeEnabled();
  });

  test("shows a name conflict without leaving the wizard", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;

    await page.route(/\/api\/phone_camera(\/|$)/, async (route) => {
      const request = route.request();
      if (
        request.url().endsWith("/phone_camera") &&
        request.method() === "GET"
      ) {
        return route.fulfill({ json: { cameras: [] } });
      }
      if (
        request.url().endsWith("/phone_camera") &&
        request.method() === "POST"
      ) {
        return route.fulfill({
          status: 409,
          json: { message: "Camera already exists" },
        });
      }
      return route.fallback();
    });

    const dialog = await openPhoneCameraWizard(page);
    await dialog.getByPlaceholder(/front_door/i).fill("phone");
    await dialog.getByRole("button", { name: /^Continue$/i }).click();
    await dialog.getByRole("button", { name: /^Create$/i }).click();

    await expect(
      page.getByText(/Unable to create phone camera/i),
    ).toBeVisible();
    await expect(page.getByText(/Camera already exists/i)).toBeVisible();
    await expect(dialog.getByTestId("phone-camera-summary")).toContainText(
      "phone",
    );
  });

  test("re-pairs and revokes a camera from the wizard", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    let camera = summary({ online: true, last_publish_at: 1_700_000_000 });

    await page.route(/\/api\/phone_camera(\/|$)/, async (route) => {
      const request = route.request();
      const url = request.url();

      if (url.endsWith("/phone_camera") && request.method() === "GET") {
        return route.fulfill({ json: { cameras: [camera] } });
      }
      if (
        url.endsWith("/phone_camera/phone/pairing") &&
        request.method() === "POST"
      ) {
        return route.fulfill({ json: pairingResponse("654321") });
      }
      if (
        url.endsWith("/phone_camera/phone/revoke") &&
        request.method() === "POST"
      ) {
        camera = summary({
          version: 2,
          paired: false,
          online: false,
          last_publish_at: 1_700_000_000,
          never_published: false,
        });
        return route.fulfill({ json: { success: true, camera } });
      }
      return route.fallback();
    });

    const dialog = await openPhoneCameraWizard(page);
    await dialog
      .getByTestId("phone-camera-item-phone")
      .getByRole("button", { name: /^Manage$/i })
      .click();
    await expect(dialog.getByText(/^Online$/i)).toBeVisible();
    await expect(dialog.getByText(/Credential version/i)).toBeVisible();

    await dialog.getByRole("button", { name: /^Pair again$/i }).click();
    await expect(
      dialog.getByRole("heading", { name: /Pair your phone/i }),
    ).toBeVisible();
    await expect(dialog.getByText("654321", { exact: true })).toBeVisible();

    await dialog.getByRole("button", { name: /^Manage$/i }).click();
    await dialog.getByRole("button", { name: /^Revoke token$/i }).click();
    await expect(
      page.getByRole("alertdialog").getByText(/Revoke publish token/i),
    ).toBeVisible();
    await page
      .getByRole("alertdialog")
      .getByRole("button", { name: /^Confirm$/i })
      .click();

    await expect(page.getByText(/Publish token revoked/i)).toBeVisible();
    await expect(dialog.getByText(/^Not paired$/i)).toBeVisible();
  });

  test("repairs a camera with missing configuration", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;

    await page.route(/\/api\/phone_camera(\/|$)/, async (route) => {
      const request = route.request();
      const url = request.url();

      if (url.endsWith("/phone_camera") && request.method() === "GET") {
        return route.fulfill({
          json: {
            cameras: [
              summary({
                configured: false,
                paired: false,
                never_published: true,
              }),
            ],
          },
        });
      }
      if (
        url.endsWith("/phone_camera/phone/pairing") &&
        request.method() === "POST"
      ) {
        return route.fulfill({ json: pairingResponse("999999") });
      }
      return route.fallback();
    });

    const dialog = await openPhoneCameraWizard(page);
    const item = dialog.getByTestId("phone-camera-item-phone");
    await expect(item).toContainText(/Configuration missing/i);
    await expect(item).toContainText(
      /The camera or its empty stream is missing/i,
    );
    await expect(
      item.getByRole("button", { name: /^Repair and pair again$/i }),
    ).toBeVisible();

    await item.getByRole("button", { name: /^Manage$/i }).click();
    await expect(dialog.getByText(/Configuration missing/i)).toBeVisible();
    await dialog
      .getByRole("button", { name: /^Repair and pair again$/i })
      .click();

    await expect(
      dialog.getByRole("heading", { name: /Pair your phone/i }),
    ).toBeVisible();
    await expect(dialog.getByText("999999", { exact: true })).toBeVisible();
    await expect(
      page.getByText(/Phone camera configuration repaired/i),
    ).toBeVisible();
  });

  test("shows the repair failure reason and keeps the camera open", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;

    await page.route(/\/api\/phone_camera(\/|$)/, async (route) => {
      const request = route.request();
      const url = request.url();

      if (url.endsWith("/phone_camera") && request.method() === "GET") {
        return route.fulfill({
          json: {
            cameras: [
              summary({
                configured: false,
                paired: false,
                never_published: true,
              }),
            ],
          },
        });
      }
      if (
        url.endsWith("/phone_camera/phone/pairing") &&
        request.method() === "POST"
      ) {
        return route.fulfill({
          status: 409,
          json: {
            success: false,
            message: "Camera phone is already used by a non-phone camera",
            code: "phone_camera_conflict",
          },
        });
      }
      return route.fallback();
    });

    const dialog = await openPhoneCameraWizard(page);
    await dialog
      .getByTestId("phone-camera-item-phone")
      .getByRole("button", { name: /^Manage$/i })
      .click();
    await dialog
      .getByRole("button", { name: /^Repair and pair again$/i })
      .click();

    await expect(
      page.getByText(/Unable to repair the phone camera configuration/i),
    ).toBeVisible();
    await expect(
      page.getByText(/already used by a non-phone camera/i),
    ).toBeVisible();
    await expect(
      dialog.getByRole("heading", { name: /^phone$/i }),
    ).toBeVisible();
    await expect(dialog.getByText(/Configuration missing/i)).toBeVisible();
  });

  test("deletes a camera after confirmation", async ({ frigateApp }) => {
    const page = frigateApp.page;
    let cameras = [summary()];
    let deleted = false;

    await page.route(/\/api\/phone_camera(\/|$)/, async (route) => {
      const request = route.request();
      const url = request.url();

      if (url.endsWith("/phone_camera") && request.method() === "GET") {
        return route.fulfill({ json: { cameras } });
      }
      if (
        url.endsWith("/phone_camera/phone") &&
        request.method() === "DELETE"
      ) {
        deleted = true;
        cameras = [];
        return route.fulfill({ json: { success: true } });
      }
      return route.fallback();
    });

    const dialog = await openPhoneCameraWizard(page);
    await dialog
      .getByTestId("phone-camera-item-phone")
      .getByRole("button", { name: /^Manage$/i })
      .click();
    await dialog
      .getByRole("button", { name: /^Delete phone camera$/i })
      .click();
    await expect(
      page.getByRole("alertdialog").getByText(/Delete phone camera/i),
    ).toBeVisible();
    await page
      .getByRole("alertdialog")
      .getByRole("button", { name: /^Confirm$/i })
      .click();

    await expect(page.getByText(/Phone camera deleted/i)).toBeVisible();
    await expect(dialog.getByTestId("phone-camera-empty")).toContainText(
      /No phone cameras configured/i,
    );
    expect(deleted).toBe(true);
  });

  test("shows the limitations in zh-CN @medium @mobile", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await page.route(/\/api\/phone_camera$/, (route) =>
      route.fulfill({ json: { cameras: [] } }),
    );
    await page.addInitScript(() => {
      localStorage.setItem("frigate-ui-language", "zh-CN");
    });

    await page.goto("/settings?page=cameraManagement");
    await expect(
      page.getByRole("heading", { name: "管理摄像头" }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "添加手机摄像头" }),
    ).toHaveCount(0);
    await page.getByRole("button", { name: "添加新摄像头" }).click();

    const dialog = page.getByRole("dialog");
    await dialog.getByRole("radio", { name: "手机摄像头" }).click();
    await expect(dialog.getByTestId("phone-camera-picker")).toBeVisible();
    await expect(dialog.getByTestId("phone-camera-picker")).toContainText(
      "重要限制",
    );
    await expect(dialog.getByTestId("phone-camera-picker")).toContainText(
      "推流期间保持手机浏览器在前台并让屏幕常亮。",
    );
    await expect(dialog.getByTestId("phone-camera-picker")).toContainText(
      /不支持后台和 7x24/,
    );
    await expect(dialog.getByTestId("phone-camera-picker")).toContainText(
      /HTTPS/,
    );
    await expect(dialog.getByTestId("phone-camera-picker")).toContainText(
      /8555/,
    );
    await expect(dialog.getByTestId("phone-camera-picker")).toContainText(
      /H\.264/,
    );
  });
});

test.describe("Phone camera publish page @medium @mobile", () => {
  test("pairs with a code, stores the token, and clears the URL", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const bodies: unknown[] = [];
    const headers: Record<string, string>[] = [];

    await page.route(/\/api\/phone_camera\/pair$/, async (route) => {
      bodies.push(route.request().postDataJSON());
      headers.push(route.request().headers());
      return route.fulfill({
        json: {
          success: true,
          camera: "phone",
          device_token: "new-device-token",
          token_type: "Bearer",
          expires_at: PAIRING_EXPIRES,
          publish_path: "/api/go2rtc/webrtc?dst=phone",
        },
      });
    });

    await page.goto("/phone-camera.html?camera=phone&code=123456");
    await expect(page).toHaveTitle("myVision Phone Camera");
    await expect(page.locator(".header .eyebrow")).toHaveText("myVision");
    await expect(page.locator("#pair-panel")).toBeVisible();
    await expect(page.locator("#pair-code")).toHaveValue("123456");

    await page.locator("#pair-button").click();
    await expect(page.locator("#publish-panel")).toBeVisible();
    await expect(page.locator("#camera-name")).toHaveText("phone");
    await expect(page.locator("#token-state")).toContainText("Paired until");
    expect(page.url()).toBe("http://localhost:4173/phone-camera.html");
    expect(bodies).toEqual([{ camera: "phone", code: "123456" }]);
    expect(headers).toHaveLength(1);
    expect(headers[0]["x-csrf-token"]).toBe("1");

    const stored = await page.evaluate(() =>
      localStorage.getItem("frigate.phoneCamera.phone"),
    );
    expect(JSON.parse(stored ?? "{}")).toEqual({
      token: "new-device-token",
      expires_at: PAIRING_EXPIRES,
    });
  });

  test("shows a clear error for an invalid pairing code", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await page.route(/\/api\/phone_camera\/pair$/, (route) =>
      route.fulfill({ status: 401, json: { message: "invalid code" } }),
    );

    await page.goto("/phone-camera.html?camera=phone&code=999999");
    await page.locator("#pair-button").click();

    await expect(page.locator("#pair-error")).toBeVisible();
    await expect(page.locator("#pair-error")).toContainText(
      /invalid, expired, or already used/i,
    );
    await expect(page.locator("#publish-panel")).toBeHidden();
  });

  test("publishes an H.264 WHIP offer and goes live", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const requests: { token: string | undefined; body: string }[] = [];

    await installFakeCamera(page);
    await installStoredCredential(page);
    await installLoopbackAnswerer(page);

    await page.route(/\/api\/go2rtc\/webrtc\?dst=phone/, async (route) => {
      const request = route.request();
      const offer = request.postData() ?? "";
      requests.push({
        token: request.headers()["x-phone-camera-token"],
        body: offer,
      });
      const answer = await page.evaluate(
        (sdp) =>
          (
            window as unknown as {
              __phoneTestAnswer: (offer: string) => Promise<string>;
            }
          ).__phoneTestAnswer(sdp),
        offer,
      );
      return route.fulfill({
        status: 201,
        contentType: "application/sdp",
        body: answer,
      });
    });

    await page.goto("/phone-camera.html?camera=phone");
    await expect(page.locator("#publish-panel")).toBeVisible();
    await page.locator("#start-button").click();

    await expect(page.locator("#connection-badge")).toHaveText(/Live/i, {
      timeout: 15_000,
    });
    await expect(page.locator("#status-text")).toHaveText(/Publishing/i);
    expect(requests).toHaveLength(1);
    expect(requests[0].token).toBe("test-device-token");
    expect(requests[0].body).toMatch(/a=rtpmap:\d+ H264\/90000/i);
  });

  test("stops capture when the page is hidden and does not auto-resume", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;

    await installFakeCamera(page);
    await installStoredCredential(page);
    await installLoopbackAnswerer(page);
    await page.route(/\/api\/go2rtc\/webrtc\?dst=phone/, async (route) => {
      const offer = route.request().postData() ?? "";
      const answer = await page.evaluate(
        (sdp) =>
          (
            window as unknown as {
              __phoneTestAnswer: (offer: string) => Promise<string>;
            }
          ).__phoneTestAnswer(sdp),
        offer,
      );
      return route.fulfill({
        status: 201,
        contentType: "application/sdp",
        body: answer,
      });
    });

    await page.goto("/phone-camera.html?camera=phone");
    await page.locator("#start-button").click();
    await expect(page.locator("#connection-badge")).toHaveText(/Live/i, {
      timeout: 15_000,
    });

    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", {
        configurable: true,
        get: () => true,
      });
      Object.defineProperty(document, "visibilityState", {
        configurable: true,
        get: () => "hidden",
      });
      document.dispatchEvent(new Event("visibilitychange"));
    });

    await expect(page.locator("#connection-badge")).toHaveText(/Paused/i);
    await expect(page.locator("#publish-error")).toContainText(
      /will not resume automatically/i,
    );
    await expect(page.locator("#start-button")).toBeVisible();

    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", {
        configurable: true,
        get: () => false,
      });
      Object.defineProperty(document, "visibilityState", {
        configurable: true,
        get: () => "visible",
      });
      document.dispatchEvent(new Event("visibilitychange"));
    });

    await expect(page.locator("#status-text")).toHaveText(
      /Ready\. Tap Start publishing to resume\./i,
    );
    await expect(page.locator("#start-button")).toBeVisible();
    await expect(page.locator("#start-button")).toHaveText(/Start publishing/i);
  });

  test("refuses to publish on an insecure origin", async ({ frigateApp }) => {
    const page = frigateApp.page;
    await installStoredCredential(page);
    await page.addInitScript(() => {
      try {
        Object.defineProperty(window, "isSecureContext", {
          configurable: true,
          value: false,
        });
      } catch {
        // The property is read-only in some browsers; the assertion below
        // still verifies the page's HTTPS message when it can be overridden.
      }
    });

    await page.goto("/phone-camera.html?camera=phone");
    await page.locator("#start-button").click();

    await expect(page.locator("#publish-error")).toContainText(
      /must be opened over HTTPS/i,
    );
  });

  test("rejects a VP8-only offer", async ({ frigateApp }) => {
    const page = frigateApp.page;
    await installFakeCamera(page);
    await installStoredCredential(page);
    await page.addInitScript(() => {
      class FakePeerConnection {
        localDescription: { type: string; sdp: string } | null = null;
        iceGatheringState = "complete";
        connectionState = "new";

        addEventListener() {}

        addTransceiver() {
          return { setCodecPreferences() {} };
        }

        async createOffer() {
          return {
            type: "offer",
            sdp: [
              "v=0",
              "o=- 0 0 IN IP4 127.0.0.1",
              "s=-",
              "t=0 0",
              "m=video 9 UDP/TLS/RTP/SAVPF 96",
              "c=IN IP4 0.0.0.0",
              "a=rtpmap:96 VP8/90000",
              "",
            ].join("\r\n"),
          };
        }

        async setLocalDescription(description: { type: string; sdp: string }) {
          this.localDescription = description;
        }

        close() {}
      }

      (window as unknown as { RTCPeerConnection: unknown }).RTCPeerConnection =
        FakePeerConnection;
    });

    await page.goto("/phone-camera.html?camera=phone");
    await page.locator("#start-button").click();

    await expect(page.locator("#publish-error")).toContainText(
      /cannot offer H\.264/i,
    );
    await expect(page.locator("#publish-error")).toContainText(/VP8 or VP9/i);
  });

  test.describe("unreachable WHIP server", () => {
    test.use({
      expectedErrors: [
        /failed: net::ERR_CONNECTION_REFUSED.*\/api\/go2rtc\/webrtc|Failed to load resource: net::ERR_CONNECTION_REFUSED/,
      ],
    });

    test("shows port 8555 guidance when the server is unreachable", async ({
      frigateApp,
    }) => {
      const page = frigateApp.page;
      await installFakeCamera(page);
      await installStoredCredential(page);
      await page.route(/\/api\/go2rtc\/webrtc\?dst=phone/, (route) =>
        route.abort("connectionrefused"),
      );

      await page.goto("/phone-camera.html?camera=phone");
      await page.locator("#start-button").click();

      await expect(page.locator("#publish-error")).toContainText(
        /port 8555 over TCP and UDP/i,
      );
      await expect(page.locator("#connection-badge")).toHaveText(/Error/i);
    });
  });
});
