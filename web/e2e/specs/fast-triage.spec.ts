/**
 * Review fast behavior triage display tests.
 *
 * The fast triage result is independent of the full GenAI summary and must
 * never change Review severity. Each status gets its own chip and dialog
 * state so a timeout or failure cannot masquerade as a successful check.
 */

import { test, expect } from "../fixtures/frigate-test";
import { configFactory } from "../fixtures/mock-data/config";
import { ReviewPage } from "../pages/review.page";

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

const fightBehaviors = [
  {
    title: "Two people fighting near the entrance",
    confidence: 0.72,
    evidence: "Two people make repeated fast contact.",
  },
];

const multipleBehaviors = [
  {
    title: "Crowd pushing at the fare gate",
    confidence: 0.86,
    evidence: "A dense group pushes through the fare gate.",
  },
  {
    title: "Smoke rising beside the platform",
    confidence: 0.64,
    evidence: "Grey smoke rises from a bin beside the platform.",
  },
];

const legacyFightBehaviors = {
  possible_fall: {
    detected: false,
    confidence: 0.05,
    evidence: "No fall visible.",
  },
  possible_fight: {
    detected: true,
    confidence: 0.72,
    evidence: "Two people make repeated fast contact.",
  },
  possible_climb: {
    detected: false,
    confidence: 0.05,
    evidence: "No fence interaction visible.",
  },
  possible_fare_evasion: {
    detected: false,
    confidence: 0.05,
    evidence: "No fare gate visible.",
  },
};

const legacyClearBehaviors = {
  possible_fall: {
    detected: false,
    confidence: 0.05,
    evidence: "No fall visible.",
  },
  possible_fight: {
    detected: false,
    confidence: 0.05,
    evidence: "No physical contact visible.",
  },
  possible_climb: {
    detected: false,
    confidence: 0.05,
    evidence: "No fence interaction visible.",
  },
  possible_fare_evasion: {
    detected: false,
    confidence: 0.05,
    evidence: "No fare gate visible.",
  },
};

type FastTriageStatus =
  "success" | "timeout" | "failed" | "unavailable" | "skipped";

type Scenario = {
  title: string;
  status: FastTriageStatus;
  needsReview: boolean;
  result: Record<string, unknown>;
  expectedText: string[];
  expectedChipText: string;
  expectedTitle?: string;
  expectedDescription?: string;
  expectedScore?: string;
  expectedRisk?: string;
};

const scenarios: Scenario[] = [
  {
    title: "success with a dangerous behavior needs review",
    status: "success",
    needsReview: true,
    result: {
      status: "success",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 7200,
      frames: 5,
      needs_review: true,
      title: "Fight at the entrance",
      behaviors: fightBehaviors,
      summary: "Two people are fighting near the entrance.",
      score: 0.82,
      risk_level: 1,
      reason: null,
    },
    expectedTitle: "Fight at the entrance",
    expectedChipText: "Fight at the entrance",
    expectedDescription: "Two people are fighting near the entrance.",
    expectedScore: "82%",
    expectedRisk: "Suspicious",
    expectedText: [
      "Title",
      "Fight at the entrance",
      "Description",
      "Two people are fighting near the entrance.",
      "Score",
      "82%",
      "Concerns",
      "Suspicious",
    ],
  },
  {
    title: "success uses the overall score and risk level",
    status: "success",
    needsReview: true,
    result: {
      status: "success",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 6900,
      frames: 5,
      needs_review: true,
      title: "Crowd pushing through the fare gate",
      behaviors: multipleBehaviors,
      summary: "A crowd is pushing through the fare gate while smoke rises.",
      score: 0.88,
      risk_level: 2,
      reason: null,
    },
    expectedTitle: "Crowd pushing through the fare gate",
    expectedChipText: "Crowd pushing through the fare gate",
    expectedDescription:
      "A crowd is pushing through the fare gate while smoke rises.",
    expectedScore: "88%",
    expectedRisk: "Serious",
    expectedText: [
      "Title",
      "Crowd pushing through the fare gate",
      "Description",
      "A crowd is pushing through the fare gate while smoke rises.",
      "Score",
      "88%",
      "Concerns",
      "Serious",
    ],
  },
  {
    title: "success with only normal activity is not a confirmation",
    status: "success",
    needsReview: false,
    result: {
      status: "success",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 6100,
      frames: 4,
      needs_review: false,
      title: "People walking through the station",
      behaviors: [],
      summary: "No dangerous behavior or phenomenon was observed.",
      score: 0,
      risk_level: 0,
      reason: null,
    },
    expectedTitle: "People walking through the station",
    expectedChipText: "No dangerous behavior",
    expectedDescription: "No dangerous behavior or phenomenon was observed.",
    expectedScore: "0%",
    expectedRisk: "None",
    expectedText: [
      "Title",
      "People walking through the station",
      "Description",
      "No dangerous behavior or phenomenon was observed.",
      "Score",
      "0%",
      "Concerns",
      "None",
    ],
  },
  {
    title: "legacy four-field results fall back to a score and risk level",
    status: "success",
    needsReview: true,
    result: {
      status: "success",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 5800,
      frames: 4,
      needs_review: true,
      behaviors: legacyFightBehaviors,
      summary: "Historical fight result.",
      reason: null,
    },
    expectedTitle: "Historical fight result.",
    expectedChipText: "Historical fight result.",
    expectedDescription: "Historical fight result.",
    expectedScore: "72%",
    expectedRisk: "Suspicious",
    expectedText: [
      "Title",
      "Description",
      "Score",
      "72%",
      "Concerns",
      "Suspicious",
    ],
  },
  {
    title: "legacy clear results fall back to normal",
    status: "success",
    needsReview: false,
    result: {
      status: "success",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 5600,
      frames: 4,
      needs_review: false,
      behaviors: legacyClearBehaviors,
      summary: "Historical clear result.",
      reason: null,
    },
    expectedTitle: "Historical clear result.",
    expectedChipText: "No dangerous behavior",
    expectedDescription: "Historical clear result.",
    expectedScore: "0%",
    expectedRisk: "None",
    expectedText: ["Title", "Description", "Score", "0%", "Concerns", "None"],
  },
  {
    title: "success without a title falls back to the first behavior",
    status: "success",
    needsReview: true,
    result: {
      status: "success",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 6000,
      frames: 4,
      needs_review: true,
      behaviors: [
        {
          title: "Person climbing the fence",
          confidence: 0.66,
          evidence: "A person climbs the fence.",
        },
      ],
      summary: null,
      score: 0.66,
      risk_level: 1,
      reason: null,
    },
    expectedTitle: "Person climbing the fence",
    expectedChipText: "Person climbing the fence",
    expectedDescription: "A person climbs the fence.",
    expectedScore: "66%",
    expectedRisk: "Suspicious",
    expectedText: [
      "Title",
      "Description",
      "Score",
      "66%",
      "Concerns",
      "Suspicious",
    ],
  },
  {
    title: "timeout keeps the review unchanged",
    status: "timeout",
    needsReview: false,
    expectedChipText: "Timed out",
    result: {
      status: "timeout",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 12000,
      frames: 0,
      needs_review: false,
      summary: null,
      reason: "deadline_exceeded",
    },
    expectedText: [
      "Status",
      "Timed out",
      "Details",
      "Fast triage did not finish in time. The review is unchanged.",
      "Reason",
      "The model did not respond before the configured model timeout.",
    ],
  },
  {
    title: "failure keeps the review unchanged",
    status: "failed",
    needsReview: false,
    expectedChipText: "Failed",
    result: {
      status: "failed",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 4300,
      frames: 4,
      needs_review: false,
      summary: null,
      reason: "model_error",
    },
    expectedText: [
      "Status",
      "Failed",
      "Details",
      "Fast triage could not complete. The review is unchanged.",
      "Reason",
      "The model request failed.",
    ],
  },
  {
    title: "unavailable explains the missing model",
    status: "unavailable",
    needsReview: false,
    expectedChipText: "Unavailable",
    result: {
      status: "unavailable",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 0,
      frames: 0,
      needs_review: false,
      summary: null,
      reason: "no_descriptions_model",
    },
    expectedText: [
      "Status",
      "Unavailable",
      "Details",
      "Fast triage is enabled but no descriptions model is available.",
      "Reason",
      "No descriptions model is configured for this camera.",
    ],
  },
  {
    title: "skipped explains the missing preview frames",
    status: "skipped",
    needsReview: false,
    expectedChipText: "Skipped",
    result: {
      status: "skipped",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 4000,
      frames: 3,
      needs_review: false,
      summary: null,
      reason: "insufficient_frames",
    },
    expectedText: [
      "Status",
      "Skipped",
      "Details",
      "Fast triage was skipped because there were not enough preview frames.",
      "Reason",
      "Not enough preview frames were available within the wait window.",
    ],
  },
];

const reviews = scenarios.map((scenario, index) => ({
  id: `fast-triage-${scenario.status}-${scenario.needsReview ? "needs" : "clear"}-${index}`,
  camera: "front_door",
  start_time: NOW - 600 - index * 300,
  end_time: NOW - 580 - index * 300,
  has_been_reviewed: false,
  severity: "alert",
  thumb_path: `/clips/front_door/fast-triage-${index}-thumb.jpg`,
  data: {
    ...baseData,
    fast_triage: scenario.result,
  },
}));

function makeFastTriageReview(
  id: string,
  startTime: number,
  options: { generatedAt?: unknown; omitGeneratedAt?: boolean } = {},
) {
  const review = JSON.parse(
    JSON.stringify(reviews[0]),
  ) as (typeof reviews)[number];
  const fastTriage = review.data.fast_triage as Record<string, unknown>;
  review.id = id;
  review.start_time = startTime;
  review.end_time = startTime + 20;
  if (options.omitGeneratedAt) {
    delete fastTriage.generated_at;
  } else if ("generatedAt" in options) {
    fastTriage.generated_at = options.generatedAt;
  }
  return review;
}

test.describe("Review fast behavior triage @high @mobile", () => {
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

  for (const scenario of scenarios) {
    test(scenario.title, async ({ frigateApp }) => {
      const reviewPage = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
      const reviewRecord = reviews[scenarios.indexOf(scenario)];
      await frigateApp.goto("/review");
      await expect(reviewPage.reviewItems).toHaveCount(reviews.length, {
        timeout: 10_000,
      });

      const item = frigateApp.page.locator(
        `.review-item[data-start="${reviewRecord.start_time}"]`,
      );
      const chip = item.getByTestId("fast-triage-chip");

      // A fast triage result never changes alert severity or review counts.
      await expect(reviewPage.alertsTab).toContainText(String(reviews.length));
      await expect(reviewPage.detectionsTab).toContainText(/0/);
      await expect(chip).toBeVisible();
      await expect(chip).toContainText(scenario.expectedChipText);
      await chip.click();

      const dialog = frigateApp.page.getByTestId("fast-triage-dialog");
      await expect(dialog).toBeVisible();
      await expect(
        dialog.getByText("Fast behavior triage", { exact: true }),
      ).toBeVisible();

      if (scenario.status === "success") {
        await expect(dialog.getByTestId("fast-triage-title")).toContainText(
          scenario.expectedTitle!,
        );
        await expect(
          dialog.getByTestId("fast-triage-description"),
        ).toContainText(scenario.expectedDescription!);
        await expect(dialog.getByTestId("fast-triage-score")).toContainText(
          scenario.expectedScore!,
        );
        await expect(
          dialog.getByTestId("fast-triage-risk-level"),
        ).toContainText(scenario.expectedRisk!);
        await expect(
          dialog.getByTestId("fast-triage-risk-level"),
        ).not.toHaveText(/^[0-2]$/);
        await expect(dialog.getByTestId("fast-triage-status")).toHaveCount(0);
        await expect(
          dialog.locator('[data-testid^="fast-triage-behavior-"]'),
        ).toHaveCount(0);
      }

      for (const text of scenario.expectedText) {
        await expect(dialog.getByText(text, { exact: true })).toBeVisible();
      }

      const completedAt = dialog.getByTestId("fast-triage-completed-at");
      await expect(completedAt).toContainText("Analysis completed");
      await expect(completedAt).toContainText(
        /\b\d{1,2}:\d{2}:\d{2}(?:\s?[AP]M)?\b/,
      );
      await expect(completedAt).not.toHaveText(/^Analysis completed\s*$/);

      // Results are hints, not identity claims or confirmed events.
      await expect(dialog).not.toContainText(
        /identified person|person identified|confirmed (fall|fight|climb|fare evasion)/i,
      );
      await expect(dialog).not.toContainText(
        "This is an early hint, not a confirmed event. It does not change alert severity, and the full summary still runs when the review ends.",
      );

      await expect(item.locator(".review-item-ring")).toBeVisible();
      await expect(reviewPage.alertsTab).toContainText(String(reviews.length));
      await expect(reviewPage.detectionsTab).toContainText(/0/);
      await expect(chip).toHaveAttribute("data-status", scenario.status);
      await expect(chip).toHaveAttribute(
        "data-needs-review",
        String(scenario.needsReview),
      );
    });
  }

  test("risk level follows the selected UI language", async ({
    frigateApp,
  }) => {
    await frigateApp.page.addInitScript(() => {
      window.localStorage.setItem("frigate-ui-language", "zh-CN");
    });

    const reviewRecord = reviews[0];
    await frigateApp.goto("/review");

    const item = frigateApp.page.locator(
      `.review-item[data-start="${reviewRecord.start_time}"]`,
    );
    await expect(item).toBeVisible({ timeout: 10_000 });

    await item.getByTestId("fast-triage-chip").click();

    const dialog = frigateApp.page.getByTestId("fast-triage-dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByTestId("fast-triage-risk-level")).toContainText(
      "风险等级",
    );
    await expect(dialog.getByTestId("fast-triage-risk-level")).toContainText(
      "可疑",
    );
    await expect(
      dialog.getByTestId("fast-triage-risk-level"),
    ).not.toContainText("需要核查");

    const completedAt = dialog.getByTestId("fast-triage-completed-at");
    await expect(completedAt).toContainText("分析完成时间");
    await expect(completedAt).toContainText(/\d{1,2}:\d{2}:\d{2}/);
  });

  test("shows completion time to the second in the configured timezone and 24-hour format", async ({
    frigateApp,
  }) => {
    const generatedAt = Date.UTC(2026, 0, 2, 3, 4, 5) / 1000;
    const review = makeFastTriageReview("fast-triage-24h", NOW - 600, {
      generatedAt,
    });

    await frigateApp.page.addInitScript(() => {
      window.localStorage.setItem("frigate-ui-language", "zh-CN");
    });
    await frigateApp.page.route("**/api/config", (route) =>
      route.fulfill({
        json: configFactory({
          ui: { timezone: "Asia/Shanghai", time_format: "24hour" },
        }),
      }),
    );
    await frigateApp.page.route(/\/api\/review(\?|$)/, (route) =>
      route.fulfill({ json: [review] }),
    );

    await frigateApp.goto("/review");
    const item = frigateApp.page.locator(
      `.review-item[data-start="${review.start_time}"]`,
    );
    await expect(item).toBeVisible({ timeout: 10_000 });
    await item.getByTestId("fast-triage-chip").click();

    const completedAt = frigateApp.page
      .getByTestId("fast-triage-dialog")
      .getByTestId("fast-triage-completed-at");
    await expect(completedAt).toContainText("分析完成时间");
    await expect(completedAt).toContainText("11:04:05");
    await expect(completedAt).not.toContainText(/上午|下午|AM|PM/i);
  });

  test("shows completion seconds in 12-hour format", async ({ frigateApp }) => {
    const generatedAt = Date.UTC(2026, 0, 2, 15, 4, 5) / 1000;
    const review = makeFastTriageReview("fast-triage-12h", NOW - 600, {
      generatedAt,
    });

    await frigateApp.page.route("**/api/config", (route) =>
      route.fulfill({
        json: configFactory({
          ui: { timezone: "UTC", time_format: "12hour" },
        }),
      }),
    );
    await frigateApp.page.route(/\/api\/review(\?|$)/, (route) =>
      route.fulfill({ json: [review] }),
    );

    await frigateApp.goto("/review");
    const item = frigateApp.page.locator(
      `.review-item[data-start="${review.start_time}"]`,
    );
    await expect(item).toBeVisible({ timeout: 10_000 });
    await item.getByTestId("fast-triage-chip").click();

    const completedAt = frigateApp.page
      .getByTestId("fast-triage-dialog")
      .getByTestId("fast-triage-completed-at");
    await expect(completedAt).toContainText("Analysis completed");
    await expect(completedAt).toContainText(/3:04:05\s?PM/i);
  });

  test("hides completion time when generated_at is missing or non-finite", async ({
    frigateApp,
  }) => {
    const missingReview = makeFastTriageReview(
      "fast-triage-missing",
      NOW - 600,
      { omitGeneratedAt: true },
    );
    const nonFiniteReview = makeFastTriageReview(
      "fast-triage-infinity",
      NOW - 900,
      { generatedAt: "__INFINITY__" },
    );
    const rawBody = JSON.stringify([missingReview, nonFiniteReview]).replace(
      '"__INFINITY__"',
      "1e999",
    );

    await frigateApp.page.route(/\/api\/review(\?|$)/, (route) =>
      route.fulfill({
        contentType: "application/json",
        body: rawBody,
      }),
    );

    await frigateApp.goto("/review");
    const reviewPage = new ReviewPage(frigateApp.page, !frigateApp.isMobile);
    await expect(reviewPage.reviewItems).toHaveCount(2, { timeout: 10_000 });

    for (const review of [missingReview, nonFiniteReview]) {
      const item = frigateApp.page.locator(
        `.review-item[data-start="${review.start_time}"]`,
      );
      await item.getByTestId("fast-triage-chip").click();
      const dialog = frigateApp.page.getByTestId("fast-triage-dialog");
      await expect(dialog).toBeVisible();
      await expect(dialog.getByTestId("fast-triage-title")).toContainText(
        "Fight at the entrance",
      );
      await expect(dialog.getByTestId("fast-triage-completed-at")).toHaveCount(
        0,
      );
      await frigateApp.page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
    }
  });
});
