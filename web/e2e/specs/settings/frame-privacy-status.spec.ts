/**
 * Frame privacy status extras -- MEDIUM tier.
 *
 * The global page lists the output paths that never pass the transform stage
 * below the form. Per-camera status cards are not shown on either the global
 * page or the camera page.
 */

import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect, type FrigateApp } from "../../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import { configFactory } from "../../fixtures/mock-data/config";
import {
  FRAME_PRIVACY_UNTRANSFORMABLE_PATHS,
  framePrivacyStatus,
} from "../../fixtures/mock-data/frame-privacy";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

const CAMERA_URL = "/settings?page=cameraFramePrivacy&camera=front_door";
const GLOBAL_URL = "/settings?page=framePrivacy";

async function openSettings(
  app: FrigateApp,
  url: string,
  status: unknown = framePrivacyStatus(),
) {
  const { page } = app;
  const config = configFactory();

  await page.route("**/api/config/schema.json", (route) =>
    route.fulfill({ json: CONFIG_SCHEMA }),
  );
  await page.route("**/api/config", (route) => route.fulfill({ json: config }));
  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: { cameras: {}, go2rtc: { streams: {} } } }),
  );
  await page.route("**/api/frame_privacy", (route) =>
    route.fulfill({ json: status }),
  );

  await app.goto(url);
}

const statusArea = (page: Page, level: "global" | "camera") =>
  page.locator(`[data-frame-privacy-status="${level}"]`);

const UNTRANSFORMABLE_PATH_LABELS = [
  "Birdseye latest frame",
  "Preview clips",
  "Event thumbnail",
  "Review thumbnail",
  "Recording snapshot",
];

test.describe("frame privacy status area @medium", () => {
  test("the global page lists the untransformable paths without camera cards", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openSettings(frigateApp, GLOBAL_URL);

    const area = statusArea(page, "global");
    await expect(area).toBeVisible();
    await expect(area.locator("[data-camera-status]")).toHaveCount(0);
    await expect(page.locator("[data-camera-status]")).toHaveCount(0);
    await expect(area.getByRole("heading", { name: "front_door" })).toHaveCount(
      0,
    );
    await expect(
      area.getByText("Restart required", { exact: true }),
    ).toHaveCount(0);

    await expect(
      area.getByRole("heading", {
        name: "Output paths that cannot be transformed",
      }),
    ).toBeVisible();
    await expect(
      area.getByText(
        "These output paths never pass the transform stage, so selecting an output surface does not change what they send.",
      ),
    ).toBeVisible();
    for (const label of UNTRANSFORMABLE_PATH_LABELS) {
      await expect(area.getByText(label, { exact: true })).toBeVisible();
    }
    for (const entry of FRAME_PRIVACY_UNTRANSFORMABLE_PATHS) {
      await expect(area.getByText(entry.reason)).toBeVisible();
    }
  });

  test("the camera page does not show a status card", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openSettings(frigateApp, CAMERA_URL);

    await expect(statusArea(page, "camera")).toHaveCount(0);
    await expect(page.locator("[data-frame-privacy-status]")).toHaveCount(0);
    await expect(page.locator("[data-camera-status]")).toHaveCount(0);
    await expect(
      page.getByRole("heading", {
        name: "Output paths that cannot be transformed",
      }),
    ).toHaveCount(0);
  });

  test("the camera page does not show restart status for saved settings", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openSettings(frigateApp, CAMERA_URL);

    await expect(page.locator("[data-camera-status]")).toHaveCount(0);
    await expect(
      page.getByText("Restart required", { exact: true }),
    ).toHaveCount(0);
    await expect(page.locator('[data-restart-required="true"]')).toHaveCount(0);
  });
});
