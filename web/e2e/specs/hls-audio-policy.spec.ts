import { test, expect, type FrigateApp } from "../fixtures/frigate-test";
import { PLACEHOLDER_PNG } from "../helpers/api-mocker";

const BASE_EVENT = {
  id: "event-hls-audio",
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

async function openEventVideo(frigateApp: FrigateApp) {
  const page = frigateApp.page;
  await frigateApp.installDefaults({ events: [BASE_EVENT] });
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
    return route.fulfill({ json: { sequences: [{ clips: [{}] }] } });
  });
  await frigateApp.goto("/explore?labels=car");
  const card = page.locator("[data-start]").first();
  await expect(card).toBeVisible({ timeout: 10_000 });
  await card.click();
  await page.locator('[data-nav-item="tracking_details"]').first().click();
  const video = page.locator("video").first();
  await expect(video).toBeAttached({ timeout: 10_000 });
  return video;
}

test.describe("HLS audio policy @medium @mobile", () => {
  test("event playback attempts audible playback by default", async ({
    frigateApp,
  }) => {
    const video = await openEventVideo(frigateApp);
    await expect
      .poll(() =>
        video.evaluate((element) => (element as HTMLVideoElement).muted),
      )
      .toBe(false);
  });

  test("NotAllowedError falls back to temporary mute with enable-sound hint", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await page.addInitScript(() => {
      let rejected = false;
      HTMLMediaElement.prototype.play = function () {
        if (!this.muted && !rejected) {
          rejected = true;
          return Promise.reject(
            new DOMException("play blocked", "NotAllowedError"),
          );
        }
        return Promise.resolve();
      };
    });

    const video = await openEventVideo(frigateApp);
    await video.evaluate((element) => {
      element.dispatchEvent(new Event("loadeddata"));
    });

    const hint = page.getByText(
      "Playback started muted because the browser blocked sound.",
    );
    await expect(hint).toBeVisible({ timeout: 10_000 });
    await expect
      .poll(() =>
        video.evaluate((element) => (element as HTMLVideoElement).muted),
      )
      .toBe(true);

    const enableSound = page.getByRole("button", { name: "Enable sound" });
    await expect(enableSound).toBeVisible();
    await enableSound.click();

    await expect(hint).toHaveCount(0);
    await expect
      .poll(() =>
        video.evaluate((element) => (element as HTMLVideoElement).muted),
      )
      .toBe(false);
  });

  test("user mute preference persists for the event scene", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const video = await openEventVideo(frigateApp);
    await video.evaluate((element) => {
      element.dispatchEvent(new Event("loadeddata"));
      element.dispatchEvent(new Event("playing"));
    });
    await expect(video).toBeVisible({ timeout: 10_000 });
    const box = await video.boundingBox();
    if (box) {
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    }

    const muteButton = page.getByRole("button", { name: "Mute", exact: true });
    await expect(muteButton).toBeVisible({ timeout: 10_000 });
    await muteButton.click();
    await expect
      .poll(() =>
        video.evaluate((element) => (element as HTMLVideoElement).muted),
      )
      .toBe(true);
    await expect(
      page.getByRole("button", { name: "Unmute", exact: true }),
    ).toBeVisible();
    await expect
      .poll(async () =>
        page.evaluate(
          () =>
            new Promise<boolean>((resolve) => {
              const request = indexedDB.open("keyval-store");
              request.onerror = () => resolve(false);
              request.onsuccess = () => {
                const db = request.result;
                if (!db.objectStoreNames.contains("keyval")) {
                  resolve(false);
                  return;
                }
                const transaction = db.transaction("keyval", "readonly");
                const store = transaction.objectStore("keyval");
                const keys = store.getAllKeys();
                const values = store.getAll();
                transaction.oncomplete = () => {
                  resolve(
                    keys.result.some(
                      (key, index) =>
                        String(key).startsWith("hlsPlayerMuted:event") &&
                        values.result[index] === true,
                    ),
                  );
                };
                transaction.onerror = () => resolve(false);
              };
            }),
        ),
      )
      .toBe(true);

    await page.reload();
    await page.waitForSelector("#pageRoot", { timeout: 10_000 });
    const card = page.locator("[data-start]").first();
    await expect(card).toBeVisible({ timeout: 10_000 });
    await card.click();
    await page.locator('[data-nav-item="tracking_details"]').first().click();
    const reloadedVideo = page.locator("video").first();
    await expect(reloadedVideo).toBeAttached({ timeout: 10_000 });
    await expect
      .poll(() =>
        reloadedVideo.evaluate(
          (element) => (element as HTMLVideoElement).muted,
        ),
      )
      .toBe(true);
  });
});
