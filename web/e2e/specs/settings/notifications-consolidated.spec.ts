/**
 * Notifications and channels settings pages -- MEDIUM tier.
 *
 * The settings menu offers an admin-only channels entry above the notifications
 * entry. The notifications page hosts the notification settings, the Web Push
 * card and the global settings; the channels page hosts the channel status
 * table and the channel configuration, without the channel kinds section or
 * the camera override badge. Both pages hide the
 * save bars of their sections, so each page has its own single page-level save
 * entry, and saving the notification settings writes the global notifications
 * section only.
 */

import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect, type FrigateApp } from "../../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import { configFactory } from "../../fixtures/mock-data/config";
import {
  viewerProfile,
  type UserProfile,
} from "../../fixtures/mock-data/profile";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

const MENU_URL = "/settings";
const PAGE_URL = "/settings?page=notifications";
const CHANNELS_URL = "/settings?page=channels";
const EMAIL = "ops@example.test";

type ConfigSetBody = Record<string, unknown>;

const CHANNEL_STATUS = {
  telegram: {
    name: "telegram",
    kind: "telegram",
    enabled: true,
    available: true,
    unavailable_reason: null,
    supported_actions: ["send_text", "send_attachment"],
    attachment_limits: { max_size_bytes: 52428800, formats: ["jpg", "png"] },
    reference_cache_size: 100,
    reference_cache_entries: 0,
    pending: 0,
    queue_size: 32,
    max_attempts: 3,
    retry_backoff_seconds: 2,
    max_backoff_seconds: 60,
    last_delivery: null,
    recent_deliveries: [],
  },
  discord: {
    name: "discord",
    kind: "discord",
    enabled: false,
    available: false,
    unavailable_reason: null,
    supported_actions: ["send_text", "send_attachment"],
    attachment_limits: { max_size_bytes: 26214400, formats: ["jpg", "png"] },
    reference_cache_size: 100,
    reference_cache_entries: 0,
    pending: 0,
    queue_size: 32,
    max_attempts: 3,
    retry_backoff_seconds: 2,
    max_backoff_seconds: 60,
    last_delivery: null,
    recent_deliveries: [],
  },
};

/**
 * Opens the notifications page. The channel endpoints are not part of the
 * default API mocker, so every test answers them itself.
 */
async function openNotifications(
  app: FrigateApp,
  options: { profile?: UserProfile; url?: string } = {},
) {
  const { page } = app;

  if (options.profile) {
    // The fixture installs the admin profile, so another role needs its own
    // answer for the profile request.
    await page.route("**/profile", (route) =>
      route.fulfill({ json: options.profile }),
    );
  }

  const config = configFactory();

  await page.route("**/api/config/schema.json", (route) =>
    route.fulfill({ json: CONFIG_SCHEMA }),
  );
  await page.route("**/api/config", (route) => route.fulfill({ json: config }));
  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: { cameras: {}, go2rtc: { streams: {} } } }),
  );
  await page.route("**/api/notification_channels/status", (route) =>
    route.fulfill({ json: CHANNEL_STATUS }),
  );
  await page.route("**/api/notification_channels/kinds", (route) =>
    route.fulfill({ json: [] }),
  );

  await app.goto(options.url ?? PAGE_URL);
}

/** Intercepts PUT config/set and collects the request bodies. */
async function captureConfigSet(page: Page) {
  const bodies: ConfigSetBody[] = [];

  await page.route("**/api/config/set", async (route) => {
    bodies.push(route.request().postDataJSON() as ConfigSetBody);
    await route.fulfill({ json: { success: true, require_restart: false } });
  });

  return bodies;
}

const channelArea = (page: Page) =>
  page.locator('[data-testid="notification-channels-area"]');

const globalSwitch = (page: Page) => page.locator("#notification-enabled");

const saveAll = (page: Page) =>
  page
    .getByRole("button", { name: "Save All" })
    .filter({ visible: true })
    .first()
    .click();

async function expectSingleRequest(bodies: ConfigSetBody[]) {
  await expect.poll(() => bodies.length, { timeout: 5_000 }).toBe(1);

  return bodies[0];
}

test.describe("notifications and channels settings pages @medium", () => {
  test("the settings menu shows channels above notifications", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp, { url: MENU_URL });

    // The old standalone "Notification channels" entry stays gone, the camera
    // group is collapsed on a fresh menu, and the new channels entry sits
    // directly above the global notifications entry.
    await expect(
      page.getByText("Notification channels", { exact: true }),
    ).toHaveCount(0);

    const channelsEntry = page
      .getByText("Channels", { exact: true })
      .filter({ visible: true });
    const notificationsEntry = page
      .getByText("Notifications", { exact: true })
      .filter({ visible: true });
    await expect(channelsEntry).toHaveCount(1);
    await expect(notificationsEntry).toHaveCount(1);

    const channelsBox = await channelsEntry.boundingBox();
    const notificationsBox = await notificationsEntry.boundingBox();
    expect(channelsBox).not.toBeNull();
    expect(notificationsBox).not.toBeNull();
    expect(channelsBox!.y).toBeLessThan(notificationsBox!.y);
  });

  test("an admin sees notification settings without channel content", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp);

    // notification settings, Web Push settings and global settings
    await expect(globalSwitch(page)).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Register This Device" }),
    ).toBeVisible();
    await expect(
      page.locator('[data-testid="notification-camera-front_door"]'),
    ).toBeVisible();

    // channel status, kinds and configuration live on the channels page now
    await expect(channelArea(page)).toHaveCount(0);
    await expect(page.getByRole("table")).toHaveCount(0);
    await expect(
      page.getByRole("heading", { name: "Channel status", exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("heading", { name: "Channel kinds", exact: true }),
    ).toHaveCount(0);
    await expect(page.locator('[data-field-id="channels"]')).toHaveCount(0);
  });

  test("an admin sees the channel area on the channels page", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp, { url: CHANNELS_URL });

    const area = channelArea(page);
    await expect(area).toBeVisible();
    await expect(
      area.getByRole("heading", { level: 4, name: "Channels", exact: true }),
    ).toBeVisible();
    await expect(
      area.getByText(
        "Review channel availability and delivery status, and manage channel instances.",
        { exact: true },
      ),
    ).toBeVisible();
    await expect(area.getByRole("table")).toBeVisible();
    await expect(
      area.getByRole("cell", { name: "telegram", exact: true }).first(),
    ).toBeVisible();
    await expect(
      area.getByRole("cell", { name: "discord", exact: true }).first(),
    ).toBeVisible();

    // The default badge variant must pair the primary background with the
    // primary foreground, otherwise the availability label is invisible.
    const availableBadge = area.getByText("Available", { exact: true });
    await expect(availableBadge).toBeVisible();
    const availableBadgeColors = await availableBadge.evaluate((element) => {
      const style = window.getComputedStyle(element);
      return {
        color: style.color,
        backgroundColor: style.backgroundColor,
      };
    });
    expect(availableBadgeColors.backgroundColor).not.toBe("rgba(0, 0, 0, 0)");
    expect(availableBadgeColors.color).not.toBe(
      availableBadgeColors.backgroundColor,
    );
    await expect(area.locator('[data-field-id="channels"]')).toHaveCount(1);
    await expect(
      page.getByRole("heading", { name: "Channel kinds", exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByLabel(/cameras? override values in this section/),
    ).toHaveCount(0);

    // The notification settings, Web Push card and global settings stay on
    // the notifications page.
    await expect(globalSwitch(page)).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Register This Device" }),
    ).toHaveCount(0);
    await expect(
      page.locator('[data-testid="notification-camera-front_door"]'),
    ).toHaveCount(0);
  });

  test("a viewer does not see the channel entry or channel area", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp, {
      profile: viewerProfile(),
      url: MENU_URL,
    });

    await expect(
      page
        .getByText("Notifications", { exact: true })
        .filter({ visible: true }),
    ).toHaveCount(1);
    await expect(
      page.getByText("Channels", { exact: true }).filter({ visible: true }),
    ).toHaveCount(0);

    await openNotifications(frigateApp, {
      profile: viewerProfile(),
      url: CHANNELS_URL,
    });

    await expect(channelArea(page)).toHaveCount(0);
    await expect(page.getByRole("table")).toHaveCount(0);
    await expect(page.getByText("telegram", { exact: true })).toHaveCount(0);
    await expect(page.getByText("discord", { exact: true })).toHaveCount(0);
    await expect(
      page.locator('[data-testid^="notification-channel-"]'),
    ).toHaveCount(0);
    await expect(page).not.toHaveURL(/page=channels/);

    // The Web Push settings stay reachable for a viewer.
    await openNotifications(frigateApp, { profile: viewerProfile() });
    await expect(
      page.getByRole("button", { name: "Register This Device" }),
    ).toBeVisible();
  });

  test("the page keeps a single save entry", async ({ frigateApp }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp);

    await globalSwitch(page).click();
    await expect(globalSwitch(page)).toBeChecked();

    // The notifications section renders no save bar of its own.
    await expect(
      page.getByRole("button", { name: "Save", exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Reset to Default" }),
    ).toHaveCount(0);

    // The page-level entry lives in the mobile settings menu, so it is only
    // reachable on desktop while the page content is open.
    test.skip(
      frigateApp.isMobile,
      "The page-level save entry is not reachable on the mobile content page",
    );

    await expect(
      page.getByRole("button", { name: "Save All" }).filter({ visible: true }),
    ).toHaveCount(1);
    await expect(
      page.getByRole("button", { name: "Undo All" }).filter({ visible: true }),
    ).toHaveCount(1);
  });

  test("saving the notification settings writes the global section only", async ({
    frigateApp,
  }) => {
    test.skip(
      frigateApp.isMobile,
      "The page-level save entry is not reachable on the mobile content page",
    );

    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openNotifications(frigateApp);

    await globalSwitch(page).click();
    await page.locator("#notification-email").fill(EMAIL);
    await saveAll(page);

    const body = await expectSingleRequest(bodies);
    const configData = body.config_data as Record<string, unknown>;

    expect(Object.keys(configData)).toEqual(["notifications"]);
    expect(configData.cameras).toBeUndefined();
    expect(configData).toEqual({
      notifications: { enabled: true, email: EMAIL },
    });
  });
});
