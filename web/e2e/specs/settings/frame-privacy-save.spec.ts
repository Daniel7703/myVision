/**
 * Frame privacy save requests -- MEDIUM tier.
 *
 * A camera save writes only the fields that differ from the global effective
 * value and replaces the whole camera section, so a field restored to the
 * global default keeps following it. Restoring every field deletes the camera
 * section. No request carries an update topic and every save asks for a
 * restart.
 */

import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect, type FrigateApp } from "../../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import {
  configFactory,
  type DeepPartial,
} from "../../fixtures/mock-data/config";
import { framePrivacyStatus } from "../../fixtures/mock-data/frame-privacy";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

const CAMERA_URL = "/settings?page=cameraFramePrivacy&camera=front_door";
const GLOBAL_URL = "/settings?page=framePrivacy";
const CAMERA_SECTION_PATH = "cameras.front_door.frame_privacy";

type ConfigOverrides = DeepPartial<ReturnType<typeof configFactory>>;
type ConfigSetBody = Record<string, unknown>;

async function openSettings(
  app: FrigateApp,
  url: string,
  overrides: ConfigOverrides = {},
) {
  const { page } = app;
  const config = configFactory(overrides);

  await page.route("**/api/config/schema.json", (route) =>
    route.fulfill({ json: CONFIG_SCHEMA }),
  );
  await page.route("**/api/config", (route) => route.fulfill({ json: config }));
  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: { cameras: {}, go2rtc: { streams: {} } } }),
  );
  await page.route("**/api/frame_privacy", (route) =>
    route.fulfill({ json: framePrivacyStatus() }),
  );

  await app.goto(url);
}

/**
 * Intercepts PUT config/set and collects the request bodies. An optional
 * response makes every save fail with the given status and body.
 */
async function captureConfigSet(
  page: Page,
  response?: { status: number; body: unknown },
) {
  const bodies: ConfigSetBody[] = [];

  await page.route("**/api/config/set", async (route) => {
    bodies.push(route.request().postDataJSON() as ConfigSetBody);

    if (response) {
      await route.fulfill({ status: response.status, json: response.body });
      return;
    }

    await route.fulfill({ json: { success: true, require_restart: true } });
  });

  return bodies;
}

const field = (page: Page, fieldId: string) =>
  page.locator(`[data-field-id="${fieldId}"]`);

// Object fields are collapsible cards whose title expands the nested fields.
const expandObjectField = (page: Page, fieldId: string, title: string) =>
  field(page, fieldId)
    .getByText(title, { exact: true })
    .filter({ visible: true })
    .click();

const save = (page: Page) =>
  page
    .getByRole("button", { name: "Save", exact: true })
    .filter({ visible: true })
    .first()
    .click();

const saveAll = (page: Page) =>
  page
    .getByRole("button", { name: "Save All" })
    .filter({ visible: true })
    .first()
    .click();

const cameraSection = (body: ConfigSetBody) =>
  (
    body.config_data as {
      cameras: { front_door: { frame_privacy: unknown } };
    }
  ).cameras.front_door.frame_privacy;

async function expectSingleRequest(bodies: ConfigSetBody[]) {
  await expect.poll(() => bodies.length, { timeout: 5_000 }).toBe(1);

  return bodies[0];
}

test.describe("frame privacy save requests @medium", () => {
  test("changing one field writes only that field and replaces the section", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openSettings(frigateApp, CAMERA_URL);

    const enabled = field(page, "enabled").getByRole("switch");
    await expect(enabled).not.toBeChecked();
    await enabled.click();
    await save(page);

    const body = await expectSingleRequest(bodies);
    expect(body.requires_restart).toBe(1);
    expect(body.update_topic).toBeUndefined();
    expect(body.replace_paths).toEqual([CAMERA_SECTION_PATH]);
    expect(body.config_data).toEqual({
      cameras: { front_door: { frame_privacy: { enabled: true } } },
    });
  });

  test("changing one surface writes the complete surfaces object", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openSettings(frigateApp, CAMERA_URL);

    await expandObjectField(page, "surfaces", "Output surfaces");
    const share = field(page, "surfaces.share").getByRole("switch");
    await expect(share).toBeChecked();
    await share.click();
    await save(page);

    const body = await expectSingleRequest(bodies);
    expect(body.requires_restart).toBe(1);
    expect(body.update_topic).toBeUndefined();
    expect(body.replace_paths).toEqual([CAMERA_SECTION_PATH]);
    expect(cameraSection(body)).toEqual({
      surfaces: {
        preview: true,
        export: true,
        share: false,
        vision_model_input: true,
      },
    });
  });

  test("a field restored to the global default is not written", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openSettings(frigateApp, CAMERA_URL, {
      cameras: {
        front_door: { frame_privacy: { enabled: true, max_fps: 20 } },
      },
    });

    const maxFps = field(page, "max_fps");
    await expect(maxFps).toHaveAttribute("data-field-override", "overridden");
    await maxFps.getByRole("button", { name: "Restore global" }).click();
    await expect(maxFps).toHaveAttribute("data-field-override", "inherited");
    await expect(maxFps.locator("input")).toHaveValue("10");
    await save(page);

    const body = await expectSingleRequest(bodies);
    expect(body.requires_restart).toBe(1);
    expect(body.update_topic).toBeUndefined();
    expect(body.replace_paths).toEqual([CAMERA_SECTION_PATH]);
    expect(cameraSection(body)).toEqual({ enabled: true });
  });

  test("restoring every field deletes the camera section", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openSettings(frigateApp, CAMERA_URL, {
      cameras: { front_door: { frame_privacy: { enabled: true } } },
    });

    const enabled = field(page, "enabled");
    await expect(enabled).toHaveAttribute("data-field-override", "overridden");
    await enabled.getByRole("button", { name: "Restore global" }).click();
    await expect(enabled).toHaveAttribute("data-field-override", "inherited");
    await save(page);

    const body = await expectSingleRequest(bodies);
    expect(body.requires_restart).toBe(1);
    expect(body.update_topic).toBeUndefined();
    expect(body.replace_paths).toBeUndefined();
    expect(body.config_data).toEqual({
      cameras: { front_door: { frame_privacy: "" } },
    });
  });

  test("save all sends the same request as the section save", async ({
    frigateApp,
  }) => {
    // The mobile content page has no Save All control and closing it leaves the
    // settings menu, so the save-all path is only reachable on desktop.
    test.skip(frigateApp.isMobile, "Save All is not reachable on mobile");

    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openSettings(frigateApp, CAMERA_URL);

    await field(page, "enabled").getByRole("switch").click();

    // Save All only shows while a pending change belongs to another page, so
    // open the global page before saving everything.
    const globalGroup = page
      .getByRole("button", { name: "Global configuration" })
      .locator("xpath=../..");
    const globalEntry = globalGroup
      .getByText("Frame privacy", { exact: true })
      .filter({ visible: true })
      .first();

    if (!(await globalEntry.isVisible())) {
      await page.getByRole("button", { name: "Global configuration" }).click();
    }

    await globalEntry.click();
    await expect(field(page, "enabled").getByRole("switch")).not.toBeChecked();

    await saveAll(page);

    const body = await expectSingleRequest(bodies);
    expect(body).toEqual({
      requires_restart: 1,
      config_data: {
        cameras: { front_door: { frame_privacy: { enabled: true } } },
      },
      replace_paths: [CAMERA_SECTION_PATH],
    });
  });

  test("the global page writes only the changed field", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openSettings(frigateApp, GLOBAL_URL);

    await field(page, "enabled").getByRole("switch").click();
    await save(page);

    const body = await expectSingleRequest(bodies);
    expect(body).toEqual({
      requires_restart: 1,
      config_data: { frame_privacy: { enabled: true } },
    });
  });
});

test.describe("frame privacy rejected saves @medium", () => {
  // The browser echoes the mocked 400 as a console error.
  test.use({
    expectedErrors: [
      /Failed to load resource: the server responded with a status of 400/,
    ],
  });

  test("a rejected value shows the reason and writes nothing else", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    const message =
      "frame_privacy for camera 'front_door': params.strength must be between 1 and 100 (got 150)";
    const bodies = await captureConfigSet(page, {
      status: 400,
      body: { success: false, message },
    });
    await openSettings(frigateApp, CAMERA_URL);

    await field(page, "params.strength").locator("input").fill("150");
    await save(page);

    const body = await expectSingleRequest(bodies);
    expect(cameraSection(body)).toEqual({ params: { strength: 150 } });

    // The reason is shown and the change stays unsaved.
    await expect(page.getByText(message).first()).toBeVisible();
    await expect(
      page
        .getByText("You have unsaved changes")
        .filter({ visible: true })
        .first(),
    ).toBeVisible();

    // No partial write follows the rejected request.
    await page.waitForTimeout(500);
    expect(bodies).toHaveLength(1);
  });
});
