/**
 * Fast behavior triage video title tests.
 *
 * While a review is active in the recordings viewer, the fast triage title
 * is shown at the top of the video. A full GenAI summary title always wins,
 * and failed or all-clear triage results never add a video title.
 */

import { test, expect } from "../fixtures/frigate-test";
import { configFactory } from "../fixtures/mock-data/config";

const NOW = Date.now() / 1000;

type VideoTitleScenario = {
  title: string;
  fastTriage: Record<string, unknown>;
  summaryTitle?: string;
  expectedTitle?: string;
  legacyTimestamp?: boolean;
};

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

const scenarios: VideoTitleScenario[] = [
  {
    title: "shows the fast triage title and opens the dialog",
    fastTriage: {
      status: "success",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 7200,
      frames: 5,
      needs_review: true,
      title: "Fight at the entrance",
      behaviors: [
        {
          title: "Two people fighting near the entrance",
          confidence: 0.72,
          evidence: "Two people make repeated fast contact.",
        },
      ],
      summary: "Two people are fighting near the entrance.",
      score: 0.82,
      risk_level: 1,
      reason: null,
    },
    expectedTitle: "Fight at the entrance",
  },
  {
    title: "keeps the full GenAI summary title when both exist",
    fastTriage: {
      status: "success",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 7200,
      frames: 5,
      needs_review: true,
      title: "Fight at the entrance",
      behaviors: [
        {
          title: "Two people fighting near the entrance",
          confidence: 0.72,
          evidence: "Two people make repeated fast contact.",
        },
      ],
      summary: "Two people are fighting near the entrance.",
      score: 0.82,
      risk_level: 1,
      reason: null,
    },
    summaryTitle: "Two people at the front door",
  },
  {
    title: "does not show a title when no dangerous behavior was found",
    fastTriage: {
      status: "success",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 6100,
      frames: 5,
      needs_review: false,
      title: "People walking through the station",
      behaviors: [],
      summary: "People are walking normally through the station.",
      score: 0,
      risk_level: 0,
      reason: null,
    },
  },
  {
    title: "does not show a title when triage failed",
    fastTriage: {
      status: "failed",
      source: "preview",
      generated_at: NOW,
      elapsed_ms: 4300,
      frames: 4,
      needs_review: false,
      title: "Fight at the entrance",
      behaviors: [],
      summary: null,
      reason: "model_error",
    },
  },
  {
    title: "falls back to the summary title for legacy results",
    fastTriage: {
      status: "success",
      source: "preview",
      elapsed_ms: 5800,
      frames: 4,
      needs_review: true,
      behaviors: {
        possible_fight: {
          detected: true,
          confidence: 0.72,
          evidence: "Two people make repeated fast contact.",
        },
      },
      summary: "Historical fight result.",
      reason: null,
    },
    expectedTitle: "Historical fight result.",
    legacyTimestamp: true,
  },
];

function reviewFor(scenario: VideoTitleScenario) {
  return {
    id: `video-title-${scenarios.indexOf(scenario)}`,
    camera: "front_door",
    start_time: NOW - 700,
    end_time: NOW - 500,
    has_been_reviewed: false,
    severity: "alert",
    thumb_path: `/clips/front_door/video-title-${scenarios.indexOf(scenario)}.jpg`,
    data: {
      ...baseData,
      fast_triage: scenario.fastTriage,
      ...(scenario.summaryTitle
        ? { metadata: { title: scenario.summaryTitle } }
        : {}),
    },
  };
}

// A second review keeps the list populated while the target review is selected.
function triggerReview() {
  return {
    id: "video-title-trigger",
    camera: "front_door",
    start_time: NOW - 600,
    end_time: NOW - 580,
    has_been_reviewed: false,
    severity: "alert",
    thumb_path: "/clips/front_door/video-title-trigger.jpg",
    data: { ...baseData },
  };
}

async function openRecording(
  frigateApp: { page: import("@playwright/test").Page },
  scenario: VideoTitleScenario,
) {
  const review = reviewFor(scenario);
  const trigger = triggerReview();

  await frigateApp.page.route(/\/api\/review(\?|$)/, (route) =>
    route.fulfill({ json: [review, trigger] }),
  );
  await frigateApp.page.route(/\/api\/review\/summary/, (route) =>
    route.fulfill({
      json: {
        last24Hours: {
          reviewed_alert: 0,
          reviewed_detection: 0,
          total_alert: 1,
          total_detection: 0,
        },
      },
    }),
  );

  const config = configFactory({
    cameras: {
      front_door: {
        review: {
          genai: {
            enabled: true,
            enabled_in_config: true,
          },
        },
      },
    },
  });
  await frigateApp.page.route("**/api/config", (route) =>
    route.fulfill({ json: config }),
  );

  await frigateApp.goto("/review");
  // Open the target review itself so it is the explicitly selected review.
  const item = frigateApp.page.locator(
    `.review-item[data-start="${review.start_time}"]`,
  );
  await expect(item).toBeVisible({ timeout: 10_000 });
  await item.click();

  await expect(
    frigateApp.page.getByRole("button", { name: "Go back", exact: true }),
  ).toBeVisible({ timeout: 10_000 });
}

test.describe("Fast behavior triage video title @high @mobile", () => {
  for (const scenario of scenarios) {
    test(scenario.title, async ({ frigateApp }) => {
      await openRecording(frigateApp, scenario);

      const title = frigateApp.page.getByTestId("fast-triage-video-title");

      if (scenario.expectedTitle) {
        await expect(title).toBeVisible();
        await expect(title).toContainText(scenario.expectedTitle);
        await expect(title).toHaveCSS("position", "absolute");
        await expect(title).toHaveCSS("top", "32px");
        await expect(title).toHaveCSS("border-radius", "9999px");
        await expect(title).toHaveCSS("font-size", "14px");

        await title.click();
        await expect(
          frigateApp.page.getByTestId("fast-triage-dialog"),
        ).toBeVisible();
        const completedAt = frigateApp.page.getByTestId(
          "fast-triage-completed-at",
        );
        if (scenario.legacyTimestamp) {
          await expect(completedAt).toHaveCount(0);
        } else {
          await expect(completedAt).toContainText("Analysis completed");
        }
      } else if (scenario.summaryTitle) {
        await expect(title).toHaveCount(0);
        await expect(
          frigateApp.page.getByText(scenario.summaryTitle, { exact: true }),
        ).toBeVisible();
      } else {
        await expect(title).toHaveCount(0);
      }
    });
  }
});
