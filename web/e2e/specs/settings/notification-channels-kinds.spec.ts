/**
 * Notification channel kinds and credential templates -- MEDIUM tier.
 *
 * The kind select and the credential inputs are rendered from the registry
 * reported by GET /api/notification_channels/kinds, so only the declared
 * credential fields are offered, switching the kind applies the template of
 * the new kind, a kind whose runtime components are missing cannot be chosen
 * and the routes and delivery parameters stay in the advanced settings.
 */

import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect, type FrigateApp } from "../../fixtures/frigate-test";
import type { Locator, Page } from "@playwright/test";
import { configFactory } from "../../fixtures/mock-data/config";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

const URL = "/settings?page=channels";
const SENTINEL = "__FRIGATE_SAVED_CREDENTIAL__";
const WEBHOOK = "https://example.invalid/discord-webhook";

type ConfigSetBody = Record<string, unknown>;
type ChannelPayload = {
  kind?: string;
  credentials?: Record<string, string>;
};

const DELIVERY_DEFAULTS = {
  max_attempts: 3,
  queue_size: 32,
  retry_backoff_seconds: 2,
  max_backoff_seconds: 60,
  reference_cache_size: 100,
};

const KINDS = [
  {
    name: "telegram",
    description: "Telegram Bot API channel",
    actions: ["send_text", "send_attachment"],
    credential_fields: [
      {
        name: "bot_token",
        type: "string",
        required: true,
        sensitive: true,
        description: "Bot token issued by BotFather",
      },
      {
        name: "chat_id",
        type: "string",
        required: true,
        sensitive: false,
        description: "Chat the bot posts to",
      },
      {
        name: "message_thread_id",
        type: "integer",
        required: false,
        sensitive: false,
        description: "Forum topic the bot posts to",
      },
    ],
    platform_requirements: { notes: "", required_components: [] },
    failure_semantics: {
      summary: "Transient failures are retried",
      permanent_statuses: [400, 401, 403],
      retries: true,
    },
    attachment_limits: { max_size_bytes: 52428800, formats: ["jpg", "png"] },
    supports_target_override: true,
    supports_inbound: true,
    delivery_defaults: DELIVERY_DEFAULTS,
  },
  {
    name: "discord",
    description: "Discord incoming webhook channel",
    actions: ["send_text", "send_attachment"],
    credential_fields: [
      {
        name: "webhook_url",
        type: "string",
        required: true,
        sensitive: true,
        description: "Incoming webhook URL of the destination channel",
      },
    ],
    platform_requirements: { notes: "", required_components: [] },
    failure_semantics: {
      summary: "Transient failures are retried",
      permanent_statuses: [400, 401, 404],
      retries: true,
    },
    attachment_limits: { max_size_bytes: 26214400, formats: ["jpg", "png"] },
    supports_target_override: false,
    delivery_defaults: DELIVERY_DEFAULTS,
  },
  {
    name: "signed_webhook",
    description: "Generic webhook channel with an HMAC signature header",
    actions: ["send_text"],
    credential_fields: [
      {
        name: "api_base_url",
        type: "string",
        required: true,
        sensitive: false,
        description: "Base URL of the endpoint",
        default: "https://example.invalid/hooks",
      },
      {
        name: "signature_header",
        type: "string",
        required: true,
        sensitive: false,
        description: "Header the signature is sent in",
        default: "X-Signature",
      },
      {
        name: "secret",
        type: "string",
        required: true,
        sensitive: true,
        description: "Shared secret used to sign the request body",
      },
    ],
    platform_requirements: {
      notes: "Needs the signing helper",
      required_components: [
        {
          name: "webhook-signer",
          description: "Signs the request body",
          install_method: "pip install webhook-signer",
          available: false,
        },
      ],
    },
    failure_semantics: {
      summary: "Transient failures are retried",
      permanent_statuses: [400, 401],
      retries: true,
    },
    attachment_limits: { max_size_bytes: 10485760, formats: ["jpg"] },
    supports_target_override: true,
    delivery_defaults: DELIVERY_DEFAULTS,
  },
];

async function openNotifications(app: FrigateApp) {
  const { page } = app;
  const config = {
    ...configFactory(),
    notification_channels: {
      channels: {
        tg: {
          kind: "telegram",
          enabled: true,
          credentials: { bot_token: SENTINEL, chat_id: SENTINEL },
          // The backend always dumps the inbound block with its defaults. The
          // baseline has to carry it, otherwise the form sees the schema
          // defaults of the block as a modification and expands the advanced
          // settings on its own.
          inbound: { enabled: false, allowed_senders: [] },
          ...DELIVERY_DEFAULTS,
        },
      },
      routes: {
        reviews: null,
        triggers: null,
        watchlist_hit: null,
        camera_monitoring: null,
        notification_test: null,
      },
    },
  };

  await page.route("**/api/config/schema.json", (route) =>
    route.fulfill({ json: CONFIG_SCHEMA }),
  );
  await page.route("**/api/config", (route) => route.fulfill({ json: config }));
  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: { cameras: {}, go2rtc: { streams: {} } } }),
  );
  await page.route("**/api/notification_channels/kinds", (route) =>
    route.fulfill({ json: KINDS }),
  );
  await page.route("**/api/notification_channels/status", (route) =>
    route.fulfill({ json: {} }),
  );
  await app.goto(URL);
}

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
const saveAllButton = (page: Page) =>
  page
    .getByRole("button", { name: "Save All" })
    .filter({ visible: true })
    .first();
const saveAll = (page: Page) => saveAllButton(page).click();

async function expectSingleRequest(bodies: ConfigSetBody[]) {
  await expect.poll(() => bodies.length, { timeout: 5_000 }).toBe(1);
  return bodies[0];
}

function channelsOf(body: ConfigSetBody) {
  const configData = body.config_data as {
    notification_channels: { channels: Record<string, ChannelPayload> };
  };
  return configData.notification_channels.channels;
}

function routesOf(body: ConfigSetBody) {
  const configData = body.config_data as {
    notification_channels: { routes: Record<string, unknown> };
  };
  return configData.notification_channels.routes;
}

/** Open a collapsible card when its content is not mounted yet. */
async function openCard(page: Page, heading: string, content: Locator) {
  if ((await content.count()) === 0) {
    // The card title also holds the restart indicator, so the accessible name
    // of the heading starts with the label and continues with the indicator.
    await page
      .getByRole("heading", { level: 3, name: new RegExp(`^${heading}`) })
      .click();
  }
  await expect(content).toBeVisible();
}

async function openChannelCard(page: Page) {
  await openCard(
    page,
    "Channels",
    page.getByRole("heading", { level: 3, name: /^Channel tg/ }),
  );
  await openCard(
    page,
    "Channel tg",
    page.locator('[data-credential-group="tg"]'),
  );
}

test.describe("Notification channel kinds @medium", () => {
  test("uses the channel instances heading and keeps the kind select in the header", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp);

    await expect(
      page.getByRole("heading", {
        level: 4,
        name: "Channel instances",
        exact: true,
      }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", {
        level: 4,
        name: "Notification channels",
        exact: true,
      }),
    ).toHaveCount(0);

    test.skip(
      frigateApp.isMobile,
      "The kind select wraps below the instance name on the narrow mobile header",
    );

    const channelTitle = page.getByRole("heading", {
      level: 3,
      name: /^Channel tg/,
    });
    await openCard(page, "Channels", channelTitle);

    const kindTrigger = page.locator("#root_channels_tg_kind");
    await expect(kindTrigger).toBeVisible();
    const titleBox = await channelTitle.boundingBox();
    const kindBox = await kindTrigger.boundingBox();
    expect(titleBox).not.toBeNull();
    expect(kindBox).not.toBeNull();
    expect(
      Math.abs(
        titleBox!.y + titleBox!.height / 2 - (kindBox!.y + kindBox!.height / 2),
      ),
    ).toBeLessThanOrEqual(4);
  });

  test("renders the credential fields declared by the kind", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp);

    const group = page.locator('[data-credential-group="tg"]');
    await expect(group).toHaveCount(0);
    await openChannelCard(page);

    const botToken = group.locator('[data-credential-field="bot_token"]');
    await expect(botToken).toHaveAttribute("data-credential-required", "true");
    await expect(botToken).toHaveAttribute("data-credential-sensitive", "true");
    await expect(botToken).toHaveAttribute("data-credential-saved", "true");
    await expect(botToken.locator("input")).toHaveAttribute("type", "password");
    await expect(botToken.locator("input")).toHaveValue("");
    await expect(botToken.locator("input")).toHaveAttribute(
      "placeholder",
      "Saved, leave blank to keep",
    );
    await expect(botToken.locator("label")).toContainText("*");
    await expect(
      botToken.getByRole("button", { name: "Show value" }),
    ).toBeDisabled();

    const chatId = group.locator('[data-credential-field="chat_id"]');
    await expect(chatId).toHaveAttribute("data-credential-required", "true");
    await expect(chatId).toHaveAttribute("data-credential-sensitive", "false");
    await expect(chatId.locator("input")).toHaveAttribute("type", "text");

    const threadId = group.locator(
      '[data-credential-field="message_thread_id"]',
    );
    await expect(threadId).toHaveAttribute("data-credential-required", "false");
    await expect(threadId.locator("input")).toHaveValue("");
  });

  test("switching the kind applies the template and blocks a missing credential", async ({
    frigateApp,
  }) => {
    // The mobile content page has no Save All control and closing it leaves the
    // settings menu, so the page level save entry is only reachable on desktop.
    test.skip(frigateApp.isMobile, "Save All is not reachable on mobile");

    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openNotifications(frigateApp);
    await openChannelCard(page);

    const kindTrigger = page.locator("#root_channels_tg_kind");
    await kindTrigger.click();
    await page
      .locator('[role="option"]')
      .filter({ hasText: "Discord" })
      .click();

    const group = page.locator('[data-credential-group="tg"]');
    await expect(
      group.locator('[data-credential-field="bot_token"]'),
    ).toHaveCount(0);
    await expect(
      group.locator('[data-credential-field="chat_id"]'),
    ).toHaveCount(0);

    const webhook = group.locator('[data-credential-field="webhook_url"]');
    await expect(webhook).toHaveAttribute("data-credential-required", "true");
    await expect(webhook).toHaveAttribute("data-credential-sensitive", "true");
    await expect(webhook.locator("input")).toHaveAttribute("type", "password");

    const problem = page.getByText(/missing the required credential/);
    await expect(problem.first()).toBeVisible();
    await expect(saveAllButton(page)).toBeDisabled();

    await webhook.locator("input").fill(WEBHOOK);
    await expect(problem).toHaveCount(0);
    await expect(saveAllButton(page)).toBeEnabled();

    await webhook.getByRole("button", { name: "Show value" }).click();
    await expect(webhook.locator("input")).toHaveAttribute("type", "text");
    await webhook.getByRole("button", { name: "Hide value" }).click();
    await expect(webhook.locator("input")).toHaveAttribute("type", "password");

    await saveAll(page);
    const body = await expectSingleRequest(bodies);
    const channels = channelsOf(body);
    expect(channels.tg.kind).toBe("discord");
    expect(channels.tg.credentials?.webhook_url).toBe(WEBHOOK);
    expect(channels.tg.credentials?.bot_token).not.toBe(SENTINEL);
    expect(channels.tg.credentials?.chat_id).not.toBe(SENTINEL);
  });

  test("a kind whose runtime components are missing cannot be selected", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openNotifications(frigateApp);
    await openChannelCard(page);

    const kindTrigger = page.locator("#root_channels_tg_kind");
    await kindTrigger.click();

    const option = page
      .locator('[role="option"]')
      .filter({ hasText: "Signed webhook" });
    await expect(option).toHaveAttribute("data-disabled", "");
    await expect(option).toHaveAttribute("aria-disabled", "true");
    await expect(option).toContainText(/Missing runtime components/);

    await option.click({ force: true });
    await expect(kindTrigger).toContainText("Telegram");
  });

  test("routes and delivery parameters stay in the advanced settings", async ({
    frigateApp,
  }) => {
    // The mobile content page has no Save All control and closing it leaves the
    // settings menu, so the page level save entry is only reachable on desktop.
    test.skip(frigateApp.isMobile, "Save All is not reachable on mobile");

    const { page } = frigateApp;
    const bodies = await captureConfigSet(page);
    await openNotifications(frigateApp);

    const reviews = field(page, "routes.reviews");
    const maxAttempts = field(page, "channels.max_attempts");
    await expect(reviews).toHaveCount(0);
    await expect(maxAttempts).toHaveCount(0);

    await page
      .getByRole("button", { name: /Advanced Settings/ })
      .last()
      .click();
    await openCard(page, "Routes", reviews);

    await openChannelCard(page);
    await expect(maxAttempts).toHaveCount(0);
    const channelCard = page
      .locator("div.bg-card")
      .filter({ has: page.locator("#root_channels_tg_kind") })
      .last();
    await channelCard.getByRole("button", { name: /^Advanced \(/ }).click();
    await expect(maxAttempts).toBeVisible();

    await reviews.getByRole("button", { name: "Add", exact: true }).click();
    const required = page.getByText("This field is required");
    await expect(required.first()).toBeVisible();
    await expect(saveAllButton(page)).toBeDisabled();

    await page.locator("#root_routes_reviews_0_channel").fill("tg");
    await expect(required).toHaveCount(0);
    await expect(saveAllButton(page)).toBeEnabled();

    await saveAll(page);
    const body = await expectSingleRequest(bodies);
    expect(routesOf(body).reviews).toEqual([
      expect.objectContaining({ channel: "tg" }),
    ]);
  });
});
