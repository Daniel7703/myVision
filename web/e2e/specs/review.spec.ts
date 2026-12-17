/**
 * Review/Events page tests -- CRITICAL tier.
 *
 * Severity tabs, filter popovers, calendar, show-reviewed toggle,
 * timeline, and the nested-overlay regression migrated from
 * radix-overlay-regressions.spec.ts.
 */

import { test, expect } from "../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import { BasePage } from "../pages/base.page";
import { ReviewPage } from "../pages/review.page";
import {
  expectBodyInteractive,
  waitForBodyInteractive,
} from "../helpers/overlay-interaction";

test.describe("Review — severity tabs @critical", () => {
  test("tabs render with Alerts default-on", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.alertsTab).toBeVisible({ timeout: 10_000 });
    await expect(review.detectionsTab).toBeVisible();
    await expect(review.motionTab).toBeVisible();
    await expect(review.alertsTab).toHaveAttribute("data-state", "on");
  });

  test("clicking Detections flips data-state", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.alertsTab).toBeVisible({ timeout: 10_000 });
    await review.detectionsTab.click();
    await expect(review.detectionsTab).toHaveAttribute("data-state", "on");
    await expect(review.alertsTab).toHaveAttribute("data-state", "off");
  });

  test("clicking Motion flips data-state", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.alertsTab).toBeVisible({ timeout: 10_000 });
    await review.motionTab.click();
    await expect(review.motionTab).toHaveAttribute("data-state", "on");
  });

  test("switching back to Alerts works", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await review.detectionsTab.click();
    await expect(review.detectionsTab).toHaveAttribute("data-state", "on");
    await review.alertsTab.click();
    await expect(review.alertsTab).toHaveAttribute("data-state", "on");
  });

  test("switching tabs updates active data-state (client-side filter)", async ({
    frigateApp,
  }) => {
    // The severity tabs filter the already-fetched review data client-side;
    // they do not trigger a new /api/review network request. This test
    // verifies the state-change assertion that the tab switch takes effect.
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.alertsTab).toBeVisible({ timeout: 10_000 });
    await expect(review.alertsTab).toHaveAttribute("data-state", "on");
    await review.detectionsTab.click();
    await expect(review.detectionsTab).toHaveAttribute("data-state", "on");
    await expect(review.alertsTab).toHaveAttribute("data-state", "off");
  });
});

test.describe("Review — filters (desktop) @critical", () => {
  test.skip(
    ({ frigateApp }) => frigateApp.isMobile,
    "Filter bar differs on mobile",
  );

  test("Cameras popover lists configured camera names", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, true);
    await expect(review.camerasFilterTrigger).toBeVisible({ timeout: 5_000 });
    await review.camerasFilterTrigger.click();
    await expect(review.filterOverlay).toBeVisible({ timeout: 3_000 });
    await expect(frigateApp.page.getByText("Front Door")).toBeVisible();
  });

  test("Cameras popover omits a camera disabled in config", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      config: {
        cameras: {
          backyard: {
            enabled_in_config: false,
          },
        },
      },
    });
    await frigateApp.goto("/review");

    const review = new ReviewPage(frigateApp.page, true);
    await review.camerasFilterTrigger.click();
    const overlay = review.filterOverlay;
    await expect(overlay).toBeVisible({ timeout: 3_000 });
    await expect(overlay.getByText("Front Door")).toBeVisible();
    await expect(overlay.getByText("Backyard")).toHaveCount(0);
  });

  test("Cameras popover keeps a config-enabled camera that is paused at runtime", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      config: {
        cameras: {
          backyard: {
            enabled_in_config: true,
            enabled: false,
          },
        },
      },
    });
    await frigateApp.goto("/review");

    const review = new ReviewPage(frigateApp.page, true);
    await review.camerasFilterTrigger.click();
    const overlay = review.filterOverlay;
    await expect(overlay).toBeVisible({ timeout: 3_000 });
    await expect(overlay.getByText("Backyard")).toBeVisible();
  });

  test("Cameras popover has no camera options when every camera is disabled", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      config: {
        cameras: {
          front_door: { enabled_in_config: false },
          backyard: { enabled_in_config: false },
          garage: { enabled_in_config: false },
        },
      },
    });
    await frigateApp.goto("/review");

    const review = new ReviewPage(frigateApp.page, true);
    await review.camerasFilterTrigger.click();
    const overlay = review.filterOverlay;
    await expect(overlay).toBeVisible({ timeout: 3_000 });
    await expect(overlay.getByText("Front Door")).toHaveCount(0);
    await expect(overlay.getByText("Backyard")).toHaveCount(0);
    await expect(overlay.getByText("Garage")).toHaveCount(0);
  });

  test("a shared recording link falls back from a disabled camera", async ({
    frigateApp,
  }) => {
    const playbackTime = Math.floor(Date.now() / 1000) - 300;
    await frigateApp.installDefaults({
      config: {
        cameras: {
          backyard: {
            enabled_in_config: false,
          },
        },
      },
    });

    const summaryCameras: string[] = [];
    await frigateApp.page.route("**/api/recordings/summary**", (route) => {
      const url = new URL(route.request().url());
      summaryCameras.push(url.searchParams.get("cameras") ?? "");
      return route.fulfill({ json: {} });
    });
    await frigateApp.page.route("**/api/*/recordings**", (route) =>
      route.fulfill({ json: [] }),
    );
    await frigateApp.page.route("**/api/recordings/unavailable**", (route) =>
      route.fulfill({ json: [] }),
    );
    await frigateApp.page.route("**/api/*/recordings/coverage**", (route) =>
      route.fulfill({
        json: {
          spans: [
            {
              start_time: playbackTime - 3600,
              end_time: playbackTime + 600,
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

    await frigateApp.goto(`/review?timestamp=backyard_${playbackTime}`);

    await expect.poll(() => summaryCameras).toContain("front_door");
  });

  test("closing the Cameras popover with Escape leaves body interactive", async ({
    frigateApp,
  }) => {
    // Migrated from radix-overlay-regressions.spec.ts.
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, true);
    await review.camerasFilterTrigger.click();
    await expect(review.filterOverlay).toBeVisible({ timeout: 3_000 });
    await frigateApp.page.keyboard.press("Escape");
    await expect(review.filterOverlay).not.toBeVisible({ timeout: 3_000 });
    await waitForBodyInteractive(frigateApp.page);
    await expectBodyInteractive(frigateApp.page);
  });

  test("Labels are shown inside the General Filter dialog", async ({
    frigateApp,
  }) => {
    // Labels are surfaced inside the "Filter" button's GeneralFilterContent
    // dialog, not as a standalone top-level button. We open that dialog and
    // confirm labels from the camera config are listed there.
    await frigateApp.goto("/review");
    const filterBtn = frigateApp.page
      .getByRole("button", { name: /^filter$/i })
      .first();
    await expect(filterBtn).toBeVisible({ timeout: 5_000 });
    await filterBtn.click();

    const overlay = frigateApp.page.locator(
      "[data-radix-popper-content-wrapper], [role='dialog']",
    );
    await expect(overlay.first()).toBeVisible({ timeout: 3_000 });
    // The default mock config for front_door tracks "person"
    await expect(overlay.first().getByText(/person/i)).toBeVisible();
    await frigateApp.page.keyboard.press("Escape");
  });

  test("Zones popover lists configured zones inside the General Filter dialog", async ({
    frigateApp,
  }) => {
    // Override config to guarantee a known zone on front_door.
    await frigateApp.installDefaults({
      config: {
        cameras: {
          front_door: {
            zones: {
              front_yard: { coordinates: "0.1,0.1,0.9,0.1,0.9,0.9,0.1,0.9" },
            },
          },
        },
      },
    });
    await frigateApp.goto("/review");
    const filterBtn = frigateApp.page
      .getByRole("button", { name: /^filter$/i })
      .first();
    await expect(filterBtn).toBeVisible({ timeout: 5_000 });
    await filterBtn.click();

    const overlay = frigateApp.page.locator(
      "[data-radix-popper-content-wrapper], [role='dialog']",
    );
    await expect(overlay.first()).toBeVisible({ timeout: 3_000 });
    await expect(overlay.first().getByText(/front.?yard/i)).toBeVisible();
    await frigateApp.page.keyboard.press("Escape");
  });

  test("Calendar trigger opens a date picker popover", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, true);
    await expect(review.calendarTrigger).toBeVisible({ timeout: 5_000 });
    await review.calendarTrigger.click();

    // react-day-picker v9 renders a role="grid" calendar with day cells
    // as buttons inside gridcells (e.g. "Wednesday, April 1st, 2026").
    // The calendar is placed directly in the DOM (not always inside a
    // Radix popper wrapper), so scope by the grid role instead.
    const calendarGrid = frigateApp.page.locator('[role="grid"]').first();
    await expect(calendarGrid).toBeVisible({ timeout: 3_000 });
    const dayButton = calendarGrid.locator('[role="gridcell"] button').first();
    await expect(dayButton).toBeVisible({ timeout: 3_000 });
    await frigateApp.page.keyboard.press("Escape");
  });

  test("Show Reviewed switch flips its checked state", async ({
    frigateApp,
  }) => {
    // "Show Reviewed" is a Radix Switch (role=switch), not a button.
    // It filters review data client-side; it does not trigger a new
    // /api/review network request. Verify the switch state toggles.
    await frigateApp.goto("/review");
    const showReviewedSwitch = frigateApp.page.getByRole("switch", {
      name: /show reviewed/i,
    });
    await expect(showReviewedSwitch).toBeVisible({ timeout: 5_000 });

    // Record initial checked state and click to toggle
    const initialChecked =
      await showReviewedSwitch.getAttribute("aria-checked");
    await showReviewedSwitch.click();
    const flippedChecked = initialChecked === "true" ? "false" : "true";
    await expect(showReviewedSwitch).toHaveAttribute(
      "aria-checked",
      flippedChecked,
    );
  });
});

test.describe("Review — timeline (desktop) @critical", () => {
  test.skip(
    ({ frigateApp }) => frigateApp.isMobile,
    "Timeline not shown on mobile",
  );

  test("timeline renders time markers", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    await expect
      .poll(
        async () => (await frigateApp.page.textContent("#pageRoot")) ?? "",
        { timeout: 10_000 },
      )
      .toMatch(/[AP]M|\d+:\d+/);
  });
});

test.describe("Review — mobile @critical @mobile", () => {
  test.skip(({ frigateApp }) => !frigateApp.isMobile, "Mobile-only");

  test("severity tabs render on mobile", async ({ frigateApp }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, false);
    await expect(review.alertsTab).toBeVisible({ timeout: 10_000 });
    await expect(review.detectionsTab).toBeVisible();
  });

  test("back navigation returns to Live", async ({ frigateApp }) => {
    await frigateApp.goto("/");
    const base = new BasePage(frigateApp.page, false);
    await base.navigateTo("/review");
    await expect(frigateApp.page).toHaveURL(/\/review/);
    await base.navigateTo("/");
    await expect(frigateApp.page).toHaveURL(/\/$/);
  });
});

test.describe("Review select all @high @mobile", () => {
  // Three unreviewed alerts so that selecting one item leaves more to select.
  const now = Date.now() / 1000;
  const selectAllReviews = Array.from({ length: 3 }, (_, i) => ({
    id: `select-all-review-${i}`,
    camera: "front_door",
    start_time: now - 600 - i * 300,
    end_time: now - 580 - i * 300,
    has_been_reviewed: false,
    severity: "alert",
    thumb_path: `/clips/front_door/select-all-review-${i}-thumb.jpg`,
    data: {
      audio: [],
      detections: [`person-${i}`],
      objects: ["person"],
      sub_labels: [],
      significant_motion_areas: [],
      zones: ["front_yard"],
    },
  }));

  test.beforeEach(async ({ frigateApp }) => {
    await frigateApp.page.route(/\/api\/review(\?|$)/, (route) =>
      route.fulfill({ json: selectAllReviews }),
    );
    await frigateApp.page.route(/\/api\/review\/summary/, (route) =>
      route.fulfill({
        json: {
          last24Hours: {
            reviewed_alert: 0,
            reviewed_detection: 0,
            total_alert: selectAllReviews.length,
            total_detection: 0,
          },
        },
      }),
    );
  });

  test("mobile action group selects every review item", async ({
    frigateApp,
  }) => {
    test.skip(!frigateApp.isMobile, "Mobile-only");

    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, false);
    const thumbnail = review.reviewItems.first().locator("img").first();
    await expect(thumbnail).toBeVisible({ timeout: 10_000 });

    // The mobile project uses an iOS user agent, where a long press
    // (touchstart held past the use-contextmenu delay) starts selection.
    await thumbnail.dispatchEvent("touchstart");
    await expect(frigateApp.page.getByText(/1.*selected/i)).toBeVisible({
      timeout: 5_000,
    });

    const selectAll = frigateApp.page.getByText("All", { exact: true });
    await expect(selectAll).toBeVisible();
    await selectAll.click();

    await expect(frigateApp.page.getByText(/3.*selected/i)).toBeVisible();
    // Nothing is left to select, so the control goes away.
    await expect(selectAll).toHaveCount(0);
  });

  test("desktop action group has no select all control", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Desktop-only");

    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, true);
    await expect(review.reviewItems.first()).toBeVisible({ timeout: 10_000 });

    // PreviewThumbnailPlayer reads e.metaKey to start multi-select.
    await review.reviewItems.first().click({ modifiers: ["Meta"] });
    await expect(frigateApp.page.getByText(/1.*selected/i)).toBeVisible({
      timeout: 5_000,
    });

    await expect(frigateApp.page.getByText("All", { exact: true })).toHaveCount(
      0,
    );
  });
});

test.describe("Review bulk marking @high", () => {
  const now = Date.now() / 1000;
  const activeReview = {
    id: "bulk-active-alert",
    camera: "front_door",
    start_time: now - 60,
    end_time: null,
    has_been_reviewed: false,
    severity: "alert",
    thumb_path: "/clips/front_door/bulk-active-alert-thumb.jpg",
    data: {
      audio: [],
      detections: ["person-active"],
      objects: ["person"],
      sub_labels: [],
      significant_motion_areas: [],
      zones: ["front_yard"],
    },
  };
  const endedReviews = Array.from({ length: 2 }, (_, i) => ({
    ...activeReview,
    id: `bulk-ended-alert-${i}`,
    start_time: now - 600 - i * 300,
    end_time: now - 580 - i * 300,
    thumb_path: `/clips/front_door/bulk-ended-alert-${i}-thumb.jpg`,
    data: {
      ...activeReview.data,
      detections: [`person-ended-${i}`],
    },
  }));

  let currentReviews: Array<typeof activeReview>;
  let reviewedIds: Set<string>;

  test.beforeEach(async ({ frigateApp }) => {
    currentReviews = [];
    reviewedIds = new Set();

    await frigateApp.page.route(/\/api\/review\/summary/, (route) =>
      route.fulfill({
        json: {
          last24Hours: {
            reviewed_alert: reviewedIds.size,
            reviewed_detection: 0,
            total_alert: currentReviews.length,
            total_detection: 0,
          },
        },
      }),
    );
    await frigateApp.page.route(/\/api\/review(\?|$)/, (route) =>
      route.fulfill({
        json: currentReviews.map((review) =>
          reviewedIds.has(review.id)
            ? { ...review, has_been_reviewed: true }
            : review,
        ),
      }),
    );
    await frigateApp.page.route("**/api/reviews/viewed", async (route) => {
      const body = route.request().postDataJSON() as { ids: string[] };
      body.ids.forEach((id) => reviewedIds.add(id));
      await route.fulfill({ json: { success: true } });
    });
  });

  test("bulk mark only includes ended reviews", async ({ frigateApp }) => {
    currentReviews = [activeReview, ...endedReviews];

    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.reviewItems).toHaveCount(3, { timeout: 10_000 });

    const requestPromise = frigateApp.page.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        request.url().includes("/api/reviews/viewed"),
    );
    await frigateApp.page
      .getByRole("button", { name: "Mark these items as reviewed" })
      .click();
    const request = await requestPromise;
    const body = request.postDataJSON() as { ids: string[] };

    expect(body.ids.sort()).toEqual(
      endedReviews.map((review) => review.id).sort(),
    );
    expect(body.ids).not.toContain(activeReview.id);
    await expect(review.reviewItems).toHaveCount(1, { timeout: 10_000 });
  });

  test("active review bulk shortcut sends no request", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Ctrl selection is desktop-only");
    currentReviews = [activeReview];

    const viewedRequests: string[] = [];
    frigateApp.page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        request.url().includes("/api/reviews/viewed")
      ) {
        viewedRequests.push(request.url());
      }
    });

    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, true);
    const activeItem = review.reviewItems.first();
    await expect(activeItem).toBeVisible({ timeout: 10_000 });

    await activeItem.click({ modifiers: ["Meta"] });
    await expect(frigateApp.page.getByText(/1.*selected/i)).toBeVisible({
      timeout: 5_000,
    });

    await frigateApp.page.keyboard.press("r");
    await expect(frigateApp.page.getByText(/1.*selected/i)).toBeHidden({
      timeout: 5_000,
    });

    expect(viewedRequests).toHaveLength(0);
    await expect(review.reviewItems).toHaveCount(1);
  });
});

test.describe("Review — AI analysis completion time @medium @mobile", () => {
  const NOW = Date.now() / 1000;
  const baseData = {
    audio: [],
    detections: ["person-1"],
    objects: ["person"],
    sub_labels: [],
    significant_motion_areas: [],
    zones: ["front_yard"],
    person_count: 1,
    person_zones: ["front_yard"],
  };
  const metadata = {
    title: "Package delivered",
    scene: "A delivery worker leaves a package at the front door.",
    confidence: 0.92,
    potential_threat_level: 0,
  };
  const reviews = [
    {
      id: "ai-completion",
      camera: "front_door",
      start_time: NOW - 600,
      end_time: NOW - 580,
      has_been_reviewed: false,
      severity: "alert",
      thumb_path: "/clips/front_door/ai-completion.jpg",
      data: {
        ...baseData,
        metadata: { ...metadata, generated_at: NOW },
      },
    },
    {
      id: "ai-completion-legacy",
      camera: "front_door",
      start_time: NOW - 900,
      end_time: NOW - 880,
      has_been_reviewed: false,
      severity: "alert",
      thumb_path: "/clips/front_door/ai-completion-legacy.jpg",
      data: {
        ...baseData,
        metadata: { ...metadata, title: "Legacy package delivered" },
      },
    },
  ];

  async function openTimelineSummary(page: Page, title: string) {
    const markers = page.locator('.segment [data-severity="3"]');
    await expect(markers.first()).toBeVisible({ timeout: 10_000 });

    for (let index = 0; index < (await markers.count()); index++) {
      await markers.nth(index).hover();
      const heading = page.getByText(title, { exact: true });
      const visible = await expect(heading)
        .toBeVisible({ timeout: 2_000 })
        .then(() => true)
        .catch(() => false);
      if (visible) {
        await heading.click();
        return;
      }
    }

    throw new Error(`Timeline summary not found for ${title}`);
  }

  test.beforeEach(async ({ frigateApp }) => {
    await frigateApp.page.route(/\/api\/review(\?|$)/, (route) =>
      route.fulfill({ json: reviews }),
    );
    await frigateApp.page.route(/\/api\/review\/summary/, (route) =>
      route.fulfill({
        json: {
          last24Hours: {
            reviewed_alert: 0,
            reviewed_detection: 0,
            total_alert: reviews.length,
            total_detection: 0,
          },
        },
      }),
    );
  });

  test("shows a localized completion time when metadata has one", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.reviewItems).toHaveCount(2, { timeout: 10_000 });

    await openTimelineSummary(frigateApp.page, "Package delivered");

    const completedAt = frigateApp.page.getByTestId(
      "genai-summary-completed-at",
    );
    await expect(completedAt).toContainText("Analysis completed");
    await expect(completedAt).toContainText(
      /\b\d{1,2}:\d{2}:\d{2}(?:\s?[AP]M)?\b/,
    );
    await expect(completedAt).not.toHaveText(/^Analysis completed\s*$/);
  });

  test("hides the completion time for legacy metadata", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/review");
    const review = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(review.reviewItems).toHaveCount(2, { timeout: 10_000 });

    await openTimelineSummary(frigateApp.page, "Legacy package delivered");
    await expect(
      frigateApp.page.getByText("AI Analysis", { exact: true }),
    ).toBeVisible();
    await expect(
      frigateApp.page.getByTestId("genai-summary-completed-at"),
    ).toHaveCount(0);
  });
});
