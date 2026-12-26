/**
 * Media sync reset mode tests -- HIGH tier.
 *
 * Verifies option mutual exclusion, destructive confirmation, request
 * payload, and reset-specific result labels.
 */

import { test, expect } from "../../fixtures/frigate-test";
import { configFactory } from "../../fixtures/mock-data/config";

const resetJob = {
  id: "reset-job",
  job_type: "media_sync",
  status: "success",
  reset: true,
  start_time: 1_700_000_000,
  end_time: 1_700_000_010,
  results: {
    reset: true,
    event_snapshots: {
      files_checked: 2,
      orphans_found: 0,
      orphans_deleted: 0,
      files_deleted: 2,
      records_deleted: 3,
      skipped: 1,
      bytes_reclaimed: 4096,
      aborted: false,
      error: null,
    },
    events: {
      files_checked: 4,
      orphans_found: 0,
      orphans_deleted: 0,
      files_deleted: 4,
      records_deleted: 6,
      skipped: 0,
      bytes_reclaimed: 2048,
      aborted: false,
      error: null,
    },
    face_attempts: {
      files_checked: 5,
      orphans_found: 0,
      orphans_deleted: 0,
      files_deleted: 5,
      records_deleted: 0,
      skipped: 0,
      bytes_reclaimed: 1024,
      aborted: false,
      error: null,
    },
    totals: {
      files_checked: 11,
      orphans_found: 0,
      orphans_deleted: 0,
      files_deleted: 11,
      records_deleted: 9,
      skipped: 1,
      bytes_reclaimed: 7168,
    },
  },
};

const normalJob = {
  id: "normal-job",
  job_type: "media_sync",
  status: "success",
  reset: false,
  start_time: 1_700_000_000,
  end_time: 1_700_000_010,
  results: {
    reset: false,
    event_snapshots: {
      files_checked: 9,
      orphans_found: 4,
      orphans_deleted: 4,
      files_deleted: 0,
      records_deleted: 0,
      skipped: 0,
      bytes_reclaimed: 8192,
      aborted: false,
      error: null,
    },
    totals: {
      files_checked: 9,
      orphans_found: 4,
      orphans_deleted: 4,
      files_deleted: 0,
      records_deleted: 0,
      skipped: 0,
      bytes_reclaimed: 8192,
    },
  },
};

test.describe("Media sync reset mode @high", () => {
  test("reset mode closes and disables ordinary options", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults();
    await frigateApp.goto("/settings?page=mediaSync");

    const page = frigateApp.page;
    const resetSwitch = page.locator("#reset-mode");
    const dryRunSwitch = page.locator("#dry-run");
    const forceSwitch = page.locator("#force");
    const verboseSwitch = page.locator("#verbose");

    await expect(resetSwitch).not.toBeChecked();
    await expect(dryRunSwitch).toBeChecked();
    await expect(forceSwitch).not.toBeChecked();
    await expect(verboseSwitch).not.toBeChecked();
    await expect(page.locator("#events")).toBeVisible();
    await expect(page.locator("#face_attempts")).toBeVisible();

    await resetSwitch.click();

    await expect(resetSwitch).toBeChecked();
    await expect(dryRunSwitch).not.toBeChecked();
    await expect(forceSwitch).not.toBeChecked();
    await expect(verboseSwitch).not.toBeChecked();
    await expect(dryRunSwitch).toBeDisabled();
    await expect(forceSwitch).toBeDisabled();
    await expect(verboseSwitch).toBeDisabled();

    await resetSwitch.click();

    await expect(resetSwitch).not.toBeChecked();
    await expect(dryRunSwitch).not.toBeChecked();
    await expect(dryRunSwitch).toBeEnabled();
    await expect(forceSwitch).toBeEnabled();
    await expect(verboseSwitch).toBeEnabled();
  });

  test("reset confirmation cancels without a request and confirms the expected payload", async ({
    frigateApp,
  }) => {
    const payloads: unknown[] = [];

    await frigateApp.installDefaults();
    await frigateApp.page.route("**/api/media/sync", async (route) => {
      payloads.push(route.request().postDataJSON());
      await route.fulfill({
        status: 202,
        contentType: "application/json",
        body: JSON.stringify({
          job: {
            job_type: "media_sync",
            status: "queued",
            id: "test-job",
          },
        }),
      });
    });
    await frigateApp.goto("/settings?page=mediaSync");

    const page = frigateApp.page;
    const dialog = page.getByRole("alertdialog");

    await page.locator("#reset-mode").click();
    await page.getByRole("button", { name: "Start Sync" }).click();

    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByText("Confirm media reset", { exact: true }),
    ).toBeVisible();
    await expect(
      dialog.getByText("Review thumbnails also delete review records", {
        exact: false,
      }),
    ).toBeVisible();
    await expect(
      dialog.getByText("Active recordings and review records", {
        exact: false,
      }),
    ).toBeVisible();
    await expect(
      dialog.getByText("Tracked object records also delete Browse history", {
        exact: false,
      }),
    ).toBeVisible();
    await expect(
      dialog.getByText("Recent face recognitions only delete recognition", {
        exact: false,
      }),
    ).toBeVisible();

    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toBeHidden();
    expect(payloads).toHaveLength(0);

    await page.getByRole("button", { name: "Start Sync" }).click();
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Reset Media" }).click();

    await expect.poll(() => payloads.length).toBe(1);
    expect(payloads[0]).toEqual({
      reset: true,
      dry_run: false,
      force: false,
      verbose: false,
      media_types: ["all"],
    });
  });

  test("new media types can be selected and submitted explicitly", async ({
    frigateApp,
  }) => {
    const payloads: unknown[] = [];

    await frigateApp.installDefaults();
    await frigateApp.page.route("**/api/media/sync", async (route) => {
      payloads.push(route.request().postDataJSON());
      await route.fulfill({
        status: 202,
        contentType: "application/json",
        body: JSON.stringify({
          job: {
            job_type: "media_sync",
            status: "queued",
            id: "test-job",
          },
        }),
      });
    });
    await frigateApp.goto("/settings?page=mediaSync");

    const page = frigateApp.page;
    const dialog = page.getByRole("alertdialog");

    await page.locator("#reset-mode").click();
    await page.locator("#all-media").click();
    await page.locator("#events").click();
    await page.locator("#face_attempts").click();
    await page.getByRole("button", { name: "Start Sync" }).click();

    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByText("Tracked object records also delete Browse history", {
        exact: false,
      }),
    ).toBeVisible();
    await expect(
      dialog.getByText("Recent face recognitions only delete recognition", {
        exact: false,
      }),
    ).toBeVisible();

    await dialog.getByRole("button", { name: "Reset Media" }).click();

    await expect.poll(() => payloads.length).toBe(1);
    expect(payloads[0]).toEqual({
      reset: true,
      dry_run: false,
      force: false,
      verbose: false,
      media_types: ["events", "face_attempts"],
    });
  });

  test("status stays hidden until a sync job reaches a terminal state", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults();
    await frigateApp.goto("/settings?page=mediaSync");

    const page = frigateApp.page;
    const status = page.getByTestId("media-sync-status");

    await expect(page.locator("#reset-mode")).toBeVisible();
    await expect(status).toHaveCount(0);
    await expect(page.getByText("Not Running", { exact: true })).toHaveCount(0);

    await frigateApp.ws.send(
      "job_state",
      JSON.stringify({
        media_sync: {
          ...normalJob,
          id: "queued-job",
          status: "queued",
          results: undefined,
          end_time: undefined,
        },
      }),
    );
    await expect(status).toHaveCount(0);

    await frigateApp.ws.send(
      "job_state",
      JSON.stringify({
        media_sync: {
          ...normalJob,
          id: "running-job",
          status: "running",
          results: undefined,
          end_time: undefined,
        },
      }),
    );
    await expect(status).toHaveCount(0);

    await frigateApp.ws.send(
      "job_state",
      JSON.stringify({
        media_sync: {
          ...normalJob,
          id: "failed-job",
          status: "failed",
          error_message: "Disk unavailable",
        },
      }),
    );
    await expect(status).toBeVisible();
    await expect(status.getByText("Failed", { exact: true })).toBeVisible();
    await expect(status.getByText("Disk unavailable")).toBeVisible();

    await frigateApp.ws.send(
      "job_state",
      JSON.stringify({
        media_sync: {
          ...normalJob,
          id: "cancelled-job",
          status: "cancelled",
          results: undefined,
        },
      }),
    );
    await expect(status.getByText("Cancelled", { exact: true })).toBeVisible();

    await frigateApp.ws.send(
      "job_state",
      JSON.stringify({ media_sync: normalJob }),
    );
    await expect(status.getByText("Completed", { exact: true })).toBeVisible();
  });

  test("submitting a new sync hides the previous result until completion", async ({
    frigateApp,
  }) => {
    let requests = 0;

    await frigateApp.installDefaults();
    await frigateApp.page.route("**/api/media/sync", async (route) => {
      requests += 1;
      await route.fulfill({
        status: 202,
        contentType: "application/json",
        body: JSON.stringify({
          job: {
            job_type: "media_sync",
            status: "queued",
            id: "new-job",
          },
        }),
      });
    });
    await frigateApp.goto("/settings?page=mediaSync");

    const page = frigateApp.page;
    const status = page.getByTestId("media-sync-status");

    await expect(page.locator("#reset-mode")).toBeVisible();
    await frigateApp.ws.send(
      "job_state",
      JSON.stringify({ media_sync: normalJob }),
    );
    await expect(status.getByText("Completed", { exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Start Sync" }).click();
    await expect.poll(() => requests).toBe(1);
    await expect(status).toHaveCount(0);

    await frigateApp.ws.send(
      "job_state",
      JSON.stringify({
        media_sync: {
          ...normalJob,
          id: "new-job",
          status: "queued",
          results: undefined,
          end_time: undefined,
        },
      }),
    );
    await expect(status).toHaveCount(0);

    await frigateApp.ws.send(
      "job_state",
      JSON.stringify({
        media_sync: {
          ...normalJob,
          id: "new-job",
          start_time: 1_700_001_000,
          end_time: 1_700_001_010,
          results: {
            ...normalJob.results,
            totals: {
              ...normalJob.results.totals,
              files_checked: 3,
            },
          },
        },
      }),
    );
    await expect(status).toBeVisible();
    await expect(status.getByText("Completed", { exact: true })).toBeVisible();
  });

  test("reset and normal results use different labels", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults();
    await frigateApp.goto("/settings?page=mediaSync");

    const page = frigateApp.page;
    await expect(page.locator("#reset-mode")).toBeVisible();
    await frigateApp.ws.send(
      "job_state",
      JSON.stringify({ media_sync: resetJob }),
    );

    const status = page.getByTestId("media-sync-status");
    await expect(status).toBeVisible();
    await expect(
      status.getByText("Deleted Files", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      status.getByText("Deleted Records", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      status.getByText("Skipped", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      status.getByText("Space Reclaimed", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      status.getByText("Tracked Object Records", { exact: true }).last(),
    ).toBeVisible();
    await expect(
      status.getByText("Recent Face Recognitions", { exact: true }).last(),
    ).toBeVisible();
    await expect(
      status.getByText("Files Checked", { exact: true }),
    ).toHaveCount(0);

    await frigateApp.ws.send(
      "job_state",
      JSON.stringify({ media_sync: normalJob }),
    );

    await expect(
      status.getByText("Files Checked", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      status.getByText("Orphans Found", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      status.getByText("Orphans Deleted", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      status.getByText("Deleted Records", { exact: true }),
    ).toHaveCount(0);
  });

  test("control-plane mode polls REST jobs and reports deleted reset totals", async ({
    frigateApp,
  }) => {
    const payloads: unknown[] = [];
    let statusCalls = 0;

    await frigateApp.installDefaults();
    await frigateApp.page.route("**/api/config", (route) =>
      route.fulfill({
        json: {
          ...configFactory(),
          deployment: { mode: "control-plane" },
        },
      }),
    );
    await frigateApp.page.route("**/api/media/sync/current", (route) =>
      route.fulfill({ json: { job: null } }),
    );
    await frigateApp.page.route("**/api/media/sync", (route) => {
      if (route.request().method() !== "POST") {
        return route.fallback();
      }
      payloads.push(route.request().postDataJSON());
      return route.fulfill({
        status: 202,
        json: {
          success: true,
          job: {
            id: "reset-job",
            job_type: "media_sync",
            status: "queued",
          },
        },
      });
    });
    await frigateApp.page.route(
      "**/api/media/sync/status/reset-job",
      (route) => {
        statusCalls += 1;
        if (statusCalls === 1) {
          return route.fulfill({
            json: {
              job: {
                ...resetJob,
                status: "running",
                end_time: undefined,
                results: undefined,
              },
            },
          });
        }
        return route.fulfill({ json: { job: resetJob } });
      },
    );

    await frigateApp.goto("/settings?page=mediaSync");

    const page = frigateApp.page;
    const dialog = page.getByRole("alertdialog");

    await page.locator("#reset-mode").click();
    await page.getByRole("button", { name: "Start Sync" }).click();
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Reset Media" }).click();

    await expect.poll(() => payloads.length).toBe(1);
    expect(payloads[0]).toEqual({
      reset: true,
      dry_run: false,
      force: false,
      verbose: false,
      media_types: ["all"],
    });

    const status = page.getByTestId("media-sync-status");
    await expect(status.getByText("Completed", { exact: true })).toBeVisible();
    await expect.poll(() => statusCalls).toBeGreaterThanOrEqual(2);
    await expect(
      status.getByText("Deleted Files", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      status.getByText("Deleted Records", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      status.getByText("Space Reclaimed", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      status.getByText("Tracked Object Records", { exact: true }).last(),
    ).toBeVisible();
    await expect(
      status.getByText("Recent Face Recognitions", { exact: true }).last(),
    ).toBeVisible();
    await expect(status.getByText("Totals", { exact: true })).toBeVisible();
    await expect(status.getByText("11", { exact: true }).last()).toBeVisible();
    await expect(status.getByText("9", { exact: true }).last()).toBeVisible();
    await expect(
      status.getByText("Files Checked", { exact: true }),
    ).toHaveCount(0);
  });

  test("control-plane edge reset results show success, failed, and offline nodes separately from control-plane totals", async ({
    frigateApp,
  }) => {
    const edgeResetJob = {
      id: "edge-reset-job",
      job_type: "media_sync",
      status: "success",
      reset: true,
      start_time: 1_700_000_000,
      end_time: 1_700_000_010,
      results: {
        reset: true,
        recordings: {
          files_checked: 2,
          orphans_found: 0,
          orphans_deleted: 0,
          files_deleted: 11,
          records_deleted: 4,
          skipped: 0,
          bytes_reclaimed: 2048,
          aborted: false,
          error: null,
        },
        totals: {
          files_checked: 2,
          orphans_found: 0,
          orphans_deleted: 0,
          files_deleted: 11,
          records_deleted: 4,
          skipped: 0,
          bytes_reclaimed: 2048,
        },
        edge_nodes: [
          {
            node_id: "edge-east",
            status: "success",
            command_id: "cmd-1",
            results: {
              recordings: {
                files_checked: 6,
                orphans_found: 0,
                orphans_deleted: 0,
                files_deleted: 5,
                records_deleted: 6,
                skipped: 1,
                bytes_reclaimed: 4096,
                aborted: false,
                error: null,
                supported: true,
              },
              events: {
                files_checked: 2,
                orphans_found: 0,
                orphans_deleted: 0,
                files_deleted: 2,
                records_deleted: 3,
                skipped: 0,
                bytes_reclaimed: 1024,
                aborted: false,
                error: null,
                supported: true,
              },
              exports: {
                files_checked: 0,
                orphans_found: 0,
                orphans_deleted: 0,
                files_deleted: 0,
                records_deleted: 0,
                skipped: 0,
                bytes_reclaimed: 0,
                aborted: false,
                error: null,
                supported: false,
              },
            },
            totals: {
              files_deleted: 7,
              records_deleted: 9,
              skipped: 1,
              bytes_reclaimed: 5120,
            },
            error: null,
          },
          {
            node_id: "edge-west",
            status: "failed",
            command_id: "cmd-2",
            results: {},
            totals: {
              files_deleted: 0,
              records_deleted: 0,
              skipped: 0,
              bytes_reclaimed: 0,
            },
            error: "permission denied",
          },
          {
            node_id: "edge-south",
            status: "offline",
            command_id: "",
            results: {},
            totals: {
              files_deleted: 0,
              records_deleted: 0,
              skipped: 0,
              bytes_reclaimed: 0,
            },
            error: "edge node is offline",
          },
        ],
        edge_totals: {
          files_deleted: 7,
          records_deleted: 9,
          skipped: 1,
          bytes_reclaimed: 5120,
        },
      },
    };

    await frigateApp.installDefaults();
    await frigateApp.page.route("**/api/config", (route) =>
      route.fulfill({
        json: {
          ...configFactory(),
          deployment: { mode: "control-plane" },
        },
      }),
    );
    await frigateApp.page.route("**/api/media/sync/current", (route) =>
      route.fulfill({ json: { job: edgeResetJob } }),
    );
    await frigateApp.goto("/settings?page=mediaSync");

    const page = frigateApp.page;
    const status = page.getByTestId("media-sync-status");
    await expect(status).toBeVisible();

    const controlPlane = page.getByTestId("media-sync-control-plane-results");
    await expect(
      controlPlane.getByText("Deleted Files", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      controlPlane.getByText("Deleted Records", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      controlPlane.getByText("Totals", { exact: true }),
    ).toBeVisible();
    await expect(
      controlPlane.getByText("11", { exact: true }).last(),
    ).toBeVisible();

    const edgeSection = page.getByTestId("media-sync-edge-nodes");
    await expect(
      edgeSection.getByText("Edge Nodes", { exact: true }),
    ).toBeVisible();

    const east = page.getByTestId("media-sync-edge-node-edge-east");
    await expect(east.getByText("Success", { exact: true })).toBeVisible();
    await expect(east.getByText("Recordings", { exact: true })).toBeVisible();
    await expect(
      east.getByText("Deleted Files", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      east.getByText("Deleted Records", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      east.getByText("Skipped", { exact: true }).first(),
    ).toBeVisible();
    await expect(east.getByText("Not supported on edge nodes")).toBeVisible();

    const west = page.getByTestId("media-sync-edge-node-edge-west");
    await expect(west.getByText("Failed", { exact: true })).toBeVisible();
    await expect(west.getByText("permission denied")).toBeVisible();

    const south = page.getByTestId("media-sync-edge-node-edge-south");
    await expect(south.getByText("Offline", { exact: true })).toBeVisible();
    await expect(south.getByText("edge node is offline")).toBeVisible();

    const edgeTotals = page.getByTestId("media-sync-edge-totals");
    await expect(
      edgeTotals.getByText("Edge Node Totals", { exact: true }),
    ).toBeVisible();
    await expect(edgeTotals.getByText("7", { exact: true })).toBeVisible();
    await expect(edgeTotals.getByText("9", { exact: true })).toBeVisible();
    await expect(edgeTotals.getByText("1", { exact: true })).toBeVisible();
  });

  test("control-plane edge sync results use orphan cleanup labels and show partial failure", async ({
    frigateApp,
  }) => {
    const edgeNormalJob = {
      id: "edge-normal-job",
      job_type: "media_sync",
      status: "success",
      reset: false,
      start_time: 1_700_000_000,
      end_time: 1_700_000_010,
      results: {
        reset: false,
        recordings: {
          files_checked: 12,
          orphans_found: 5,
          orphans_deleted: 5,
          files_deleted: 0,
          records_deleted: 0,
          skipped: 0,
          bytes_reclaimed: 8192,
          aborted: false,
          error: null,
        },
        totals: {
          files_checked: 12,
          orphans_found: 5,
          orphans_deleted: 5,
          files_deleted: 0,
          records_deleted: 0,
          skipped: 0,
          bytes_reclaimed: 8192,
        },
        edge_nodes: [
          {
            node_id: "edge-north",
            status: "success",
            command_id: "cmd-3",
            results: {
              recordings: {
                files_checked: 8,
                orphans_found: 3,
                orphans_deleted: 3,
                files_deleted: 0,
                records_deleted: 0,
                skipped: 0,
                bytes_reclaimed: 4096,
                aborted: false,
                error: null,
                supported: true,
              },
            },
            totals: {
              files_deleted: 0,
              records_deleted: 0,
              skipped: 0,
              bytes_reclaimed: 4096,
            },
            error: null,
          },
          {
            node_id: "edge-partial",
            status: "success",
            command_id: "cmd-4",
            results: {
              event_snapshots: {
                files_checked: 4,
                orphans_found: 1,
                orphans_deleted: 1,
                files_deleted: 0,
                records_deleted: 0,
                skipped: 0,
                bytes_reclaimed: 1024,
                aborted: false,
                error: "snapshot cleanup failed",
                supported: true,
              },
            },
            totals: {
              files_deleted: 0,
              records_deleted: 0,
              skipped: 0,
              bytes_reclaimed: 1024,
            },
            error: null,
          },
        ],
        edge_totals: {
          files_deleted: 0,
          records_deleted: 0,
          skipped: 0,
          bytes_reclaimed: 5120,
        },
      },
    };

    await frigateApp.installDefaults();
    await frigateApp.page.route("**/api/config", (route) =>
      route.fulfill({
        json: {
          ...configFactory(),
          deployment: { mode: "control-plane" },
        },
      }),
    );
    await frigateApp.page.route("**/api/media/sync/current", (route) =>
      route.fulfill({ json: { job: edgeNormalJob } }),
    );
    await frigateApp.goto("/settings?page=mediaSync");

    const page = frigateApp.page;
    const north = page.getByTestId("media-sync-edge-node-edge-north");
    await expect(north.getByText("Success", { exact: true })).toBeVisible();
    await expect(
      north.getByText("Files Checked", { exact: true }),
    ).toBeVisible();
    await expect(
      north.getByText("Orphans Found", { exact: true }),
    ).toBeVisible();
    await expect(
      north.getByText("Orphans Deleted", { exact: true }),
    ).toBeVisible();
    await expect(
      north.getByText("Space Reclaimed", { exact: true }),
    ).toBeVisible();

    const partial = page.getByTestId("media-sync-edge-node-edge-partial");
    await expect(partial.getByText("Success", { exact: true })).toBeVisible();
    await expect(partial.getByText("snapshot cleanup failed")).toBeVisible();

    const edgeTotals = page.getByTestId("media-sync-edge-totals");
    await expect(
      edgeTotals.getByText("Orphans Deleted", { exact: true }),
    ).toBeVisible();
    await expect(edgeTotals.getByText("4", { exact: true })).toBeVisible();
    await expect(
      edgeTotals.getByText("Deleted Records", { exact: true }),
    ).toHaveCount(0);
  });

  test("edge node results stay hidden while control-plane job is running", async ({
    frigateApp,
  }) => {
    let statusCalls = 0;

    const runningEdgeJob = {
      id: "edge-running-job",
      job_type: "media_sync",
      status: "running",
      reset: false,
      start_time: 1_700_000_000,
      results: {
        reset: false,
        totals: {
          files_checked: 0,
          orphans_found: 0,
          orphans_deleted: 0,
          files_deleted: 0,
          records_deleted: 0,
          skipped: 0,
          bytes_reclaimed: 0,
        },
        edge_nodes: [
          {
            node_id: "edge-east",
            status: "success",
            command_id: "cmd-1",
            results: {},
            totals: {
              files_deleted: 0,
              records_deleted: 0,
              skipped: 0,
              bytes_reclaimed: 0,
            },
            error: null,
          },
        ],
        edge_totals: {
          files_deleted: 0,
          records_deleted: 0,
          skipped: 0,
          bytes_reclaimed: 0,
        },
      },
    };
    const finishedEdgeJob = {
      ...runningEdgeJob,
      status: "success",
      end_time: 1_700_000_010,
    };

    await frigateApp.installDefaults();
    await frigateApp.page.route("**/api/config", (route) =>
      route.fulfill({
        json: {
          ...configFactory(),
          deployment: { mode: "control-plane" },
        },
      }),
    );
    await frigateApp.page.route("**/api/media/sync/current", (route) =>
      route.fulfill({ json: { job: runningEdgeJob } }),
    );
    await frigateApp.page.route(
      "**/api/media/sync/status/edge-running-job",
      (route) => {
        statusCalls += 1;
        return route.fulfill({ json: { job: finishedEdgeJob } });
      },
    );
    await frigateApp.goto("/settings?page=mediaSync");

    const page = frigateApp.page;
    await expect(page.getByTestId("media-sync-status")).toHaveCount(0);
    await expect(page.getByTestId("media-sync-edge-nodes")).toHaveCount(0);

    const status = page.getByTestId("media-sync-status");
    await expect(status).toBeVisible();
    await expect.poll(() => statusCalls).toBeGreaterThanOrEqual(1);
    await expect(status.getByTestId("media-sync-edge-nodes")).toBeVisible();
    await expect(
      page
        .getByTestId("media-sync-edge-node-edge-east")
        .getByText("Success", { exact: true }),
    ).toBeVisible();
  });
});
