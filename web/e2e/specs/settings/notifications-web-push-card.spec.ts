/**
 * Web Push settings card -- MEDIUM tier.
 *
 * The card is titled "Web Push Settings" and its test button reads "Send test"
 * and sits on the right side of the card. Registering, unregistering and the
 * test request keep working: the notifications service worker, the permission
 * prompt and the push subscription are replaced in the page before the app
 * loads, and every API write is intercepted.
 */

import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect, type FrigateApp } from "../../fixtures/frigate-test";
import type { Locator, Page } from "@playwright/test";
import { configFactory } from "../../fixtures/mock-data/config";
import { installWsFrameCapture, waitForWsFrame } from "../../helpers/ws-frames";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

const PAGE_URL = "/settings?page=notifications";
const WORKER_URL = "/notifications-worker.js";
// A fake VAPID key and a reserved-domain endpoint, so nothing real is used.
const PUBKEY = "BEl6i8zV0uT3nQ5wXyZ1aBcDeFgHiJkLmNoPqRsTuVw";
const ENDPOINT = "https://push.example.test/subscription/device-1";
const SUBSCRIPTION_KEYS = { p256dh: "p256dh-test-key", auth: "auth-test-key" };

type PushCalls = {
  register: number;
  unregister: number;
  subscribe: number;
  unsubscribe: number;
};

type PushMockOptions = {
  workerUrl: string;
  endpoint: string;
  keys: { p256dh: string; auth: string };
  registered: boolean;
};

/**
 * Replaces the notifications worker, the permission prompt and the push
 * subscription. Only the notifications worker URL is faked, so any other
 * registration the app asks for keeps the real implementation.
 */
async function installPushMocks(page: Page, registered: boolean) {
  await page.addInitScript(
    (options: PushMockOptions) => {
      type Calls = {
        register: number;
        unregister: number;
        subscribe: number;
        unsubscribe: number;
      };

      const calls: Calls = {
        register: 0,
        unregister: 0,
        subscribe: 0,
        unsubscribe: 0,
      };
      (window as unknown as { __pushCalls: Calls }).__pushCalls = calls;

      const subscription = {
        endpoint: options.endpoint,
        toJSON() {
          return { endpoint: options.endpoint, keys: options.keys };
        },
        unsubscribe: () => {
          calls.unsubscribe += 1;
          return Promise.resolve(true);
        },
      };

      const createRegistration = () => ({
        active: { state: "activated" },
        update: () => Promise.resolve(),
        unregister: () => {
          calls.unregister += 1;
          return Promise.resolve(true);
        },
        pushManager: {
          getSubscription: () => Promise.resolve(subscription),
          subscribe: () => {
            calls.subscribe += 1;
            return Promise.resolve(subscription);
          },
        },
      });

      let workerRegistration:
        ReturnType<typeof createRegistration> | undefined = options.registered
        ? createRegistration()
        : undefined;

      const real = navigator.serviceWorker;
      const isWorker = (url: unknown) =>
        typeof url === "string" && url.endsWith(options.workerUrl);

      Object.defineProperty(navigator, "serviceWorker", {
        configurable: true,
        value: {
          getRegistration: (url?: string) =>
            isWorker(url)
              ? Promise.resolve(workerRegistration)
              : real.getRegistration(url),
          register: (url: string, registerOptions?: RegistrationOptions) => {
            if (!isWorker(url)) {
              return real.register(url, registerOptions);
            }

            calls.register += 1;
            workerRegistration = createRegistration();

            return Promise.resolve(workerRegistration);
          },
          addEventListener: real.addEventListener.bind(real),
          removeEventListener: real.removeEventListener.bind(real),
          get ready() {
            return real.ready;
          },
          get controller() {
            return real.controller;
          },
        },
      });

      Object.defineProperty(Notification, "requestPermission", {
        configurable: true,
        value: () => Promise.resolve("granted"),
      });
    },
    {
      workerUrl: WORKER_URL,
      endpoint: ENDPOINT,
      keys: SUBSCRIPTION_KEYS,
      registered,
    },
  );
}

/** Opens the notifications page with notifications enabled and push mocked. */
async function openCard(app: FrigateApp, options: { registered: boolean }) {
  const { page } = app;

  await installWsFrameCapture(page);
  await installPushMocks(page, options.registered);

  const config = configFactory({ notifications: { enabled: true } });

  await page.route("**/api/config/schema.json", (route) =>
    route.fulfill({ json: CONFIG_SCHEMA }),
  );
  await page.route("**/api/config", (route) => route.fulfill({ json: config }));
  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: { cameras: {}, go2rtc: { streams: {} } } }),
  );
  await page.route("**/api/notifications/pubkey", (route) =>
    route.fulfill({ json: PUBKEY }),
  );
  await page.route("**/api/notification_channels/status", (route) =>
    route.fulfill({ json: {} }),
  );
  await page.route("**/api/notification_channels/kinds", (route) =>
    route.fulfill({ json: [] }),
  );

  await app.goto(PAGE_URL);
}

const cardTitle = (page: Page) =>
  page.getByText("Web Push Settings", { exact: true });

const sendTestButton = (page: Page) =>
  page.getByRole("button", { name: "Send test", exact: true });

async function boxOf(locator: Locator) {
  const box = await locator.boundingBox();

  if (box == null) {
    throw new Error("the element is not laid out");
  }

  return box;
}

async function readPushCalls(page: Page): Promise<PushCalls> {
  return page.evaluate(
    () =>
      (window as unknown as { __pushCalls?: PushCalls }).__pushCalls ?? {
        register: 0,
        unregister: 0,
        subscribe: 0,
        unsubscribe: 0,
      },
  );
}

test.describe("Web Push settings card @medium", () => {
  test("the card and the test button use the new copy", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openCard(frigateApp, { registered: true });

    await expect(cardTitle(page)).toBeVisible();
    await expect(page.getByText("Device Specific Settings")).toHaveCount(0);

    await expect(sendTestButton(page)).toBeVisible();
    await expect(page.getByText("Send a test notification")).toHaveCount(0);

    // The register entry keeps its own copy.
    await expect(
      page.getByRole("button", { name: "Unregister This Device" }),
    ).toBeVisible();
  });

  test("the test button sits on the right side of the card", async ({
    frigateApp,
  }) => {
    test.skip(
      frigateApp.isMobile,
      "The card stacks its buttons on a narrow screen",
    );

    const { page } = frigateApp;
    await openCard(frigateApp, { registered: true });

    const unregister = page.getByRole("button", {
      name: "Unregister This Device",
    });
    await expect(unregister).toBeVisible();
    await expect(sendTestButton(page)).toBeVisible();

    const left = await boxOf(unregister);
    const right = await boxOf(sendTestButton(page));
    const card = await boxOf(cardTitle(page).locator("xpath=.."));

    // Same row, with the test button to the right of the register entry and a
    // gap between them.
    expect(Math.abs(right.y - left.y)).toBeLessThanOrEqual(2);
    expect(right.x - (left.x + left.width)).toBeGreaterThanOrEqual(16);

    // Flush with the right edge of the card, which only pads its content.
    const trailing = card.x + card.width - (right.x + right.width);
    expect(trailing).toBeGreaterThanOrEqual(0);
    expect(trailing).toBeLessThanOrEqual(32);
  });

  test("the test button still requests a test notification", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await openCard(frigateApp, { registered: true });

    await sendTestButton(page).click();

    await waitForWsFrame(
      page,
      (frame) => frame.includes('"topic":"notification_test"'),
      { message: "the test button must publish the notification_test topic" },
    );
    await expect(
      page.getByText(
        "Test notification requested. It goes to the browser push only, because no notification channel is configured.",
      ),
    ).toBeVisible();
  });

  test("registering and unregistering the device still works", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    const bodies: Record<string, unknown>[] = [];

    await page.route("**/api/notifications/register", async (route) => {
      bodies.push(route.request().postDataJSON() as Record<string, unknown>);
      await route.fulfill({ json: { success: true } });
    });

    await openCard(frigateApp, { registered: false });

    const register = page.getByRole("button", { name: "Register This Device" });
    await expect(register).toBeVisible();
    await expect(register).toBeEnabled();
    await expect(sendTestButton(page)).toHaveCount(0);

    await register.click();

    await expect.poll(() => bodies.length, { timeout: 5_000 }).toBe(1);
    expect(bodies[0]).toEqual({
      sub: { endpoint: ENDPOINT, keys: SUBSCRIPTION_KEYS },
    });

    await expect(
      page.getByText("Successfully registered for notifications."),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Unregister This Device" }),
    ).toBeVisible();
    await expect(sendTestButton(page)).toBeVisible();

    await page.getByRole("button", { name: "Unregister This Device" }).click();

    await expect
      .poll(() => readPushCalls(page))
      .toEqual({ register: 1, unregister: 1, subscribe: 1, unsubscribe: 1 });
    await expect(
      page.getByRole("button", { name: "Register This Device" }),
    ).toBeVisible();
    await expect(sendTestButton(page)).toHaveCount(0);
  });
});
