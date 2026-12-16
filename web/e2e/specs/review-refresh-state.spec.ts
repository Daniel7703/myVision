import { test, expect, type FrigateApp } from "../fixtures/frigate-test";
import type { Page } from "@playwright/test";

const REPLAY_PADDING = 4;
const REVIEW_STATE_STORAGE_KEY = "myVision.reviewSession";

function makeReview(
  id: string,
  camera: string,
  startTime: number,
  endTime: number,
) {
  return {
    id,
    camera,
    start_time: startTime,
    end_time: endTime,
    has_been_reviewed: false,
    severity: "alert",
    thumb_path: `/clips/${camera}/${id}-thumb.jpg`,
    data: {
      audio: [],
      detections: ["person-abc123"],
      objects: ["person"],
      sub_labels: [],
      significant_motion_areas: [],
      zones: ["office"],
    },
  };
}

function getParam(page: Page, key: string): string | null {
  return new URL(page.url()).searchParams.get(key);
}

async function installRecordingRoutes(
  app: FrigateApp,
  playbackTime: number,
  reviews: Record<string, unknown>,
) {
  const page = app.page;

  await page.route("**/api/reviews/viewed**", (route) =>
    route.fulfill({ json: { success: true } }),
  );
  await page.route("**/api/reviews/delete**", (route) =>
    route.fulfill({ json: { success: true } }),
  );
  await page.route("**/api/recordings/summary**", (route) =>
    route.fulfill({ json: {} }),
  );
  await page.route("**/api/*/recordings**", (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route("**/api/recordings/unavailable**", (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route("**/api/*/recordings/coverage**", (route) =>
    route.fulfill({
      json: {
        spans: [
          {
            start_time: playbackTime - 3600,
            end_time: playbackTime + 3600,
            streams: ["main"],
          },
        ],
        codecs_compatible: true,
        streams: {
          main: {
            video_codec: "h264",
            audio_rate: null,
            audio_codec: null,
            has_audio: false,
            bitrate: 2_000_000,
          },
        },
      },
    }),
  );
  await page.route("**/api/review/*", (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/review/summary")) {
      return route.fallback();
    }
    const id = decodeURIComponent(url.pathname.split("/").pop() ?? "");
    const review = reviews[id];
    if (review) {
      return route.fulfill({ json: review });
    }
    return route.fulfill({ status: 404, json: { detail: "Not found" } });
  });
}

test.describe("Review — refresh state restoration @critical", () => {
  test("restores deep-linked event, filters, and time range across reload @mobile", async ({
    frigateApp,
  }) => {
    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );
    const after = playbackTime - 600;
    const before = now - 10;

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    const params = new URLSearchParams({
      id: review1.id,
      timestamp: `front_door_${playbackTime}`,
      tab: "events",
      cameras: "front_door",
      labels: "person",
      zones: "office",
      after: String(after),
      before: String(before),
    });

    await frigateApp.goto(`/review?${params.toString()}`);
    await expect(
      frigateApp.page.locator('[data-review-id="review-2"]'),
    ).toBeVisible({ timeout: 10_000 });

    expect(getParam(frigateApp.page, "id")).toBe(review1.id);
    expect(getParam(frigateApp.page, "timestamp")).toBe(
      `front_door_${playbackTime}`,
    );
    expect(getParam(frigateApp.page, "tab")).toBe("events");
    expect(getParam(frigateApp.page, "cameras")).toBe("front_door");
    expect(getParam(frigateApp.page, "labels")).toBe("person");
    expect(getParam(frigateApp.page, "zones")).toBe("office");
    expect(getParam(frigateApp.page, "after")).toBe(String(after));
    expect(getParam(frigateApp.page, "before")).toBe(String(before));

    await frigateApp.page.reload();
    await frigateApp.page.waitForSelector("#pageRoot");
    await expect(
      frigateApp.page.locator('[data-review-id="review-2"]'),
    ).toBeVisible({ timeout: 10_000 });

    expect(getParam(frigateApp.page, "id")).toBe(review1.id);
    expect(getParam(frigateApp.page, "timestamp")).toBe(
      `front_door_${playbackTime}`,
    );
    expect(getParam(frigateApp.page, "tab")).toBe("events");
    expect(getParam(frigateApp.page, "cameras")).toBe("front_door");
    expect(getParam(frigateApp.page, "labels")).toBe("person");
    expect(getParam(frigateApp.page, "zones")).toBe("office");
    expect(getParam(frigateApp.page, "after")).toBe(String(after));
    expect(getParam(frigateApp.page, "before")).toBe(String(before));
  });

  test("selecting another event on the right updates URL and survives reload", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Right-side event list is desktop-only");

    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );
    const after = playbackTime - 600;
    const before = now - 10;

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    const params = new URLSearchParams({
      id: review1.id,
      timestamp: `front_door_${playbackTime}`,
      tab: "events",
      cameras: "front_door",
      labels: "person",
      zones: "office",
      after: String(after),
      before: String(before),
    });

    await frigateApp.goto(`/review?${params.toString()}`);
    const card2 = frigateApp.page.locator('[data-review-id="review-2"]');
    await expect(card2).toBeVisible({ timeout: 10_000 });
    await card2.click();

    const expectedTime = Math.floor(review2.start_time - REPLAY_PADDING);
    await expect.poll(() => getParam(frigateApp.page, "id")).toBe(review2.id);
    await expect
      .poll(() => getParam(frigateApp.page, "timestamp"))
      .toBe(`front_door_${expectedTime}`);

    const snapshot = await frigateApp.page.evaluate((key) => {
      return JSON.parse(sessionStorage.getItem(key) ?? "{}");
    }, REVIEW_STATE_STORAGE_KEY);
    expect(snapshot.camera).toBe("front_door");
    expect(snapshot.reviewId).toBe(review2.id);
    expect(snapshot.timestamp).toBe(expectedTime);
    expect(snapshot.playing).toBe(true);

    await frigateApp.page.reload();
    await frigateApp.page.waitForSelector("#pageRoot");
    await expect(card2).toBeVisible({ timeout: 10_000 });
    expect(getParam(frigateApp.page, "id")).toBe(review2.id);
    expect(getParam(frigateApp.page, "timestamp")).toBe(
      `front_door_${expectedTime}`,
    );
  });

  test("uses compatible session snapshot position but ignores incompatible snapshot", async ({
    frigateApp,
  }) => {
    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );
    const after = playbackTime - 600;
    const before = now - 10;

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    const params = new URLSearchParams({
      id: review1.id,
      timestamp: `front_door_${playbackTime}`,
      tab: "events",
      cameras: "front_door",
      after: String(after),
      before: String(before),
    });
    await frigateApp.goto(`/review?${params.toString()}`);
    await expect(
      frigateApp.page.locator('[data-review-id="review-2"]'),
    ).toBeVisible({ timeout: 10_000 });

    const restoredTime = playbackTime + 42;
    await frigateApp.page.addInitScript(
      ({ appKey, seedKey }) => {
        const seeded = sessionStorage.getItem(seedKey);
        if (seeded) {
          sessionStorage.setItem(appKey, seeded);
        }
      },
      {
        appKey: REVIEW_STATE_STORAGE_KEY,
        seedKey: "__e2eReviewSnapshot",
      },
    );
    await frigateApp.page.evaluate(
      ({ key, value }) => sessionStorage.setItem(key, value),
      {
        key: "__e2eReviewSnapshot",
        value: JSON.stringify({
          version: 1,
          camera: "front_door",
          reviewId: review1.id,
          timestamp: restoredTime,
          playing: false,
          timelineType: "events",
        }),
      },
    );

    await frigateApp.page.reload();
    await frigateApp.page.waitForSelector("#pageRoot");
    await expect
      .poll(() => getParam(frigateApp.page, "timestamp"))
      .toBe(`front_door_${restoredTime}`);

    const currentTimestamp = getParam(frigateApp.page, "timestamp");
    await frigateApp.page.evaluate(
      ({ key, value }) => sessionStorage.setItem(key, value),
      {
        key: "__e2eReviewSnapshot",
        value: JSON.stringify({
          version: 1,
          camera: "backyard",
          reviewId: "other-review",
          timestamp: restoredTime + 99,
          playing: true,
          timelineType: "timeline",
        }),
      },
    );

    await frigateApp.page.reload();
    await frigateApp.page.waitForSelector("#pageRoot");
    await expect
      .poll(() => getParam(frigateApp.page, "timestamp"))
      .toBe(currentTimestamp);
  });

  test("clears an invalid selected event while keeping camera and time", async ({
    frigateApp,
  }) => {
    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );
    const after = playbackTime - 600;
    const before = now - 10;

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    const params = new URLSearchParams({
      id: "missing-review",
      timestamp: `front_door_${playbackTime}`,
      tab: "events",
      cameras: "front_door",
      after: String(after),
      before: String(before),
    });
    await frigateApp.goto(`/review?${params.toString()}`);

    await expect(
      frigateApp.page.getByText(
        "The selected review event is no longer available.",
      ),
    ).toBeVisible({ timeout: 10_000 });
    await expect.poll(() => getParam(frigateApp.page, "id")).toBeNull();
    expect(getParam(frigateApp.page, "timestamp")).toBe(
      `front_door_${playbackTime}`,
    );
    expect(getParam(frigateApp.page, "tab")).toBe("events");
    await expect(
      frigateApp.page.locator('[data-review-id="review-2"]'),
    ).toBeVisible({ timeout: 10_000 });
  });

  test("restores legacy id-only review links", async ({ frigateApp }) => {
    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
      "legacy-review": review1,
    });

    await frigateApp.goto("/review?id=legacy-review&tab=events");

    const expectedTime = Math.floor(playbackTime - REPLAY_PADDING);
    await expect
      .poll(() => getParam(frigateApp.page, "timestamp"))
      .toBe(`front_door_${expectedTime}`);
    expect(getParam(frigateApp.page, "id")).toBe("legacy-review");
    await expect(
      frigateApp.page.locator('[data-review-id="review-2"]'),
    ).toBeVisible({ timeout: 10_000 });
  });

  test("falls back to an available camera for a disabled shared-link camera", async ({
    frigateApp,
  }) => {
    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );

    await frigateApp.installDefaults({
      config: {
        cameras: {
          backyard: {
            enabled_in_config: false,
          },
        },
      },
      reviews: [review1, review2],
    });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    await frigateApp.goto(`/review?timestamp=backyard_${playbackTime}`);

    await expect
      .poll(() => getParam(frigateApp.page, "timestamp"))
      .toBe(`front_door_${playbackTime}`);
    await expect(
      frigateApp.page.getByText(
        "Unable to open timestamped recording link due to an unknown or unauthorized camera.",
      ),
    ).toBeVisible({ timeout: 10_000 });
  });

  test("rejects an invalid timestamp link and returns to default review", async ({
    frigateApp,
  }) => {
    const now = Math.floor(Date.now() / 1000);
    const review1 = makeReview("review-1", "front_door", now - 300, now - 270);

    await frigateApp.installDefaults({ reviews: [review1] });
    await installRecordingRoutes(frigateApp, now - 300, {});

    await frigateApp.goto("/review?timestamp=not-a-timestamp");

    await expect(
      frigateApp.page.getByText(
        "Unable to open timestamped recording link due to parsing error.",
      ),
    ).toBeVisible({ timeout: 10_000 });
    await expect.poll(() => getParam(frigateApp.page, "timestamp")).toBeNull();
  });

  test("selecting another event in the detail stream persists after reload", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Side detail stream is desktop-only");

    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );
    const after = playbackTime - 600;
    const before = now - 10;

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    const params = new URLSearchParams({
      id: review1.id,
      timestamp: `front_door_${playbackTime}`,
      tab: "detail",
      cameras: "front_door",
      after: String(after),
      before: String(before),
    });

    await frigateApp.goto(`/review?${params.toString()}`);
    const detailItem = frigateApp.page.locator(
      '[data-review-id="review-review-2"]',
    );
    await expect(detailItem).toBeVisible({ timeout: 10_000 });
    await detailItem.click();

    await expect.poll(() => getParam(frigateApp.page, "id")).toBe(review2.id);
    const selectedTimestamp = getParam(frigateApp.page, "timestamp");
    expect(selectedTimestamp).not.toBe(`front_door_${playbackTime}`);

    await frigateApp.page.reload();
    await frigateApp.page.waitForSelector("#pageRoot");
    await expect(detailItem).toBeVisible({ timeout: 10_000 });
    expect(getParam(frigateApp.page, "id")).toBe(review2.id);
    expect(getParam(frigateApp.page, "timestamp")).toBe(selectedTimestamp);
  });

  test("selecting another event on the timeline persists after reload", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Side timeline is desktop-only");

    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );
    const after = playbackTime - 600;
    const before = now - 10;

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    const params = new URLSearchParams({
      id: review1.id,
      timestamp: `front_door_${playbackTime}`,
      tab: "timeline",
      cameras: "front_door",
      after: String(after),
      before: String(before),
    });

    await frigateApp.goto(`/review?${params.toString()}`);
    const segment = frigateApp.page
      .locator('.segment[data-event-id="review-2"]')
      .first();
    await expect(segment).toBeVisible({ timeout: 10_000 });
    await segment.click();

    await expect.poll(() => getParam(frigateApp.page, "id")).toBe(review2.id);
    const selectedTimestamp = getParam(frigateApp.page, "timestamp");
    expect(selectedTimestamp).not.toBeNull();
    expect(selectedTimestamp).not.toBe(`front_door_${playbackTime}`);

    await frigateApp.page.reload();
    await frigateApp.page.waitForSelector("#pageRoot");
    await expect(segment).toBeVisible({ timeout: 10_000 });
    expect(getParam(frigateApp.page, "id")).toBe(review2.id);
    expect(getParam(frigateApp.page, "timestamp")).toBe(selectedTimestamp);
  });

  test("ignores a stale snapshot timestamp for a newer selected review", async ({
    frigateApp,
  }) => {
    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );
    const after = playbackTime - 600;
    const before = now - 10;

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    const staleTimestamp = Math.floor(review1.start_time + 10);
    await frigateApp.page.addInitScript(
      ({ key, value }) => {
        if (!sessionStorage.getItem("__stale_seeded")) {
          sessionStorage.setItem(key, value);
          sessionStorage.setItem("__stale_seeded", "1");
        }
      },
      {
        key: REVIEW_STATE_STORAGE_KEY,
        value: JSON.stringify({
          version: 1,
          camera: "front_door",
          reviewId: review2.id,
          timestamp: staleTimestamp,
          playing: true,
          timelineType: "detail",
        }),
      },
    );

    const params = new URLSearchParams({
      id: review2.id,
      timestamp: `front_door_${Math.floor(review2.start_time)}`,
      tab: "detail",
      cameras: "front_door",
      after: String(after),
      before: String(before),
    });
    await frigateApp.goto(`/review?${params.toString()}`);

    const detailItem = frigateApp.page.locator(
      '[data-review-id="review-review-2"]',
    );
    await expect(detailItem).toBeVisible({ timeout: 10_000 });
    await expect(detailItem).toHaveClass(/shadow-selected/);
    expect(getParam(frigateApp.page, "timestamp")).toBe(
      `front_door_${Math.floor(review2.start_time)}`,
    );
    expect(getParam(frigateApp.page, "id")).toBe(review2.id);
  });

  test("keeps the latest selection after rapid switching and immediate reload", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Right-side event list is desktop-only");

    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );
    const after = playbackTime - 600;
    const before = now - 10;

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    const params = new URLSearchParams({
      id: review1.id,
      timestamp: `front_door_${playbackTime}`,
      tab: "events",
      cameras: "front_door",
      after: String(after),
      before: String(before),
    });
    await frigateApp.goto(`/review?${params.toString()}`);
    const card1 = frigateApp.page.locator('[data-review-id="review-1"]');
    const card2 = frigateApp.page.locator('[data-review-id="review-2"]');
    await expect(card2).toBeVisible({ timeout: 10_000 });

    await card2.click();
    await card1.click();
    await card2.click();
    await frigateApp.page.reload();
    await frigateApp.page.waitForSelector("#pageRoot");
    await expect(card2).toBeVisible({ timeout: 10_000 });
    expect(getParam(frigateApp.page, "id")).toBe(review2.id);
  });

  test("entering from the event list and switching events survives reload", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Right-side events panel is desktop-only");

    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    await frigateApp.goto("/review");
    const eventCards = frigateApp.page.locator(".review-item");
    await expect(eventCards.first()).toBeVisible({ timeout: 10_000 });
    await eventCards.first().click();

    await expect
      .poll(() => getParam(frigateApp.page, "id"))
      .toMatch(/^review-[12]$/);
    const firstId = getParam(frigateApp.page, "id");
    const secondId = firstId === review1.id ? review2.id : review1.id;
    const eventsToggle = frigateApp.page.getByRole("radio", {
      name: "Select events",
    });
    await eventsToggle.click();
    const secondCard = frigateApp.page.locator(
      `[data-review-id="${secondId}"]`,
    );
    await expect(secondCard).toBeVisible({ timeout: 10_000 });
    await secondCard.click();

    await expect.poll(() => getParam(frigateApp.page, "id")).toBe(secondId);

    await frigateApp.page.reload();
    await frigateApp.page.waitForSelector("#pageRoot");
    await expect(
      frigateApp.page.locator(`[data-review-id="${secondId}"]`),
    ).toBeVisible({ timeout: 10_000 });
    expect(getParam(frigateApp.page, "id")).toBe(secondId);
    expect(getParam(frigateApp.page, "tab")).toBe("events");
  });

  test("keeps the selected detail review after clicking its child event", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Side detail stream is desktop-only");

    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const eventTime = playbackTime + 10;
    const eventId = `${eventTime}.123456-abc123`;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = {
      ...makeReview(
        "review-2",
        "front_door",
        playbackTime + 90,
        playbackTime + 120,
      ),
      data: {
        audio: [],
        detections: [eventId],
        objects: ["person"],
        sub_labels: [],
        significant_motion_areas: [],
        zones: ["office"],
      },
    };
    const after = playbackTime - 600;
    const before = now - 10;

    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });
    await frigateApp.page.route("**/api/event_ids**", (route) =>
      route.fulfill({
        json: [
          {
            id: eventId,
            camera: "front_door",
            label: "person",
            sub_label: null,
            start_time: eventTime,
            end_time: eventTime + 2,
            has_clip: true,
            has_snapshot: true,
            thumbnail: "/clips/front_door/review-2-thumb.jpg",
            data: {
              type: "object",
              score: 0.9,
              top_score: 0.9,
              box: [0.1, 0.1, 0.2, 0.2],
              region: [0, 0, 1, 1],
              zones: [],
              attributes: [],
            },
          },
        ],
      }),
    );

    const params = new URLSearchParams({
      id: review1.id,
      timestamp: `front_door_${playbackTime}`,
      tab: "detail",
      cameras: "front_door",
      after: String(after),
      before: String(before),
    });

    await frigateApp.goto(`/review?${params.toString()}`);
    const detailItem2 = frigateApp.page.locator(
      '[data-review-id="review-review-2"]',
    );
    await expect(detailItem2).toBeVisible({ timeout: 10_000 });
    await detailItem2.locator('[data-review-toggle="review-2"]').click();
    await detailItem2
      .getByText(/^person$/i)
      .first()
      .click();

    await expect.poll(() => getParam(frigateApp.page, "id")).toBe(review2.id);
    await expect
      .poll(() => getParam(frigateApp.page, "timestamp"))
      .toBe(`front_door_${Math.floor(eventTime)}`);

    await frigateApp.page.reload();
    await frigateApp.page.waitForSelector("#pageRoot");
    await expect(detailItem2).toBeVisible({ timeout: 10_000 });
    expect(getParam(frigateApp.page, "id")).toBe(review2.id);
    expect(getParam(frigateApp.page, "timestamp")).toBe(
      `front_door_${Math.floor(eventTime)}`,
    );
    await expect(detailItem2).toHaveClass(/shadow-selected/);
  });

  test("keeps the selected event when a new review arrives automatically", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Right-side events panel is desktop-only");

    const now = Math.floor(Date.now() / 1000);
    const playbackTime = now - 300;
    const review1 = makeReview(
      "review-1",
      "front_door",
      playbackTime,
      playbackTime + 30,
    );
    const review2 = makeReview(
      "review-2",
      "front_door",
      playbackTime + 90,
      playbackTime + 120,
    );
    const after = playbackTime - 600;
    const before = now - 10;

    const review3 = makeReview("review-3", "front_door", now - 5, now + 20);
    await frigateApp.installDefaults({ reviews: [review1, review2] });
    await installRecordingRoutes(frigateApp, playbackTime, {
      [review1.id]: review1,
      [review2.id]: review2,
    });

    const params = new URLSearchParams({
      id: review1.id,
      timestamp: `front_door_${playbackTime}`,
      tab: "events",
      cameras: "front_door",
      after: String(after),
      before: String(before),
    });
    await frigateApp.goto(`/review?${params.toString()}`);
    const card2 = frigateApp.page.locator('[data-review-id="review-2"]');
    await expect(card2).toBeVisible({ timeout: 10_000 });
    await card2.click();
    await expect.poll(() => getParam(frigateApp.page, "id")).toBe(review2.id);
    await expect(card2.locator("img")).toHaveClass(/outline-selected/);

    frigateApp.ws.sendReview({ type: "new", after: review3 });
    await expect(
      frigateApp.page.locator('[data-review-id="review-3"]'),
    ).toBeVisible({ timeout: 10_000 });

    expect(getParam(frigateApp.page, "id")).toBe(review2.id);
    await expect(card2).toBeVisible();
    await expect(card2.locator("img")).toHaveClass(/outline-selected/);

    await frigateApp.page.reload();
    await frigateApp.page.waitForSelector("#pageRoot");
    await expect(
      frigateApp.page.locator('[data-review-id="review-2"]'),
    ).toBeVisible({ timeout: 10_000 });
    expect(getParam(frigateApp.page, "id")).toBe(review2.id);
  });
});
