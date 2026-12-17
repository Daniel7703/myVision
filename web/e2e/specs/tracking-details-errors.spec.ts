import { test, expect, type FrigateApp } from "../fixtures/frigate-test";
import { configFactory } from "../fixtures/mock-data/config";
import { PLACEHOLDER_PNG } from "../helpers/api-mocker";

const BASE_EVENT = {
  id: "event-tracking-state",
  label: "car",
  sub_label: null,
  camera: "front_door",
  start_time: 1780673409.365581,
  end_time: 1780673454.365581,
  false_positive: false,
  zones: [],
  thumbnail: null,
  has_clip: true,
  has_snapshot: true,
  retain_indefinitely: false,
  plus_id: null,
  model_hash: "def456",
  detector_type: "cpu",
  model_type: "ssd",
  data: {
    top_score: 0.87,
    score: 0.87,
    region: [0.3, 0.2, 0.9, 0.7],
    box: [0.35, 0.25, 0.85, 0.65],
    area: 0.2,
    ratio: 1.25,
    type: "object",
    path_data: [],
  },
};

type ManifestRouteState = {
  manifestRequests: number;
  failManifest: boolean;
};

async function openTrackingDetails(
  frigateApp: FrigateApp,
  event: Record<string, unknown>,
  manifestController?: ManifestRouteState,
  label = "car",
  configController?: ConfigRouteState,
) {
  const page = frigateApp.page;
  await frigateApp.installDefaults({ events: [event] });
  if (configController) {
    await page.route("**/api/config", (route) => {
      if (route.request().method() === "GET" && configController.failConfig) {
        configController.failConfig = false;
        return route.fulfill({ status: 500, json: { message: "config down" } });
      }
      return route.fulfill({ json: configFactory() });
    });
  }
  await page.route("**/api/timeline**", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/*/recordings**", (route) => {
    if (route.request().url().includes("/snapshot.jpg")) {
      return route.fulfill({
        contentType: "image/png",
        body: PLACEHOLDER_PNG,
      });
    }
    return route.fulfill({ json: [] });
  });
  await page.route("**/vod/clip/**", (route) => {
    const url = route.request().url();
    if (url.includes(".m3u8")) {
      return route.fulfill({
        contentType: "application/vnd.apple.mpegurl",
        body: "#EXTM3U\n#EXT-X-ENDLIST\n",
      });
    }
    if (manifestController) {
      manifestController.manifestRequests += 1;
      if (manifestController.failManifest) {
        manifestController.failManifest = false;
        return route.fulfill({ status: 500, json: { message: "temporary" } });
      }
    }
    return route.fulfill({ json: { sequences: [] } });
  });

  await frigateApp.goto(`/explore?labels=${label}`);
  const card = page.locator("[data-start]").first();
  await expect(card).toBeVisible({ timeout: 10_000 });
  await card.click();
  const trackingTab = page
    .locator('[data-nav-item="tracking_details"]')
    .first();
  await expect(trackingTab).toBeVisible({ timeout: 10_000 });
  await trackingTab.click();
  return page;
}

test.describe("Tracking details states @medium @mobile", () => {
  test.use({
    expectedErrors: [
      /Failed to load resource.*(?:404|500)|(?:404|500).*\/api\/|timeline down|config down|Network Error/i,
    ],
  });

  test("shows no recordings state for ended event with 404 manifest", async ({
    frigateApp,
  }) => {
    const page = await openTrackingDetails(frigateApp, BASE_EVENT);
    await expect(
      page.getByText("No recordings found for this time", { exact: true }),
    ).toBeVisible({ timeout: 10_000 });
    await expect(page.locator("video")).toHaveCount(0);
  });

  test("shows audio retention hint when audio event has no recording", async ({
    frigateApp,
  }) => {
    const page = await openTrackingDetails(
      frigateApp,
      {
        ...BASE_EVENT,
        id: "event-audio-tracking-state",
        label: "speech",
        data: {
          ...BASE_EVENT.data,
          type: "audio",
        },
      },
      undefined,
      "speech",
    );
    await expect(
      page.getByText("No recordings found for this time", { exact: true }),
    ).toBeVisible({ timeout: 10_000 });
    await expect(
      page.getByText(
        /Audio event recordings are only kept when audio event retention is enabled/,
      ),
    ).toBeVisible();
  });

  test("shows error and recovers when manifest retry succeeds", async ({
    frigateApp,
  }) => {
    const page = await openTrackingDetails(frigateApp, BASE_EVENT, {
      manifestRequests: 0,
      failManifest: true,
    });
    await expect(
      page.getByText("Failed to load the recorded video for this event."),
    ).toBeVisible({ timeout: 10_000 });
    await expect(
      page.getByRole("button", { name: "Retry loading video" }),
    ).toBeVisible();

    await page.getByRole("button", { name: "Retry loading video" }).click();
    await expect(
      page.getByText("No recordings found for this time", { exact: true }),
    ).toBeVisible({ timeout: 10_000 });
    await expect(
      page.getByText("Failed to load the recorded video for this event."),
    ).toHaveCount(0);
  });

  test("shows config failure and recovers when config retry succeeds", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const configController = { failConfig: true };
    await frigateApp.installDefaults();
    await page.route("**/api/config", (route) => {
      if (route.request().method() === "GET" && configController.failConfig) {
        return route.fulfill({
          status: 500,
          json: { message: "config down" },
        });
      }
      return route.fulfill({ json: configFactory() });
    });
    await page.route("**/api/timeline**", (route) =>
      route.fulfill({ json: [] }),
    );
    await page.route("**/api/*/recordings**", (route) => {
      if (route.request().url().includes("/snapshot.jpg")) {
        return route.fulfill({
          contentType: "image/png",
          body: PLACEHOLDER_PNG,
        });
      }
      return route.fulfill({ json: [] });
    });
    await page.route("**/vod/clip/**", (route) => {
      const url = route.request().url();
      if (url.includes(".m3u8")) {
        return route.fulfill({
          contentType: "application/vnd.apple.mpegurl",
          body: "#EXTM3U\n#EXT-X-ENDLIST\n",
        });
      }
      return route.fulfill({ json: { sequences: [] } });
    });

    await frigateApp.goto("/__e2e/tracking-details");
    const configError = page.getByText(
      "Failed to load configuration for tracking details.",
    );
    await expect(configError).toBeVisible({ timeout: 10_000 });
    await expect(page.locator("video")).toHaveCount(0);

    configController.failConfig = false;
    await page
      .getByRole("button", { name: "Retry loading configuration" })
      .click();
    await expect(configError).toHaveCount(0, { timeout: 10_000 });
    await expect(
      page.getByText("No recordings found for this time", { exact: true }),
    ).toBeVisible({ timeout: 10_000 });
  });

  test("shows in-progress state for ongoing event without recordings", async ({
    frigateApp,
  }) => {
    const page = await openTrackingDetails(frigateApp, {
      ...BASE_EVENT,
      end_time: null,
    });
    await expect(
      page.getByText(
        "Recording is in progress; video will appear when segments are available.",
      ),
    ).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText("In progress").first()).toBeVisible();
  });

  test("timeline failure shows local error but keeps video area available", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await frigateApp.installDefaults({ events: [BASE_EVENT] });
    await page.route("**/api/timeline**", (route) =>
      route.fulfill({ status: 500, json: { message: "timeline down" } }),
    );
    await page.route("**/api/*/recordings**", (route) => {
      if (route.request().url().includes("/snapshot.jpg")) {
        return route.fulfill({
          contentType: "image/png",
          body: PLACEHOLDER_PNG,
        });
      }
      return route.fulfill({ json: [] });
    });
    await page.route("**/vod/clip/**", (route) => {
      const url = route.request().url();
      if (url.includes(".m3u8")) {
        return route.fulfill({
          contentType: "application/vnd.apple.mpegurl",
          body: "#EXTM3U\n#EXT-X-ENDLIST\n",
        });
      }
      return route.fulfill({ json: { sequences: [{ clips: [{}] }] } });
    });
    await frigateApp.goto("/explore?labels=car");
    const card = page.locator("[data-start]").first();
    await expect(card).toBeVisible({ timeout: 10_000 });
    await card.click();
    await page.locator('[data-nav-item="tracking_details"]').first().click();

    await expect(
      page.getByText("Failed to load the event timeline."),
    ).toBeVisible({ timeout: 10_000 });
    await expect(
      page.getByRole("button", { name: "Retry loading timeline" }),
    ).toBeVisible();
    await expect(page.locator("video")).toBeAttached();
  });
});
