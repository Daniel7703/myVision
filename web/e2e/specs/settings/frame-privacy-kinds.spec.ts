/**
 * Frame privacy transform kinds -- MEDIUM tier.
 *
 * The kind select and the parameter inputs are rendered from the runtime
 * registry reported by GET /api/frame_privacy, so only registered kinds are
 * offered and switching the kind replaces the parameters with the defaults
 * of the new kind.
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
import {
  FRAME_PRIVACY_KINDS,
  framePrivacyStatus,
} from "../../fixtures/mock-data/frame-privacy";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

type ConfigOverrides = DeepPartial<ReturnType<typeof configFactory>>;
type ConfigSetBody = Record<string, unknown>;

const CAMERA_URL = "/settings?page=cameraFramePrivacy&camera=front_door";
const GLOBAL_URL = "/settings?page=framePrivacy";
const CAMERA_SECTION_PATH = "cameras.front_door.frame_privacy";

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

/** Intercepts PUT config/set and collects the request bodies. */
async function captureConfigSet(page: Page) {
  const bodies: ConfigSetBody[] = [];

  await page.route("**/api/config/set", async (route) => {
    bodies.push(route.request().postDataJSON() as ConfigSetBody);
    await route.fulfill({ json: { success: true, require_restart: true } });
  });

  return bodies;
}

const field = (page: Page, fieldId: string) =>
  page.locator(`[data-field-id="${fieldId}"]`);

const kindSelect = (page: Page) => field(page, "kind").getByRole("combobox");

async function selectKind(page: Page, label: string) {
  await kindSelect(page).click();
  await page.getByRole("option", { name: label, exact: true }).click();
}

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
      cameras: { front_door: { frame_privacy: Record<string, unknown> } };
    }
  ).cameras.front_door.frame_privacy;

async function expectSingleRequest(bodies: ConfigSetBody[]) {
  await expect.poll(() => bodies.length, { timeout: 5_000 }).toBe(1);
  return bodies[0];
}

test.describe("frame privacy transform kinds @medium", () => {
  test("offers only the registered kinds", async ({ frigateApp }) => {
    const { page } = frigateApp;
    await openSettings(frigateApp, CAMERA_URL, {
      cameras: { front_door: { frame_privacy: { kind: "mosaic" } } },
    });

    // A kind that is not in the registry is shown as saved, but it declares no
    // parameters and cannot be picked again.
    await expect(kindSelect(page)).toHaveText("mosaic");
    await expect(page.locator('[data-field-id^="params."]')).toHaveCount(0);

    await kindSelect(page).click();

    await expect(page.getByRole("option")).toHaveText([
      "Blur",
      "Pixelize",
      "Silhouette",
      "Depth map",
    ]);
    await expect(page.getByRole("option")).toHaveCount(
      FRAME_PRIVACY_KINDS.length,
    );
    await expect(page.getByRole("option", { name: "mosaic" })).toHaveCount(0);
  });

  test("switching the kind replaces the parameters", async ({ frigateApp }) => {
    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openSettings(frigateApp, CAMERA_URL);

    await expect(field(page, "params.strength").locator("input")).toHaveValue(
      "15",
    );
    await expect(field(page, "params.block_size")).toHaveCount(0);

    await selectKind(page, "Pixelize");

    await expect(field(page, "params.strength")).toHaveCount(0);
    await expect(field(page, "params.block_size").locator("input")).toHaveValue(
      "16",
    );

    await field(page, "params.block_size").locator("input").fill("8");
    await save(page);

    const body = await expectSingleRequest(bodies);
    expect(cameraSection(body)).toEqual({
      kind: "pixelize",
      params: { block_size: 8 },
    });
    expect(body.replace_paths).toEqual([CAMERA_SECTION_PATH]);
    expect(body.requires_restart).toBe(1);
    expect(body.update_topic).toBeUndefined();
  });

  test("save all writes the kind and its parameters together", async ({
    frigateApp,
  }) => {
    // The mobile content page has no Save All control and closing it leaves the
    // settings menu, so the save-all path is only reachable on desktop.
    test.skip(frigateApp.isMobile, "Save All is not reachable on mobile");

    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openSettings(frigateApp, CAMERA_URL);

    await selectKind(page, "Silhouette");
    await expect(field(page, "params.opacity").locator("input")).toHaveValue(
      "1",
    );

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
    await expect(kindSelect(page)).toHaveText("Blur");

    await saveAll(page);

    const body = await expectSingleRequest(bodies);
    expect(cameraSection(body)).toEqual({
      kind: "silhouette",
      params: { opacity: 1 },
    });
    expect(body.replace_paths).toEqual([CAMERA_SECTION_PATH]);
    expect(body.requires_restart).toBe(1);
    expect(body.update_topic).toBeUndefined();
  });

  test("the global page writes the kind and its parameters", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openSettings(frigateApp, GLOBAL_URL);

    await selectKind(page, "Pixelize");
    await field(page, "params.block_size").locator("input").fill("8");
    await save(page);

    const body = await expectSingleRequest(bodies);
    expect(body).toEqual({
      requires_restart: 1,
      config_data: {
        frame_privacy: { kind: "pixelize", params: { block_size: 8 } },
      },
    });
  });
});
