/**
 * Tracked target selection from a paused recording -- HIGH tier.
 *
 * Covers the frozen-frame candidate picker: detection candidates, manual
 * fallback, stream degradation messaging, and the hand-off into the target
 * capture dialog.
 */

import type { Locator, Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect, type FrigateApp } from "../fixtures/frigate-test";
import { PLACEHOLDER_PNG } from "../helpers/api-mocker";

const __dirname = dirname(fileURLToPath(import.meta.url));
const FACE_SAMPLE_PNG = readFileSync(
  resolve(__dirname, "../../public/images/apple-touch-icon.png"),
);

const REVIEW_START = 1780659009;
const REVIEW_END = REVIEW_START + 60;
const COVERAGE_START = REVIEW_START - 3600;
const COVERAGE_END = REVIEW_START + 600;
const COVERAGE_DURATION_MS = (COVERAGE_END - COVERAGE_START) * 1000;

const FACE_CANDIDATE = {
  kind: "face",
  box: [100, 100, 300, 340],
  normalized_box: [0.078, 0.139, 0.234, 0.472],
  selection_box: [60, 52, 340, 388],
  confidence: 0.91,
  score: 0.88,
  sharpness: 245.5,
  exposure: 0.55,
  crop_width: 280,
  crop_height: 336,
};

const PLATE_CANDIDATE = {
  kind: "plate",
  box: [600, 400, 800, 460],
  normalized_box: [0.469, 0.556, 0.625, 0.639],
  selection_box: [575, 392, 825, 468],
  confidence: 0.87,
  score: 0.83,
  sharpness: 180.2,
  exposure: 0.58,
  crop_width: 250,
  crop_height: 76,
};

const FACE_EVENT_HOST = {
  event_id: "person-event-1",
  label: "person",
  kind: "person",
  source: "event",
  box: [80, 80, 340, 380],
  approximate: false,
};

const PLATE_ONDEMAND_HOST = {
  event_id: null,
  label: "car",
  kind: "vehicle",
  source: "ondemand",
  box: [560, 360, 840, 500],
  approximate: true,
};

const WARNING_FACE_CANDIDATE = {
  kind: "face",
  box: [40, 100, 80, 140],
  normalized_box: [0.031, 0.139, 0.063, 0.194],
  selection_box: [32, 92, 88, 148],
  confidence: 0.8,
  score: 0.4,
  sharpness: 20,
  exposure: 0.5,
  crop_width: 56,
  crop_height: 56,
};

const BLOCKED_FACE_CANDIDATE = {
  kind: "face",
  box: [40, 100, 60, 120],
  normalized_box: [0.031, 0.139, 0.047, 0.167],
  selection_box: [36, 96, 64, 124],
  confidence: 0.7,
  score: 0.2,
  sharpness: 30,
  exposure: 0.5,
  crop_width: 28,
  crop_height: 28,
};

const REVIEW = {
  id: "review-alert-001",
  camera: "front_door",
  start_time: REVIEW_START + 0.365581,
  end_time: REVIEW_END + 0.365581,
  has_been_reviewed: false,
  severity: "alert",
  thumb_path: "/clips/front_door/review-alert-001-thumb.jpg",
  data: {
    audio: [],
    detections: ["person-abc123"],
    objects: ["person"],
    sub_labels: [],
    significant_motion_areas: [],
    zones: ["front_yard"],
  },
};

type SelectionOptions = {
  streamType?: "main" | "sub";
  candidates?: Record<string, unknown>[];
  frames?: Record<string, unknown>[];
  candidateStatus?: number;
  unavailableTypes?: string[];
  snapshotBody?: Buffer;
};

async function installSelectionMocks(
  frigateApp: FrigateApp,
  options: SelectionOptions,
) {
  const page = frigateApp.page;

  await page.addInitScript((startTime) => {
    if (!window.location.pathname.startsWith("/review")) {
      return;
    }

    const state = (window.history.state ?? {}) as {
      usr?: Record<string, unknown>;
    };
    window.history.replaceState(
      {
        ...state,
        usr: {
          ...(state.usr ?? {}),
          recording: {
            camera: "front_door",
            startTime,
            selectTarget: true,
          },
        },
      },
      "",
    );
  }, REVIEW_START);

  await page.addInitScript(() => {
    const proto = HTMLVideoElement.prototype;

    Object.defineProperty(proto, "readyState", {
      configurable: true,
      get: () => 4,
    });
    Object.defineProperty(proto, "videoWidth", {
      configurable: true,
      get: () => 1280,
    });
    Object.defineProperty(proto, "videoHeight", {
      configurable: true,
      get: () => 720,
    });

    proto.play = () => Promise.resolve();
    proto.pause = function pause() {
      const owner = window as unknown as { __frigatePauseCount?: number };
      owner.__frigatePauseCount = (owner.__frigatePauseCount ?? 0) + 1;
    };
  });

  await frigateApp.installDefaults({ reviews: [REVIEW] });

  await page.route("**/api/*/recordings**", (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route("**/api/recordings/unavailable**", (route) =>
    route.fulfill({ json: [] }),
  );

  const span = {
    start_time: COVERAGE_START,
    end_time: COVERAGE_END,
    duration: COVERAGE_DURATION_MS,
  };

  await page.route("**/api/*/recordings/coverage**", (route) =>
    route.fulfill({
      json: {
        spans: [
          {
            start_time: COVERAGE_START,
            end_time: COVERAGE_END,
            streams: ["main", "sub"],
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
        timelines: {
          auto: [span],
          main: [span],
          sub: [span],
        },
      },
    }),
  );

  const candidates = options.candidates ?? [FACE_CANDIDATE, PLATE_CANDIDATE];
  const streamType = options.streamType ?? "main";
  const frames = options.frames ?? [
    {
      frame_time: COVERAGE_START,
      stream_type: streamType,
      width: 1280,
      height: 720,
      score: 0.88,
      candidates,
    },
  ];

  await page.route(
    "**/api/front_door/recordings/*/target_candidates**",
    (route) => {
      if (options.candidateStatus && options.candidateStatus !== 200) {
        return route.fulfill({
          status: options.candidateStatus,
          json: { success: false, message: "Candidate detection unavailable" },
        });
      }

      return route.fulfill({
        json: {
          success: true,
          frame_time: COVERAGE_START,
          width: 1280,
          height: 720,
          stream_type: streamType,
          types: ["face", "plate"],
          unavailable_types: options.unavailableTypes ?? [],
          frames,
        },
      });
    },
  );

  await page.route("**/api/front_door/recordings/*/snapshot.jpg**", (route) =>
    route.fulfill({
      contentType: "image/png",
      body: options.snapshotBody ?? PLACEHOLDER_PNG,
    }),
  );

  await page.route("**/api/review/review-alert-001", (route) =>
    route.fulfill({ json: REVIEW }),
  );

  await frigateApp.goto(`/review?timestamp=front_door_${REVIEW_START}`);
  await expect(page.locator("video").first()).toBeAttached({ timeout: 20_000 });
}

async function armSelection(page: Page) {
  // The recording opens with selectTarget from the initial history state.
  await expect(page.getByTestId("target-selection-layer")).toBeVisible({
    timeout: 20_000,
  });
}

function frameTimestamp(url: string) {
  return new URL(url).pathname.split("/").at(-2);
}

async function openSelection(
  frigateApp: FrigateApp,
  options: SelectionOptions = {},
) {
  const page = frigateApp.page;
  const candidateRequest = page.waitForRequest((request) =>
    request.url().includes("/target_candidates"),
  );
  const snapshotRequest =
    !options.candidateStatus || options.candidateStatus === 200
      ? page.waitForRequest((request) =>
          request.url().includes("/snapshot.jpg"),
        )
      : null;

  await installSelectionMocks(frigateApp, options);

  await armSelection(page);

  return {
    candidateRequest: await candidateRequest,
    snapshotRequest: snapshotRequest ? await snapshotRequest : null,
  };
}

async function dragSelection(page: Page) {
  const layer = page.getByTestId("target-selection-layer");
  const box = await layer.boundingBox();

  if (!box) {
    throw new Error("Selection layer has no layout box");
  }

  const startX = box.x + box.width * 0.3;
  const startY = box.y + box.height * 0.3;
  const endX = startX + box.width * 0.2;
  const endY = startY + box.height * 0.2;

  await page.mouse.move(startX, startY);
  await page.mouse.down();
  await page.mouse.move(endX, endY, { steps: 5 });
  await page.mouse.up();
}

async function dragSourceBox(
  page: Page,
  box: [number, number, number, number],
) {
  const frame = page.getByTestId("frozen-frame");
  const layout = await frame.boundingBox();

  if (!layout) {
    throw new Error("Frozen frame has no layout box");
  }

  const scaleX = layout.width / 1280;
  const scaleY = layout.height / 720;
  const startX = layout.x + box[0] * scaleX;
  const startY = layout.y + box[1] * scaleY;
  const endX = layout.x + box[2] * scaleX;
  const endY = layout.y + box[3] * scaleY;

  await page.mouse.move(startX, startY);
  await page.mouse.down();
  await page.mouse.move(endX, endY, { steps: 5 });
  await page.mouse.up();
}

async function confirmSelection(page: Page) {
  await page.getByRole("button", { name: "Use this area" }).click();
}

function faceSampleFiles(count: number) {
  return Array.from({ length: count }, (_, index) => ({
    name: `face-sample-${index}.png`,
    mimeType: "image/png",
    buffer: FACE_SAMPLE_PNG,
  }));
}

async function addFaceSamples(dialog: Locator, count: number) {
  await dialog
    .getByTestId("add-face-samples")
    .setInputFiles(faceSampleFiles(count));
}

async function pauseCount(page: Page) {
  return page.evaluate(
    () =>
      (window as unknown as { __frigatePauseCount?: number })
        .__frigatePauseCount ?? 0,
  );
}

test.describe("tracked target selection @high", () => {
  test.skip(({ frigateApp }) => frigateApp.isMobile, "desktop flow");

  test("freezes the paused frame and detects candidates", async ({
    frigateApp,
  }) => {
    const { candidateRequest, snapshotRequest } =
      await openSelection(frigateApp);
    const page = frigateApp.page;

    await expect(page.getByTestId("frozen-frame")).toBeVisible();
    await expect(page.getByTestId("target-candidate")).toHaveCount(2);
    expect(await pauseCount(page)).toBeGreaterThan(0);
    expect(frameTimestamp(snapshotRequest?.url() ?? "")).toBe(
      frameTimestamp(candidateRequest.url()),
    );
    await expect(
      page.getByText("Main stream unavailable", { exact: false }),
    ).toHaveCount(0);
  });

  test("defaults to the best frame and switches sampled frames", async ({
    frigateApp,
  }) => {
    const frames = [
      {
        frame_time: COVERAGE_START + 0.2,
        stream_type: "main",
        width: 1280,
        height: 720,
        score: 0.95,
        candidates: [{ ...FACE_CANDIDATE, host: FACE_EVENT_HOST }],
        hosts: [FACE_EVENT_HOST],
        host_sources: { face: "event" },
        host_errors: {},
        no_host_types: [],
        hosts_truncated: false,
        detection_errors: {},
      },
      {
        frame_time: COVERAGE_START + 0.4,
        stream_type: "main",
        width: 1280,
        height: 720,
        score: 0.72,
        candidates: [{ ...PLATE_CANDIDATE, host: PLATE_ONDEMAND_HOST }],
        hosts: [PLATE_ONDEMAND_HOST],
        host_sources: { plate: "ondemand" },
        host_errors: {},
        no_host_types: [],
        hosts_truncated: false,
        detection_errors: {},
      },
    ];
    await openSelection(frigateApp, { frames });
    const page = frigateApp.page;

    const frameButtons = page.getByTestId("candidate-frame");
    await expect(frameButtons).toHaveCount(2);
    await expect(frameButtons.nth(0)).toHaveAttribute("data-active", "true");
    await expect(page.getByRole("button", { name: /Face 0.91/ })).toBeVisible();

    const eventHost = page.getByTestId("candidate-host");
    await expect(eventHost).toHaveCount(1);
    await expect(eventHost).toHaveAttribute("data-host-source", "event");
    await expect(eventHost).toHaveAttribute("data-host-kind", "person");
    await expect(eventHost).toContainText("Person host · person");
    await expect(eventHost).toContainText("Event person-event-1");
    await expect(page.getByTestId("candidate-host-approximate")).toHaveCount(0);

    await Promise.all([
      page.waitForResponse((response) =>
        response.url().includes("/snapshot.jpg"),
      ),
      frameButtons.nth(1).click(),
    ]);

    await expect(frameButtons.nth(1)).toHaveAttribute("data-active", "true");
    await expect(
      page.getByRole("button", { name: /Plate 0.87/ }),
    ).toBeVisible();

    const ondemandHost = page.getByTestId("candidate-host");
    await expect(ondemandHost).toHaveCount(1);
    await expect(ondemandHost).toHaveAttribute("data-host-source", "ondemand");
    await expect(ondemandHost).toHaveAttribute("data-host-kind", "vehicle");
    await expect(ondemandHost).toContainText("Vehicle host · car");
    await expect(ondemandHost).toContainText("On-demand detection");
    await expect(page.getByTestId("candidate-host-approximate")).toBeVisible();
  });

  test("accepts a legacy candidate response without host metadata", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;

    await expect(page.getByTestId("frozen-frame")).toBeVisible();
    await expect(page.getByTestId("target-candidate")).toHaveCount(2);
    await expect(page.getByTestId("candidate-host")).toHaveCount(0);
    await expect(page.getByTestId("host-status")).toHaveCount(0);

    await page.getByRole("button", { name: /Face 0.91/ }).click();
    await confirmSelection(page);
    await expect(page.getByRole("dialog")).toBeVisible();
  });

  test("blocks registration when every sampled frame is blurry", async ({
    frigateApp,
  }) => {
    const frames = [
      {
        frame_time: COVERAGE_START + 0.2,
        stream_type: "main",
        width: 1280,
        height: 720,
        score: 0.9,
        candidates: [WARNING_FACE_CANDIDATE],
      },
      {
        frame_time: COVERAGE_START + 0.4,
        stream_type: "main",
        width: 1280,
        height: 720,
        score: 0.8,
        candidates: [WARNING_FACE_CANDIDATE],
      },
    ];
    await openSelection(frigateApp, { frames });
    const page = frigateApp.page;

    await page.getByRole("button", { name: /Face 0.80/ }).click();
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(
      dialog.getByTestId("capture-frames-insufficient"),
    ).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "Add target" }),
    ).toBeDisabled();
  });

  test("shows when the main stream is unavailable", async ({ frigateApp }) => {
    await openSelection(frigateApp, { streamType: "sub" });
    const page = frigateApp.page;

    await expect(
      page.getByText(
        "Main stream unavailable, using a lower resolution stream.",
      ),
    ).toBeVisible();
    await expect(page.getByTestId("frozen-frame")).toBeVisible();
    await expect(page.getByTestId("target-candidate")).toHaveCount(2);
  });

  test("opens the face flow from a detected face", async ({ frigateApp }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;

    await page.getByRole("button", { name: /Face 0.91/ }).click();

    await expect(page.getByTestId("refined-selection")).toHaveAttribute(
      "data-box",
      "100,100,300,340",
    );
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByLabel("Face name")).toBeVisible();
  });

  test("keeps the selection actions above the player controls", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;

    await page.getByRole("button", { name: /Face 0.91/ }).click();

    const confirm = page.getByRole("button", { name: "Use this area" });
    await expect(confirm).toBeVisible();

    const layerBox = await page
      .getByTestId("target-selection-layer")
      .boundingBox();
    const confirmBox = await confirm.boundingBox();

    if (!layerBox || !confirmBox) {
      throw new Error("Selection controls have no layout box");
    }

    // Hover near the bottom center so the player control bar is shown.
    await page.mouse.move(
      layerBox.x + layerBox.width / 2,
      layerBox.y + layerBox.height - 16,
    );

    const hitSelectionLayer = await page.evaluate(
      ({ x, y }) => {
        const element = document.elementFromPoint(x, y);
        return !!element?.closest('[data-testid="target-selection-layer"]');
      },
      {
        x: confirmBox.x + confirmBox.width / 2,
        y: confirmBox.y + confirmBox.height / 2,
      },
    );

    expect(hitSelectionLayer).toBe(true);
  });

  test("shows capture quality from the candidate API", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;

    await page.getByRole("button", { name: /Face 0.91/ }).click();
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByTestId("capture-quality-size")).toHaveText(
      "280 x 336 px",
    );
    await expect(dialog.getByTestId("capture-quality-sharpness")).toHaveText(
      "245.50",
    );
    await expect(dialog.getByTestId("capture-quality-confidence")).toHaveText(
      "0.91",
    );
    await expect(dialog.getByTestId("capture-quality-status")).toHaveText(
      "Quality looks good",
    );
  });

  test("collects and removes face samples before batch registration", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;

    await page.getByRole("button", { name: /Face 0.91/ }).click();
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(dialog.getByTestId("face-sample")).toHaveCount(1);
    await expect(dialog.getByTestId("samples-required")).toBeVisible();

    const saveButton = dialog.getByRole("button", { name: "Add target" });
    await expect(saveButton).toBeDisabled();
    await dialog.getByLabel("Face name").fill("Sample Person");

    await dialog.getByTestId("add-face-samples").setInputFiles({
      name: "too-small.png",
      mimeType: "image/png",
      buffer: PLACEHOLDER_PNG,
    });
    await expect(dialog.getByTestId("face-sample")).toHaveCount(1);
    await expect(dialog.getByTestId("sample-error")).toContainText(
      "too small or blurry",
    );

    await addFaceSamples(dialog, 2);
    await expect(dialog.getByTestId("face-sample")).toHaveCount(3);
    await expect(saveButton).toBeEnabled();

    await dialog.getByTestId("remove-sample").nth(1).click();
    await expect(dialog.getByTestId("face-sample")).toHaveCount(2);
    await expect(saveButton).toBeDisabled();

    await addFaceSamples(dialog, 1);
    await expect(dialog.getByTestId("face-sample")).toHaveCount(3);
    await expect(saveButton).toBeEnabled();

    const batchRequestPromise = page.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        request.url().includes("/register_batch"),
    );
    const targetRequestPromise = page.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        request.url().includes("/api/tracked_targets"),
    );

    await saveButton.click();

    const [batchRequest, targetRequest] = await Promise.all([
      batchRequestPromise,
      targetRequestPromise,
    ]);

    expect(batchRequest.url()).toContain(
      `/faces/${encodeURIComponent("Sample Person")}/register_batch`,
    );
    expect(
      (batchRequest.postData() ?? "").match(/name="files"/g) ?? [],
    ).toHaveLength(3);
    expect(
      (targetRequest.postDataJSON() as { face_name?: string }).face_name,
    ).toBe("Sample Person");
  });

  test("refines and adjusts the detected box before confirming", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;

    await page.getByRole("button", { name: /Face 0.91/ }).click();

    const refined = page.getByTestId("refined-selection");
    await expect(refined).toHaveAttribute("data-box", "100,100,300,340");

    const box = await refined.boundingBox();

    if (!box) {
      throw new Error("Refined selection has no layout box");
    }

    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(
      box.x + box.width / 2 + 30,
      box.y + box.height / 2 + 20,
      { steps: 5 },
    );
    await page.mouse.up();

    await expect
      .poll(() => refined.getAttribute("data-box"))
      .not.toBe("100,100,300,340");

    await confirmSelection(page);
    await expect(page.getByRole("dialog")).toBeVisible();
    await expect(
      page.getByRole("dialog").getByLabel("Face name"),
    ).toBeVisible();
  });

  test("opens the plate flow from a detected plate", async ({ frigateApp }) => {
    await openSelection(frigateApp, {
      candidates: [{ ...PLATE_CANDIDATE, host: PLATE_ONDEMAND_HOST }],
    });
    const page = frigateApp.page;
    const faceRequests: string[] = [];
    page.on("request", (request) => {
      if (request.url().includes("/faces/recognize")) {
        faceRequests.push(request.url());
      }
    });
    const plateRequest = page.waitForRequest((request) =>
      request.url().includes("/lpr/recognize_plate"),
    );

    await page.getByRole("button", { name: /Plate 0.87/ }).click();
    await expect(page.getByTestId("refined-selection")).toHaveAttribute(
      "data-box",
      "600,400,800,460",
    );
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByLabel("Plate number")).toBeVisible();
    await expect(dialog.getByLabel("Matching")).toBeVisible();

    const request = await plateRequest;
    const url = new URL(request.url());
    expect(url.searchParams.get("source_width")).toBe("1280");
    expect(url.searchParams.get("source_height")).toBe("720");

    const verification = dialog.getByTestId("plate-host-verification");
    await expect(verification).toHaveAttribute("data-host-verified", "true");
    await expect(verification).toHaveText("Vehicle host confirmed.");
    expect(faceRequests).toHaveLength(0);
  });

  test("marks a manually selected plate target as an unverified host", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp, {
      candidates: [{ ...PLATE_CANDIDATE, host: PLATE_ONDEMAND_HOST }],
      snapshotBody: FACE_SAMPLE_PNG,
    });
    const page = frigateApp.page;

    const plateRequest = page.waitForRequest((request) =>
      request.url().includes("/lpr/recognize_plate"),
    );

    await page.getByRole("button", { name: "Select manually" }).click();
    await dragSourceBox(page, [50, 50, 400, 300]);
    await expect(page.getByTestId("refined-selection")).toHaveAttribute(
      "data-box",
      "49,50,400,300",
    );
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await dialog.getByTestId("capture-kind-plate").click();

    const request = await plateRequest;
    const url = new URL(request.url());
    expect(url.searchParams.get("source_width")).toBe("1280");
    expect(url.searchParams.get("source_height")).toBe("720");

    const verification = dialog.getByTestId("plate-host-verification");
    await expect(verification).toHaveAttribute("data-host-verified", "false");
    await expect(verification).toHaveText("Vehicle host not verified.");

    await dialog.getByLabel("Plate number").fill("ABC1234");
    const targetRequest = page.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        request.url().includes("/api/tracked_targets"),
    );
    await dialog.getByRole("button", { name: "Add target" }).click();

    const created = await targetRequest;
    const body = created.postDataJSON() as {
      kind?: string;
      plate_pattern?: string;
    };
    expect(body.kind).toBe("plate");
    expect(body.plate_pattern).toBe("ABC1234");
  });

  test("shows why a manually selected plate was rejected", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp, { snapshotBody: FACE_SAMPLE_PNG });
    const page = frigateApp.page;

    await page.route("**/api/lpr/recognize_plate**", (route) =>
      route.fulfill({
        status: 400,
        json: {
          success: false,
          message: "The license plate is too small.",
          reason: "too_small",
          verification: null,
          area: 200,
          min_area: 1000,
          area_approximate: false,
        },
      }),
    );

    await page.getByRole("button", { name: "Select manually" }).click();
    await dragSourceBox(page, [50, 50, 400, 300]);
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await dialog.getByTestId("capture-kind-plate").click();
    await expect(
      dialog.getByText("The license plate is too small."),
    ).toBeVisible();
  });

  test("treats an unknown face as unmatched and blocks the reserved name", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;

    await page.route("**/api/faces/recognize", (route) =>
      route.fulfill({
        json: {
          success: true,
          score: 0.4,
          face_name: "unknown",
          is_unknown: true,
        },
      }),
    );
    const recognition = page.waitForResponse((response) =>
      response.url().includes("/faces/recognize"),
    );

    await page.getByRole("button", { name: /Face 0.91/ }).click();
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await recognition;
    await expect(
      dialog.getByText("No match. Enter a name to register this face."),
    ).toBeVisible();
    await expect(dialog.getByLabel("Face name")).toHaveValue("");

    await addFaceSamples(dialog, 2);
    await expect(dialog.getByTestId("face-sample")).toHaveCount(3);
    await dialog.getByLabel("Face name").fill("unknown");
    await expect(
      dialog.getByRole("button", { name: "Add target" }),
    ).toBeDisabled();
  });

  test("warns and records the risk for a low-quality face", async ({
    frigateApp,
  }) => {
    const frames = [
      {
        frame_time: COVERAGE_START + 0.2,
        stream_type: "main",
        width: 1280,
        height: 720,
        score: 0.9,
        candidates: [WARNING_FACE_CANDIDATE],
      },
      {
        frame_time: COVERAGE_START + 0.4,
        stream_type: "main",
        width: 1280,
        height: 720,
        score: 0.8,
        candidates: [FACE_CANDIDATE],
      },
    ];
    await openSelection(frigateApp, { frames });
    const page = frigateApp.page;

    await page.getByRole("button", { name: /Face 0.80/ }).click();
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(dialog.getByTestId("capture-quality-size")).toHaveText(
      "56 x 56 px",
    );
    await expect(dialog.getByTestId("capture-quality-sharpness")).toHaveText(
      "20.00",
    );
    await expect(dialog.getByTestId("capture-quality-status")).toContainText(
      "Quality warning",
    );

    await expect(
      dialog.getByText("No match. Enter a name to register this face."),
    ).toBeVisible();
    await dialog.getByLabel("Face name").fill("Warning Face");
    await addFaceSamples(dialog, 2);
    await expect(dialog.getByTestId("face-sample")).toHaveCount(3);

    const saveButton = dialog.getByRole("button", { name: "Add target" });
    await expect(saveButton).toBeEnabled();

    const batchRequest = page.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        request.url().includes("/register_batch"),
    );
    const targetRequest = page.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        request.url().includes("/api/tracked_targets"),
    );

    await saveButton.click();

    await batchRequest;
    const request = await targetRequest;
    const body = request.postDataJSON() as { notes?: string };
    expect(body.notes).toContain("Quality warning");
  });

  test("does not create a target when batch registration fails", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;

    await page.getByRole("button", { name: /Face 0.91/ }).click();
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Face name").fill("Failure Face");
    await addFaceSamples(dialog, 2);
    await expect(dialog.getByTestId("face-sample")).toHaveCount(3);

    await page.route("**/api/faces/*/register_batch", (route) =>
      route.fulfill({
        status: 400,
        json: {
          success: false,
          failed_index: 1,
          message: "Sample 2: No face was detected.",
        },
      }),
    );

    let targetRequests = 0;
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        request.url().includes("/api/tracked_targets")
      ) {
        targetRequests += 1;
      }
    });

    const batchResponse = page.waitForResponse((response) =>
      response.url().includes("/register_batch"),
    );

    await dialog.getByRole("button", { name: "Add target" }).click();

    await batchResponse;
    await expect(
      dialog.getByText("Sample 2: No face was detected."),
    ).toBeVisible();
    expect(targetRequests).toBe(0);
  });

  test("blocks a face below the minimum capture size", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp, { candidates: [BLOCKED_FACE_CANDIDATE] });
    const page = frigateApp.page;

    await page.getByRole("button", { name: /Face 0.70/ }).click();
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(dialog.getByTestId("capture-quality-size")).toHaveText(
      "28 x 28 px",
    );
    await expect(dialog.getByTestId("capture-quality-status")).toContainText(
      "Crop is too small",
    );
    await expect(
      dialog.getByRole("button", { name: "Add target" }),
    ).toBeDisabled();
  });

  test("switches to manual selection and creates a target", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;
    const faceRequests: string[] = [];
    page.on("request", (request) => {
      if (request.url().includes("/faces/recognize")) {
        faceRequests.push(request.url());
      }
    });

    await page.getByRole("button", { name: "Select manually" }).click();
    await expect(
      page.getByRole("button", { name: "Use detected targets" }),
    ).toBeVisible();

    await dragSelection(page);
    await expect(page.getByTestId("refined-selection")).toBeVisible();
    await confirmSelection(page);

    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("What did you select?")).toBeVisible();
    const faceRequest = page.waitForRequest((request) =>
      request.url().includes("/faces/recognize"),
    );
    await dialog.getByTestId("capture-kind-face").click();
    await faceRequest;
    expect(faceRequests).toHaveLength(1);
    await expect(dialog.getByLabel("Face name")).toBeVisible();
  });

  test("snaps a manual selection to an overlapping candidate", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;

    await page.getByRole("button", { name: "Select manually" }).click();
    await dragSourceBox(page, [80, 80, 320, 360]);

    await expect(page.getByTestId("refined-selection")).toHaveAttribute(
      "data-box",
      "100,100,300,340",
    );
  });

  test("falls back to manual selection when no candidates are found", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp, { candidates: [] });
    const page = frigateApp.page;

    await expect(
      page.getByText(
        "No faces or license plates found here. Drag to select the area manually.",
      ),
    ).toBeVisible();

    await dragSelection(page);
    await expect(page.getByTestId("refined-selection")).toBeVisible();
    await confirmSelection(page);

    await expect(page.getByRole("dialog")).toBeVisible();
  });

  test("falls back to manual selection when detection fails", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp, { candidateStatus: 500 });
    const page = frigateApp.page;

    await expect(
      page.getByText("Candidate detection failed. Select the area manually."),
    ).toBeVisible();

    await dragSelection(page);
    await expect(page.getByTestId("refined-selection")).toBeVisible();
    await confirmSelection(page);

    await expect(page.getByRole("dialog")).toBeVisible();
  });

  test("shows no-host status and keeps manual selection available", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp, {
      frames: [
        {
          frame_time: COVERAGE_START,
          stream_type: "main",
          width: 1280,
          height: 720,
          score: 0,
          candidates: [],
          hosts: [],
          host_sources: { face: "event" },
          host_errors: {},
          no_host_types: ["face"],
          hosts_truncated: false,
          detection_errors: {},
        },
      ],
    });
    const page = frigateApp.page;

    const status = page.getByTestId("host-status");
    await expect(status).toHaveAttribute("data-severity", "no_host");
    await expect(status).toContainText("No person detected");
    await expect(
      page.getByText(
        "No faces or license plates found here. Drag to select the area manually.",
      ),
    ).toHaveCount(0);

    await dragSelection(page);
    await expect(page.getByTestId("refined-selection")).toBeVisible();
    await confirmSelection(page);
    await expect(page.getByRole("dialog")).toBeVisible();
  });

  test("shows on-demand host failure separately from no host", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp, {
      frames: [
        {
          frame_time: COVERAGE_START,
          stream_type: "main",
          width: 1280,
          height: 720,
          score: 0,
          candidates: [],
          hosts: [],
          host_sources: { face: "ondemand" },
          host_errors: { face: "timeout" },
          no_host_types: [],
          hosts_truncated: false,
          detection_errors: {},
        },
      ],
    });
    const page = frigateApp.page;

    const status = page.getByTestId("host-status");
    await expect(status).toHaveAttribute("data-severity", "host_error");
    await expect(status).toContainText("Person detection failed");
    await expect(status).not.toContainText("No person detected");
  });

  test("shows face and plate detection failures", async ({ frigateApp }) => {
    await openSelection(frigateApp, {
      unavailableTypes: ["face"],
      frames: [
        {
          frame_time: COVERAGE_START,
          stream_type: "main",
          width: 1280,
          height: 720,
          score: 0,
          candidates: [],
          hosts: [],
          host_sources: {},
          host_errors: {},
          no_host_types: [],
          hosts_truncated: false,
          detection_errors: { plate: "plate_detection_failed" },
        },
      ],
    });
    const page = frigateApp.page;

    const status = page.getByTestId("host-status");
    await expect(status).toHaveAttribute("data-severity", "detection_error");
    await expect(status).toContainText(
      "Face and license plate detection failed",
    );
  });

  test("prioritizes host failure over detection and no-host states", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp, {
      unavailableTypes: ["plate"],
      frames: [
        {
          frame_time: COVERAGE_START,
          stream_type: "main",
          width: 1280,
          height: 720,
          score: 0,
          candidates: [],
          hosts: [],
          host_sources: { face: "event", plate: "ondemand" },
          host_errors: { plate: "failed" },
          no_host_types: ["face"],
          hosts_truncated: false,
          detection_errors: { face: "face_detection_failed" },
        },
      ],
    });
    const page = frigateApp.page;

    const status = page.getByTestId("host-status");
    await expect(status).toHaveAttribute("data-severity", "host_error");
    await expect(status).toContainText("Vehicle detection failed");
    await expect(status).not.toContainText("No person detected");
    await expect(status).not.toContainText("Face detection failed");

    await dragSelection(page);
    await expect(page.getByTestId("refined-selection")).toBeVisible();
    await confirmSelection(page);
    await expect(page.getByRole("dialog")).toBeVisible();
  });

  test("falls back to manual selection when detection times out", async ({
    frigateApp,
  }) => {
    await openSelection(frigateApp, { candidateStatus: 503 });
    const page = frigateApp.page;

    await expect(
      page.getByText(
        "Candidate detection timed out. Select the area manually.",
      ),
    ).toBeVisible();

    await dragSelection(page);
    await expect(page.getByTestId("refined-selection")).toBeVisible();
    await confirmSelection(page);

    await expect(page.getByRole("dialog")).toBeVisible();
  });
});

test.describe("tracked target selection mobile @medium @mobile", () => {
  test.skip(({ frigateApp }) => !frigateApp.isMobile, "mobile only");

  test("arms target selection and shows candidates", async ({ frigateApp }) => {
    await openSelection(frigateApp);
    const page = frigateApp.page;

    await expect(page.getByTestId("target-selection-layer")).toBeVisible();
    await expect(page.getByTestId("frozen-frame")).toBeVisible();
    await expect(page.getByTestId("target-candidate")).toHaveCount(2);
  });
});
