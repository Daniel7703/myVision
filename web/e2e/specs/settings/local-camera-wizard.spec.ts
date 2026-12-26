/**
 * Add-camera wizard for local cameras -- MEDIUM tier.
 *
 * Covers server capture devices and browser cameras. The backend endpoints are
 * mocked so the tests never depend on a real /dev/video* device or camera
 * permission. The device flow probes a device, reviews the final summary, and
 * creates the camera; the browser flow creates the camera and shows the
 * publisher with the returned token.
 */

import { test, expect } from "../../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import type {
  LocalCameraDevice,
  LocalCameraStatus,
} from "../../../src/types/cameraWizard";

const SETTINGS_URL = "/settings?page=cameraManagement";

const DEVICE: LocalCameraDevice = {
  path: "/dev/video0",
  name: "USB Camera",
  available: true,
  readable: true,
  capture: true,
  width: 1280,
  height: 720,
  fps: 30,
  pixel_format: "YUYV",
  codec: "rawvideo",
  formats: ["YUYV"],
};

type CreateCall = {
  name?: string;
  kind?: string;
  device?: string;
};

async function installRoutes(
  page: Page,
  options: {
    devices?: LocalCameraDevice[];
    sysfsAvailable?: boolean;
    probe?: Record<string, unknown>;
    createResponse?: Record<string, unknown>;
    statuses?: LocalCameraStatus[];
    onCreate?: (body: CreateCall) => void;
  } = {},
) {
  const devices = options.devices ?? [DEVICE];

  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: {} }),
  );
  await page.route("**/api/local_cameras/devices**", (route) =>
    route.fulfill({
      json: {
        devices,
        sysfs_available: options.sysfsAvailable ?? true,
      },
    }),
  );
  await page.route("**/api/local_cameras/probe", (route) =>
    route.fulfill({
      json: options.probe ?? { success: true, device: DEVICE },
    }),
  );
  await page.route("**/api/local_cameras/cameras", (route) => {
    if (route.request().method() === "POST") {
      options.onCreate?.(route.request().postDataJSON() as CreateCall);
      return route.fulfill({
        json:
          options.createResponse ??
          ({
            success: true,
            camera: {
              ...DEVICE,
              camera: "local_demo",
              kind: "device",
              version: 1,
              configured: true,
              stream_configured: true,
              online: true,
              device_available: true,
              last_publish_at: 0,
              never_published: true,
              error: null,
            },
          } as Record<string, unknown>),
      });
    }

    return route.fulfill({ json: { cameras: options.statuses ?? [] } });
  });
}

async function openWizard(page: Page) {
  await page.getByRole("button", { name: /Add New Camera/i }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await dialog.getByPlaceholder(/front_door/i).fill("local_demo");
  return dialog;
}

test.describe("Camera wizard local camera @medium @mobile", () => {
  test.beforeEach(async ({ frigateApp }) => {
    await frigateApp.goto(SETTINGS_URL);
    await expect(
      frigateApp.page.getByRole("heading", { name: /Manage Cameras/i }),
    ).toBeVisible();
  });

  test("creates a camera from a server capture device", async ({
    frigateApp,
  }) => {
    const createBodies: CreateCall[] = [];
    await installRoutes(frigateApp.page, {
      onCreate: (body) => createBodies.push(body),
    });

    const dialog = await openWizard(frigateApp.page);
    await dialog.getByRole("radio", { name: /^Local device$/i }).click();
    await dialog.getByRole("radio", { name: /Server device/i }).click();
    await expect(dialog.getByTestId("local-camera-device-panel")).toBeVisible();

    await dialog.getByTestId("local-camera-device-select").click();
    await frigateApp.page
      .getByRole("option", { name: "USB Camera (1280x720) - /dev/video0" })
      .click();

    const details = dialog.getByTestId("local-camera-device-details");
    await expect(details).toContainText("USB Camera");
    await expect(details).toContainText("/dev/video0");
    await expect(details).toContainText("1280x720 · 30 fps · YUYV");

    await dialog.getByRole("button", { name: /^Continue$/i }).click();

    const summary = dialog.getByTestId("local-device-summary");
    await expect(summary).toBeVisible();
    await expect(summary).toContainText("Local camera");
    await expect(summary).toContainText("local_demo");
    await expect(summary).toContainText("Device: /dev/video0");
    await expect(summary).toContainText("Detect resolution: 1280x720");
    await expect(summary).toContainText("Restart myVision");

    await dialog.getByRole("button", { name: /Save New Camera/i }).click();

    await expect.poll(() => createBodies.length).toBe(1);
    expect(createBodies[0]).toMatchObject({
      name: "local_demo",
      kind: "device",
      device: "/dev/video0",
    });
    await expect(frigateApp.page.getByText(/created/i)).toBeVisible();
    await expect(frigateApp.page.getByRole("dialog")).toBeHidden();
  });

  test("shows guidance when no capture device exists", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, { devices: [] });

    const dialog = await openWizard(frigateApp.page);
    await dialog.getByRole("radio", { name: /^Local device$/i }).click();

    await expect(dialog.getByTestId("local-camera-device-panel")).toContainText(
      "No video capture devices found.",
    );
    await expect(
      dialog.getByRole("button", { name: /^Continue$/i }),
    ).toBeDisabled();
  });

  test("shows an unavailable device and keeps it disabled", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, {
      devices: [
        {
          ...DEVICE,
          available: false,
          readable: false,
          capture: false,
          error: "Device is busy",
        },
      ],
    });

    const dialog = await openWizard(frigateApp.page);
    await dialog.getByRole("radio", { name: /^Local device$/i }).click();

    const panel = dialog.getByTestId("local-camera-device-panel");
    await expect(panel).toContainText("/dev/video0: Device is busy");
    await dialog.getByTestId("local-camera-device-select").click();
    await expect(
      frigateApp.page.getByRole("option", {
        name: "/dev/video0 (1280x720) - Unavailable",
      }),
    ).toBeDisabled();
  });

  test("shows a probe error and does not render device details", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, {
      probe: {
        success: false,
        code: "probe_failed",
        message: "The device is already in use.",
      },
    });

    const dialog = await openWizard(frigateApp.page);
    await dialog.getByRole("radio", { name: /^Local device$/i }).click();
    await dialog.getByTestId("local-camera-device-select").click();
    await frigateApp.page
      .getByRole("option", { name: "USB Camera (1280x720) - /dev/video0" })
      .click();

    await expect(dialog.getByRole("alert")).toContainText(
      "The device is already in use.",
    );
    await expect(dialog.getByTestId("local-camera-device-details")).toHaveCount(
      0,
    );
  });

  test("creates a browser camera and shows the publisher", async ({
    frigateApp,
  }) => {
    const createBodies: CreateCall[] = [];
    await installRoutes(frigateApp.page, {
      onCreate: (body) => createBodies.push(body),
      createResponse: {
        success: true,
        camera: {
          camera: "local_demo",
          kind: "browser",
          version: 1,
          configured: true,
          stream_configured: true,
          online: false,
          device_available: null,
          last_publish_at: 0,
          never_published: true,
          error: null,
        },
        device_token: "publish-token",
        token_type: "Bearer",
        expires_at: Math.floor(Date.now() / 1000) + 600,
        publish_path: "/api/local_cameras/cameras/local_demo/whip",
      },
    });

    const dialog = await openWizard(frigateApp.page);
    await dialog.getByRole("radio", { name: /^Local device$/i }).click();
    await dialog.getByRole("radio", { name: /This browser/i }).click();

    await expect(dialog.getByTestId("browser-camera-panel")).toBeVisible();
    await dialog.getByRole("button", { name: /^Continue$/i }).click();

    const summary = dialog.getByTestId("local-device-summary");
    await expect(summary).toContainText("Browser camera");
    await expect(summary).toContainText(
      "This camera publishes from the browser tab that created it.",
    );
    await expect(summary).toContainText(
      "Publishing stops when the browser tab is hidden or closed.",
    );

    await dialog.getByRole("button", { name: /Save New Camera/i }).click();

    await expect.poll(() => createBodies.length).toBe(1);
    expect(createBodies[0]).toMatchObject({
      name: "local_demo",
      kind: "browser",
    });
    expect(createBodies[0].device).toBeUndefined();
    await expect(
      frigateApp.page.getByTestId("browser-publish-view"),
    ).toBeVisible();
    await expect(
      frigateApp.page.getByTestId("browser-camera-publisher"),
    ).toBeVisible();
  });

  test("shows local camera status in Camera Management", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, {
      statuses: [
        {
          camera: "front_door",
          kind: "device",
          device: "/dev/video0",
          version: 1,
          configured: true,
          stream_configured: true,
          online: true,
          device_available: true,
          last_publish_at: 0,
          never_published: true,
          error: null,
        },
      ],
    });

    await frigateApp.goto(SETTINGS_URL);
    await expect(
      frigateApp.page.getByRole("heading", { name: /Manage Cameras/i }),
    ).toBeVisible();

    const status = frigateApp.page.getByTestId(
      "local-camera-status-front_door",
    );
    await expect(status).toBeVisible();
    await expect(status).toContainText("Device");
    await expect(status).toContainText("Online");
    await expect(status).toContainText("/dev/video0");
    await expect(status).toContainText("Never published");
  });

  test("keeps the wizard open when creation fails", async ({ frigateApp }) => {
    await installRoutes(frigateApp.page, {
      createResponse: {
        success: false,
        camera: { error: "A camera with this name already exists." },
      },
    });

    const dialog = await openWizard(frigateApp.page);
    await dialog.getByRole("radio", { name: /^Local device$/i }).click();
    await dialog.getByTestId("local-camera-device-select").click();
    await frigateApp.page
      .getByRole("option", { name: "USB Camera (1280x720) - /dev/video0" })
      .click();
    await dialog.getByRole("button", { name: /^Continue$/i }).click();
    await dialog.getByRole("button", { name: /Save New Camera/i }).click();

    await expect(
      frigateApp.page.getByText("A camera with this name already exists."),
    ).toBeVisible();
    await expect(dialog).toBeVisible();
  });

  test("shows a device conflict when the device is already in use", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, {
      createResponse: {
        success: false,
        camera: {
          error: "This device is already used by another local camera.",
        },
      },
    });

    const dialog = await openWizard(frigateApp.page);
    await dialog.getByRole("radio", { name: /^Local device$/i }).click();
    await dialog.getByTestId("local-camera-device-select").click();
    await frigateApp.page
      .getByRole("option", { name: "USB Camera (1280x720) - /dev/video0" })
      .click();
    await dialog.getByRole("button", { name: /^Continue$/i }).click();
    await dialog.getByRole("button", { name: /Save New Camera/i }).click();

    await expect(
      frigateApp.page.getByText(
        "This device is already used by another local camera.",
      ),
    ).toBeVisible();
    await expect(dialog).toBeVisible();
  });
});
