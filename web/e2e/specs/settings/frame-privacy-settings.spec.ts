/**
 * Frame privacy global and camera settings pages -- MEDIUM tier.
 *
 * The camera page shows the effective values (the global defaults filled in
 * for fields the camera does not set) and marks the fields the camera
 * overrides. The global page marks the cameras that override its defaults.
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

type ConfigOverrides = DeepPartial<ReturnType<typeof configFactory>>;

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

const field = (page: Page, fieldId: string) =>
  page.locator(`[data-field-id="${fieldId}"]`);

// Boolean fields render a mobile and a desktop copy of their label, so only
// the visible marker is asserted.
const fieldMarker = (page: Page, fieldId: string, text: string) =>
  field(page, fieldId)
    .getByText(text, { exact: true })
    .filter({ visible: true });

// Both menus render a multi-item group as a collapsible whose trigger is the
// group label; the group container is the trigger's grandparent.
const menuGroup = (page: Page, groupLabel: string) =>
  page.getByRole("button", { name: groupLabel }).locator("xpath=../..");

async function expectMenuEntry(page: Page, groupLabel: string) {
  const entry = menuGroup(page, groupLabel).getByText("Frame privacy", {
    exact: true,
  });

  if (!(await entry.isVisible().catch(() => false))) {
    await page.getByRole("button", { name: groupLabel }).click();
  }

  await expect(entry).toHaveCount(1);
  await expect(entry).toBeVisible();
}

test.describe("frame privacy settings pages @medium", () => {
  test("both pages are listed in their settings menu group", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openSettings(frigateApp, "/settings");

    await expectMenuEntry(page, "Global configuration");
    await expectMenuEntry(page, "Camera configuration");
  });

  test("camera page shows effective values and marks camera overrides", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openSettings(
      frigateApp,
      "/settings?page=cameraFramePrivacy&camera=front_door",
      {
        cameras: {
          front_door: { frame_privacy: { enabled: true, max_fps: 5 } },
        },
      },
    );

    // Effective values: the camera's own values plus the global defaults.
    await expect(field(page, "enabled").getByRole("switch")).toBeChecked();
    await expect(field(page, "max_fps").locator("input")).toHaveValue("5");
    await expect(field(page, "kind").getByRole("combobox")).toHaveText("Blur");

    // Fields the camera overrides are marked and can be restored.
    await expect(field(page, "enabled")).toHaveAttribute(
      "data-field-override",
      "overridden",
    );
    await expect(field(page, "max_fps")).toHaveAttribute(
      "data-field-override",
      "overridden",
    );
    await expect(
      fieldMarker(page, "enabled", "Overrides global"),
    ).toBeVisible();
    await expect(
      fieldMarker(page, "max_fps", "Overrides global"),
    ).toBeVisible();
    await expect(
      field(page, "enabled").getByRole("button", { name: "Restore global" }),
    ).toBeVisible();

    // Every other field follows the global default.
    await expect(field(page, "kind")).toHaveAttribute(
      "data-field-override",
      "inherited",
    );
    await expect(field(page, "extend_to_recording")).toHaveAttribute(
      "data-field-override",
      "inherited",
    );
    await expect(fieldMarker(page, "kind", "Follows global")).toBeVisible();
    await expect(
      field(page, "kind").getByRole("button", { name: "Restore global" }),
    ).toHaveCount(0);

    // Object fields carry no marker, and their nested fields follow the
    // global default too.
    for (const objectFieldId of ["params", "surfaces", "regions"]) {
      await expect(field(page, objectFieldId)).not.toHaveAttribute(
        "data-field-override",
      );
    }
    await field(page, "regions").getByText("Regions", { exact: true }).click();
    await expect(field(page, "regions.mode")).toHaveAttribute(
      "data-field-override",
      "inherited",
    );

    await expect(
      page.getByText("Overridden (Global)").filter({ visible: true }),
    ).toBeVisible();
  });

  test("a camera without overrides follows the global defaults", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openSettings(
      frigateApp,
      "/settings?page=cameraFramePrivacy&camera=backyard",
    );

    await expect(
      page.locator('[data-field-override="overridden"]'),
    ).toHaveCount(0);
    await expect(fieldMarker(page, "enabled", "Follows global")).toBeVisible();
    await expect(fieldMarker(page, "max_fps", "Follows global")).toBeVisible();
    await expect(page.getByText("Overridden (Global)")).toHaveCount(0);
  });

  test("restoring a single field returns it to the global default", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openSettings(
      frigateApp,
      "/settings?page=cameraFramePrivacy&camera=front_door",
      { cameras: { front_door: { frame_privacy: { enabled: true } } } },
    );

    const enabled = field(page, "enabled");
    await expect(enabled).toHaveAttribute("data-field-override", "overridden");

    await enabled.getByRole("button", { name: "Restore global" }).click();

    await expect(enabled).toHaveAttribute("data-field-override", "inherited");
    await expect(enabled.getByRole("switch")).not.toBeChecked();
    await expect(fieldMarker(page, "enabled", "Follows global")).toBeVisible();
  });

  test("global page marks the cameras that override its defaults", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openSettings(frigateApp, "/settings?page=framePrivacy", {
      cameras: { front_door: { frame_privacy: { enabled: true } } },
    });

    const badge = page
      .getByText("Overridden in 1 camera")
      .filter({ visible: true });
    await expect(badge).toBeVisible();
    await badge.click();

    const popover = page.getByRole("dialog");
    await expect(
      popover.getByText(
        "This global section has fields that are overridden in 1 camera.",
      ),
    ).toBeVisible();
    await expect(
      popover.getByRole("link", { name: "Front Door" }),
    ).toBeVisible();

    // The global page itself carries no per-field override markers.
    await expect(page.locator("[data-field-override]")).toHaveCount(0);
  });
});
