/**
 * Per-camera notification channel selection -- MEDIUM tier.
 *
 * The global settings card of the notifications page offers a channel column
 * per camera. Each camera has a pill-shaped selector whose popover holds the
 * options. An unset selection shows every selectable channel as selected, a
 * disabled or unavailable channel cannot be newly selected and shows why, and a
 * saved selection that holds such a channel keeps it and marks it. A save
 * writes the complete camera section of the changed cameras only, without the
 * server-computed `enabled_in_config`, and the generic form never renders the
 * `channels` field.
 */

import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect, type FrigateApp } from "../../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import { configFactory } from "../../fixtures/mock-data/config";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

const PAGE_URL = "/settings?page=notifications";
const CAMERA_URL = "/settings?page=cameraNotifications&camera=front_door";

type ConfigSetBody = Record<string, unknown>;
type CameraNotifications = Record<string, unknown>;

/** The channel field of the backend model, which the fixture schema predates. */
const CHANNELS_FIELD = {
  anyOf: [{ items: { type: "string" }, type: "array" }, { type: "null" }],
  default: null,
  description:
    "Channels this camera sends its notifications to. Unset means every enabled channel.",
  title: "Channel instances",
};

const SCHEMA_WITH_CHANNELS = {
  ...CONFIG_SCHEMA,
  $defs: {
    ...CONFIG_SCHEMA.$defs,
    NotificationConfig: {
      ...CONFIG_SCHEMA.$defs.NotificationConfig,
      properties: {
        ...CONFIG_SCHEMA.$defs.NotificationConfig.properties,
        channels: CHANNELS_FIELD,
      },
    },
  },
};

const CHANNEL_BASE = {
  supported_actions: ["send_text"],
  attachment_limits: { max_size_bytes: 10485760, formats: ["jpg"] },
  reference_cache_size: 100,
  reference_cache_entries: 0,
  pending: 0,
  queue_size: 32,
  max_attempts: 3,
  retry_backoff_seconds: 2,
  max_backoff_seconds: 60,
  last_delivery: null,
  recent_deliveries: [],
};

const CHANNEL_STATUS = {
  discord: {
    ...CHANNEL_BASE,
    name: "discord",
    kind: "discord",
    enabled: false,
    available: false,
    unavailable_reason: null,
  },
  slack: {
    ...CHANNEL_BASE,
    name: "slack",
    kind: "slack",
    enabled: true,
    available: false,
    unavailable_reason: "The channel kind is missing a runtime component.",
  },
  telegram: {
    ...CHANNEL_BASE,
    name: "telegram",
    kind: "telegram",
    enabled: true,
    available: true,
    unavailable_reason: null,
  },
};

/** Config whose camera notifications sections carry the given extra fields. */
function configWithNotifications(
  overrides: Record<string, CameraNotifications>,
) {
  const config = configFactory();
  const cameras = config.cameras as unknown as Record<
    string,
    { notifications?: CameraNotifications }
  >;

  for (const [camera, notifications] of Object.entries(overrides)) {
    cameras[camera] = {
      ...cameras[camera],
      notifications: { ...cameras[camera]?.notifications, ...notifications },
    };
  }

  return config;
}

async function openNotifications(
  app: FrigateApp,
  options: {
    url?: string;
    notifications?: Record<string, CameraNotifications>;
  } = {},
) {
  const { page } = app;
  const config = configWithNotifications(options.notifications ?? {});

  await page.route("**/api/config/schema.json", (route) =>
    route.fulfill({ json: SCHEMA_WITH_CHANNELS }),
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

const channelSelector = (page: Page, camera: string) =>
  page.locator(`[data-testid="notification-channel-selector-${camera}"]`);

const channelBox = (page: Page, camera: string, name: string) =>
  page.locator(`[data-testid="notification-channel-${camera}-${name}"]`);

async function openChannelSelector(page: Page, camera: string) {
  await channelSelector(page, camera).click();
  await expect(channelBox(page, camera, "web_push")).toBeVisible();
}

const channelState = (page: Page, camera: string, name: string) =>
  page.locator(`[data-testid="notification-channel-state-${camera}-${name}"]`);

const channelReason = (page: Page, camera: string, name: string) =>
  page.locator(`[data-testid="notification-channel-reason-${camera}-${name}"]`);

const channelKept = (page: Page, camera: string, name: string) =>
  page.locator(`[data-testid="notification-channel-kept-${camera}-${name}"]`);

const selectAllBox = (page: Page, camera: string) =>
  page.locator(`[data-testid="notification-channel-select-all-${camera}"]`);

const channelArea = (page: Page) =>
  page.locator('[data-testid="notification-channels-area"]');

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

const cameraSections = (body: ConfigSetBody) =>
  (
    body.config_data as {
      cameras: Record<string, { notifications: Record<string, unknown> }>;
    }
  ).cameras;

test.describe("notification channel selection @medium", () => {
  test("an unset selection shows every selectable channel", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp);

    await expect(channelSelector(page, "front_door")).toContainText(
      "All channels",
    );
    await openChannelSelector(page, "front_door");

    await expect(channelBox(page, "front_door", "web_push")).toBeChecked();
    await expect(channelBox(page, "front_door", "telegram")).toBeChecked();
    await expect(channelBox(page, "front_door", "discord")).not.toBeChecked();
    await expect(channelBox(page, "front_door", "slack")).not.toBeChecked();
    await expect(selectAllBox(page, "front_door")).toBeChecked();
  });

  test("a multi-select save writes the selection of that camera", async ({
    frigateApp,
  }) => {
    test.skip(
      frigateApp.isMobile,
      "The page-level save entry is not reachable on the mobile content page",
    );

    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openNotifications(frigateApp);
    await openChannelSelector(page, "front_door");

    await channelBox(page, "front_door", "telegram").click();
    await expect(channelBox(page, "front_door", "telegram")).not.toBeChecked();
    await expect(channelBox(page, "front_door", "web_push")).toBeChecked();
    await expect(selectAllBox(page, "front_door")).not.toBeChecked();
    await expect(channelSelector(page, "front_door")).toContainText("Web Push");

    await saveAll(page);

    const body = await expectSingleRequest(bodies);
    expect(body.requires_restart).toBe(0);
    expect(body.update_topic).toBe("config/cameras/front_door/notifications");
    expect(body.config_data).toEqual({
      cameras: { front_door: { notifications: { channels: ["web_push"] } } },
    });
    // The server-computed field must never reach the config.
    expect(JSON.stringify(body)).not.toContain("enabled_in_config");
  });

  test("consecutive toggles keep the pending selection", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp);
    await openChannelSelector(page, "front_door");

    await channelBox(page, "front_door", "telegram").click();
    await expect(channelBox(page, "front_door", "telegram")).not.toBeChecked();
    await expect(selectAllBox(page, "front_door")).not.toBeChecked();

    // A second toggle has to build on the pending selection. Dropping it would
    // silently put the camera back on every channel.
    await channelBox(page, "front_door", "web_push").click();
    await expect(channelBox(page, "front_door", "web_push")).not.toBeChecked();
    await expect(channelBox(page, "front_door", "telegram")).not.toBeChecked();
    await expect(selectAllBox(page, "front_door")).not.toBeChecked();

    await channelBox(page, "front_door", "telegram").click();
    await expect(channelBox(page, "front_door", "telegram")).toBeChecked();
    await expect(channelBox(page, "front_door", "web_push")).not.toBeChecked();
  });

  test("a save after two toggles writes the empty selection", async ({
    frigateApp,
  }) => {
    test.skip(
      frigateApp.isMobile,
      "The page-level save entry is not reachable on the mobile content page",
    );

    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openNotifications(frigateApp);
    await openChannelSelector(page, "front_door");

    await channelBox(page, "front_door", "telegram").click();
    await channelBox(page, "front_door", "web_push").click();
    await expect(selectAllBox(page, "front_door")).not.toBeChecked();
    await expect(channelSelector(page, "front_door")).toContainText(
      "No channels selected",
    );

    await saveAll(page);

    const body = await expectSingleRequest(bodies);
    expect(body.requires_restart).toBe(0);
    expect(body.update_topic).toBe("config/cameras/front_door/notifications");
    expect(body.config_data).toEqual({
      cameras: { front_door: { notifications: { channels: [] } } },
    });
    expect(JSON.stringify(body)).not.toContain("enabled_in_config");
  });

  test("a disabled or unavailable channel cannot be selected", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp);
    await openChannelSelector(page, "front_door");

    const discord = channelBox(page, "front_door", "discord");
    const slack = channelBox(page, "front_door", "slack");

    // A disabled channel is not selectable and says why. Its reason is a
    // translation, so only the presence of a reason is asserted.
    await expect(discord).toBeDisabled();
    await expect(discord).not.toBeChecked();
    await expect(channelState(page, "front_door", "discord")).toBeVisible();
    await expect(channelReason(page, "front_door", "discord")).toBeVisible();
    await expect(channelReason(page, "front_door", "discord")).toHaveText(/\S/);

    // An unavailable channel shows the reason the backend reports.
    await expect(slack).toBeDisabled();
    await expect(slack).not.toBeChecked();
    await expect(channelState(page, "front_door", "slack")).toBeVisible();
    await expect(channelReason(page, "front_door", "slack")).toContainText(
      "The channel kind is missing a runtime component.",
    );

    // A click on a channel that cannot be selected changes nothing.
    await discord.click({ force: true });
    await slack.click({ force: true });
    await expect(discord).not.toBeChecked();
    await expect(slack).not.toBeChecked();
    await expect(selectAllBox(page, "front_door")).toBeChecked();

    if (!frigateApp.isMobile) {
      await expect(page.getByRole("button", { name: "Save All" })).toHaveCount(
        0,
      );
    }
  });

  test("a saved selection of a disabled channel is kept and marked", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp, {
      notifications: { front_door: { channels: ["web_push", "discord"] } },
    });
    await expect(channelSelector(page, "front_door")).toContainText("Web Push");
    await expect(channelSelector(page, "front_door")).toContainText(/discord/i);
    await openChannelSelector(page, "front_door");

    const discord = channelBox(page, "front_door", "discord");

    // The saved channel stays in the selection, is marked with its state and
    // says that it comes from the saved selection.
    await expect(discord).toBeChecked();
    await expect(discord).toBeDisabled();
    await expect(channelState(page, "front_door", "discord")).toBeVisible();
    await expect(channelKept(page, "front_door", "discord")).toBeVisible();
    await expect(channelReason(page, "front_door", "discord")).toHaveText(/\S/);

    // The rest of the saved selection is still editable.
    await expect(channelBox(page, "front_door", "web_push")).toBeChecked();
    await expect(channelBox(page, "front_door", "telegram")).not.toBeChecked();
  });

  test("a save keeps a saved disabled channel in the selection", async ({
    frigateApp,
  }) => {
    test.skip(
      frigateApp.isMobile,
      "The page-level save entry is not reachable on the mobile content page",
    );

    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openNotifications(frigateApp, {
      notifications: { front_door: { channels: ["web_push", "discord"] } },
    });
    await openChannelSelector(page, "front_door");

    await channelBox(page, "front_door", "web_push").click();
    await saveAll(page);

    const body = await expectSingleRequest(bodies);
    expect(cameraSections(body).front_door.notifications).toEqual({
      channels: ["discord"],
    });
  });

  test("a save writes only the camera whose selection changed", async ({
    frigateApp,
  }) => {
    test.skip(
      frigateApp.isMobile,
      "The page-level save entry is not reachable on the mobile content page",
    );

    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openNotifications(frigateApp);
    await openChannelSelector(page, "backyard");

    await channelBox(page, "backyard", "telegram").click();
    await saveAll(page);

    const body = await expectSingleRequest(bodies);
    expect(Object.keys(cameraSections(body))).toEqual(["backyard"]);
    expect(cameraSections(body).backyard.notifications).toEqual({
      channels: ["web_push"],
    });
  });

  test("the camera form does not render the channels field", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp, { url: CAMERA_URL });

    await expect(page.locator('[data-field-id="channels"]')).toHaveCount(0);
    await expect(
      page.locator('[data-testid^="notification-channel-"]'),
    ).toHaveCount(0);
  });

  test("only the channels page renders a channels field", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp);

    // The notifications page no longer hosts the channel configuration.
    await expect(channelArea(page)).toHaveCount(0);
    await expect(page.locator('[data-field-id="channels"]')).toHaveCount(0);

    await openNotifications(frigateApp, { url: "/settings?page=channels" });

    // The notifications section hides its own field, so the only one on the
    // channels page belongs to the channel configuration.
    await expect(channelArea(page)).toBeVisible();
    await expect(
      channelArea(page).locator('[data-field-id="channels"]'),
    ).toHaveCount(1);
    await expect(page.locator('[data-field-id="channels"]')).toHaveCount(1);
  });
});
