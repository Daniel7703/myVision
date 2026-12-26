import type { Locator, Page } from "@playwright/test";
import { test, expect, type FrigateApp } from "../fixtures/frigate-test";
import { viewerProfile } from "../fixtures/mock-data/profile";
import { ScaleMock, fulfillJson, structuredError } from "../helpers/scale-mock";

const NODE_LIST_FIELDS =
  "node_id,site_id,healthy,state,degraded,cordoned,draining,last_heartbeat_at,version,capabilities";

async function openScale(frigateApp: FrigateApp) {
  await frigateApp.goto("/system#scale");
  await expect(
    frigateApp.page.getByRole("radio", { name: "Sites", exact: true }),
  ).toBeVisible();
  await expect(frigateApp.page.getByText("Front Yard")).toBeVisible();
}

async function openNodes(frigateApp: FrigateApp) {
  await frigateApp.page
    .getByRole("radio", { name: "Nodes", exact: true })
    .click();
  await expect(
    frigateApp.page.getByText("Edge node configuration"),
  ).toBeVisible();
  await expect(frigateApp.page.getByText("Runtime nodes")).toBeVisible();
}

async function chooseOption(page: Page, trigger: Locator, optionName: string) {
  await trigger.click();
  await page.getByRole("option", { name: optionName, exact: true }).click();
}

test.describe("Scale management @mobile", () => {
  test.use({
    expectedErrors: [
      /status of (?:400|403|404|409|503)|503 Service Unavailable|net::ERR_FAILED/,
    ],
  });

  test("non-admin is blocked from scale management with permission feedback", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await frigateApp.installDefaults({ profile: viewerProfile() });
    const scale = new ScaleMock(page);
    await scale.install();
    await frigateApp.goto("/system#scale");

    await expect(
      page.getByRole("heading", { name: /Access Denied|无权限访问/ }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "New site", exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Register node", exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Edit site front", exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Delete site front", exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Cordon edge-1" }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Delete runtime node edge-1" }),
    ).toHaveCount(0);
    expect(scale.callsFor("PUT", "/sites")).toHaveLength(0);
  });

  test("shows localized permission error when scale APIs return 403", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    scale.on("GET", "/sites", async ({ route }) => {
      await fulfillJson(
        route,
        structuredError("permission_denied", "Administrator access required"),
        403,
      );
      return true;
    });
    await scale.install();
    await frigateApp.goto("/system#scale");
    await expect(
      page.getByRole("radio", { name: "Sites", exact: true }),
    ).toBeVisible();
    await expect(page.getByText("Configuration request failed")).toBeVisible();
    await expect(
      page.getByText(
        "You do not have permission to perform this action. Administrator access is required.",
      ),
    ).toBeVisible();
  });

  test("creates a site with custom retention and preserves input on 400 and 503", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openScale(frigateApp);

    await page.getByRole("button", { name: "New site", exact: true }).click();
    const dialog = page.getByRole("dialog");
    await expect(
      dialog.getByRole("heading", { name: "New site" }),
    ).toBeVisible();

    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog.locator("#site-id-error")).toHaveText(
      "Use a non-empty identifier of 128 characters or fewer without spaces, slashes, or backslashes",
    );

    await dialog.locator("#site-id").fill("new-site");
    await dialog.locator("#site-name").fill("North Yard");
    await chooseOption(page, dialog.locator("#site-semantic-mode"), "Disabled");

    await dialog.locator("#site-retention-enabled").click();
    await chooseOption(
      page,
      dialog.locator("#site-retention-template"),
      "Custom",
    );
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog.locator("#site-retention-days-error")).toHaveText(
      "This field is required",
    );
    await dialog.locator("#site-retention-days").fill("45");
    await dialog.locator("#site-asset-recordings").fill("14");
    await dialog.locator("#site-asset-eventClips").fill("7");

    await dialog.locator("#site-budget-enabled").click();
    await dialog.locator("#site-budget-max_cameras").fill("8");
    await dialog.locator("#site-budget-max_event_rate").fill("1.5");
    await dialog.locator("#site-budget-max_accelerator_slots").fill("2");
    await dialog.locator("#site-budget-reserved_ratio").fill("1");

    await dialog.locator("#site-alerts-enabled").click();
    await dialog.locator("#site-alert-event_rate").fill("2");
    await dialog.locator("#site-alert-capacity_ratio").fill("0.75");
    await dialog.locator("#site-alert-embedding_latency_ms").fill("150");
    await dialog.locator("#site-alert-retention_warning_days").fill("5");

    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(
      dialog.locator("#site-budget-reserved_ratio-error"),
    ).toHaveText("Enter a number from 0 up to but not including 1");
    await dialog.locator("#site-budget-reserved_ratio").fill("0.4");

    let putAttempts = 0;
    scale.on("PUT", "/sites/new-site", async ({ route }) => {
      putAttempts += 1;
      if (putAttempts === 1) {
        await fulfillJson(
          route,
          structuredError("validation_error", "Invalid site configuration", {
            field_path: "capacity_budget.max_cameras",
            field_errors: [
              {
                path: "capacity_budget.max_cameras",
                message: "Must be at most 64",
              },
            ],
          }),
          400,
        );
        return true;
      }
      if (putAttempts === 2) {
        await fulfillJson(
          route,
          structuredError("config_locked", "Configuration lock timed out"),
          503,
        );
        return true;
      }
      return false;
    });

    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(
      dialog.getByText("Configuration request failed"),
    ).toBeVisible();
    await expect(
      dialog.getByText("Please correct the highlighted fields and try again."),
    ).toBeVisible();
    await expect(dialog.locator("#site-budget-max_cameras-error")).toHaveText(
      "Enter a valid value",
    );
    await expect(dialog.locator("#site-id")).toHaveValue("new-site");
    await expect(dialog.locator("#site-budget-max_cameras")).toHaveValue("8");
    await expect(dialog.locator("#site-asset-recordings")).toHaveValue("14");

    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(
      dialog.getByText(
        "The configuration is locked or the service is temporarily unavailable. Please retry in a few seconds.",
      ),
    ).toBeVisible();
    await expect(dialog.locator("#site-name")).toHaveValue("North Yard");

    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByText("Site new-site saved")).toBeVisible();
    await expect(page.getByText("North Yard")).toBeVisible();

    const calls = scale.callsFor("PUT", "/sites/new-site");
    expect(calls).toHaveLength(3);
    expect(calls[2].headers["if-match"]).toBeUndefined();
    expect(calls[2].body).toEqual({
      name: "North Yard",
      semantic_search: { enabled: false },
      retention_policy: {
        template: "custom",
        retention_days: 45,
        asset_overrides: {
          recordings: 14,
          event_clips: 7,
          event_metadata: null,
          thumbnails: null,
          semantic_vectors: null,
        },
      },
      capacity_budget: {
        max_cameras: 8,
        max_event_rate: 1.5,
        max_embedding_rate: null,
        max_storage_bytes: null,
        max_accelerator_slots: 2,
        reserved_ratio: 0.4,
      },
      capacity_alert_thresholds: {
        event_rate: 2,
        capacity_ratio: 0.75,
        embedding_latency_ms: 150,
        retention_warning_days: 5,
      },
    });
  });

  test("reloads latest after a site version conflict and protects referenced sites on delete", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openScale(frigateApp);

    await expect(
      page.getByRole("button", { name: "Edit site warehouse", exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Delete site warehouse", exact: true }),
    ).toHaveCount(0);

    let putAttempts = 0;
    let latestVersion = 0;
    scale.on("PUT", "/sites/front", async ({ route, mock }) => {
      if (putAttempts > 0) {
        return false;
      }
      putAttempts += 1;
      mock.state.sitesVersion += 1;
      mock.state.sitesEtag = `"sites-v${mock.state.sitesVersion}"`;
      latestVersion = mock.state.sitesVersion;
      const site = mock.site("front");
      if (site) {
        site.name = "Front Yard Latest";
      }
      await fulfillJson(
        route,
        structuredError("version_conflict", "Site version conflict", {
          current_version: mock.state.sitesVersion,
          current_etag: mock.state.sitesEtag,
        }),
        409,
      );
      return true;
    });

    await page
      .getByRole("button", { name: "Edit site front", exact: true })
      .click();
    const dialog = page.getByRole("dialog");
    await expect(
      dialog.getByRole("heading", { name: "Edit site front" }),
    ).toBeVisible();
    await expect(dialog.locator("#site-id")).toBeDisabled();
    await expect(dialog.locator("#site-name")).toHaveValue("Front Yard");
    await dialog.locator("#site-name").fill("Front Yard Edit");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();

    await expect(
      dialog.getByText(
        "The configuration changed since it was loaded. Reload the latest configuration before saving.",
      ),
    ).toBeVisible();
    await expect(
      dialog.getByText(`Current config version: ${latestVersion}`),
    ).toBeVisible();

    await dialog
      .getByRole("button", { name: "Reload latest", exact: true })
      .click();
    await expect(dialog.locator("#site-name")).toHaveValue("Front Yard Latest");
    await expect(page.getByText("Latest configuration loaded")).toBeVisible();

    await dialog.locator("#site-name").fill("Front Yard Reloaded");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByText("Site front saved")).toBeVisible();
    await expect(page.getByText("Front Yard Reloaded")).toBeVisible();

    const putCalls = scale.callsFor("PUT", "/sites/front");
    expect(putCalls).toHaveLength(2);
    expect(putCalls[1].headers["if-match"]).toBe(`"sites-v${latestVersion}"`);
    expect((putCalls[1].body as { name: string }).name).toBe(
      "Front Yard Reloaded",
    );

    let deleteAttempts = 0;
    scale.on("DELETE", "/sites/front", async ({ route }) => {
      if (deleteAttempts > 0) {
        return false;
      }
      deleteAttempts += 1;
      await fulfillJson(
        route,
        structuredError("reference_conflict", "Site is still referenced", {
          references: {
            cameras: ["cam-1", "cam-2"],
            edge_nodes: ["edge-1"],
          },
        }),
        409,
      );
      return true;
    });

    await page
      .getByRole("button", { name: "Delete site front", exact: true })
      .click();
    const deleteDialog = page.getByRole("alertdialog");
    await expect(
      deleteDialog.getByRole("heading", { name: "Delete site front?" }),
    ).toBeVisible();
    await deleteDialog
      .getByRole("button", { name: "Delete site", exact: true })
      .click();
    await expect(
      deleteDialog.getByText(
        "This site is still referenced by existing cameras or edge nodes and cannot be deleted.",
      ),
    ).toBeVisible();
    await expect(
      deleteDialog.getByText("Referenced cameras: cam-1, cam-2"),
    ).toBeVisible();
    await expect(
      deleteDialog.getByText("Referenced edge nodes: edge-1"),
    ).toBeVisible();
    await expect(deleteDialog).toBeVisible();

    await deleteDialog
      .getByRole("button", { name: "Delete site", exact: true })
      .click();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(page.getByText("Site front deleted")).toBeVisible();
    await expect(page.getByText("Front Yard Reloaded")).toHaveCount(0);
    expect(scale.callsFor("DELETE", "/sites/front")).toHaveLength(2);
  });

  test("manages edge node config with validation, conflict reload, and runtime-preserving delete", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    const nodeCalls = scale.callsFor("GET", "/nodes");
    expect(nodeCalls[0].url.searchParams.get("fields")).toBe(NODE_LIST_FIELDS);

    await page.getByRole("button", { name: "New config", exact: true }).click();
    let dialog = page.getByRole("dialog");
    await dialog.locator("#edge-node-id").fill("edge-1");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog.locator("#edge-node-id-error")).toHaveText(
      "An edge node config with this ID already exists. Edit the existing config instead.",
    );
    expect(scale.callsFor("PUT", "/edge-nodes/").length).toBe(0);
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);

    await page.getByRole("button", { name: "New config", exact: true }).click();
    dialog = page.getByRole("dialog");
    await expect(
      dialog.getByRole("heading", { name: "New edge node config" }),
    ).toBeVisible();
    await dialog.locator("#edge-node-id").fill("edge-3");
    await chooseOption(
      page,
      dialog.locator("#edge-node-site"),
      "Front Yard (front)",
    );
    const capabilityInput = dialog.locator("#edge-node-capabilities");
    await capabilityInput.fill("gpu");
    await capabilityInput.press("Enter");
    await capabilityInput.fill("temp");
    await dialog.getByRole("button", { name: "Add capability" }).click();
    await capabilityInput.fill("streaming");
    await capabilityInput.press("Enter");
    await expect(
      dialog.getByRole("button", { name: "Remove capability temp" }),
    ).toBeVisible();
    await dialog
      .getByRole("button", { name: "Remove capability temp" })
      .click();
    await dialog.locator("#edge-node-budget-enabled").click();
    await dialog.locator("#edge-node-budget-max_cameras").fill("6");
    await dialog.locator("#edge-node-budget-reserved_ratio").fill("0.3");

    let putAttempts = 0;
    scale.on("PUT", "/edge-nodes/edge-3", async ({ route }) => {
      if (putAttempts > 0) {
        return false;
      }
      putAttempts += 1;
      await fulfillJson(
        route,
        structuredError("validation_error", "Invalid edge node config", {
          field_path: "site",
          field_errors: [
            { path: "site", message: "Site is missing" },
            {
              path: "capacity_budget.max_cameras",
              message: "Must be at most 64",
            },
          ],
        }),
        400,
      );
      return true;
    });

    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(
      dialog.getByText("Configuration request failed"),
    ).toBeVisible();
    await expect(dialog.locator("#edge-node-site-error")).toHaveText(
      "Enter a valid value",
    );
    await expect(
      dialog.locator("#edge-node-budget-max_cameras-error"),
    ).toHaveText("Enter a valid value");
    await expect(dialog.locator("#edge-node-id")).toHaveValue("edge-3");
    await expect(
      dialog.getByRole("button", { name: "Remove capability gpu" }),
    ).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "Remove capability temp" }),
    ).toHaveCount(0);

    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByText("Edge node config edge-3 saved")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Edit edge node config edge-3" }),
    ).toBeVisible();

    const putCalls = scale.callsFor("PUT", "/edge-nodes/edge-3");
    expect(putCalls).toHaveLength(2);
    expect(putCalls[1].headers["if-match"]).toBeUndefined();
    expect(putCalls[1].body).toEqual({
      site: "front",
      capabilities: ["gpu", "streaming"],
      capacity_budget: {
        max_cameras: 6,
        max_event_rate: null,
        max_embedding_rate: null,
        max_storage_bytes: null,
        max_accelerator_slots: null,
        reserved_ratio: 0.3,
      },
      deployment: null,
    });

    let editAttempts = 0;
    let latestEdgeVersion = 0;
    scale.on("PUT", "/edge-nodes/edge-1", async ({ route, mock }) => {
      if (editAttempts > 0) {
        return false;
      }
      editAttempts += 1;
      mock.state.edgeVersion += 1;
      mock.state.edgeEtag = `"edge-v${mock.state.edgeVersion}"`;
      latestEdgeVersion = mock.state.edgeVersion;
      const config = mock.edgeNode("edge-1");
      if (config) {
        config.capabilities = ["cpu"];
      }
      await fulfillJson(
        route,
        structuredError("version_conflict", "Edge node config conflict", {
          current_version: mock.state.edgeVersion,
          current_etag: mock.state.edgeEtag,
        }),
        409,
      );
      return true;
    });

    await page
      .getByRole("button", { name: "Edit edge node config edge-1" })
      .click();
    dialog = page.getByRole("dialog");
    await capabilityInput.fill("cpu");
    await capabilityInput.press("Enter");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(
      dialog.getByText(
        "The configuration changed since it was loaded. Reload the latest configuration before saving.",
      ),
    ).toBeVisible();
    await expect(
      dialog.getByText(`Current config version: ${latestEdgeVersion}`),
    ).toBeVisible();
    await dialog
      .getByRole("button", { name: "Reload latest", exact: true })
      .click();
    await expect(
      dialog.getByRole("button", { name: "Remove capability cpu" }),
    ).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "Remove capability gpu" }),
    ).toHaveCount(0);
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByText("Edge node config edge-1 saved")).toBeVisible();

    const editCalls = scale.callsFor("PUT", "/edge-nodes/edge-1");
    expect(editCalls).toHaveLength(2);
    expect(editCalls[1].headers["if-match"]).toBe(
      `"edge-v${latestEdgeVersion}"`,
    );
    expect(
      (editCalls[1].body as { capabilities: string[] }).capabilities,
    ).toEqual(["cpu"]);

    const nodeGetsBeforeDelete = scale.callsFor("GET", "/nodes").length;
    await page
      .getByRole("button", { name: "Delete edge node config edge-2" })
      .click();
    const deleteDialog = page.getByRole("alertdialog");
    await expect(
      deleteDialog.getByRole("heading", {
        name: "Delete edge node config edge-2?",
      }),
    ).toBeVisible();
    await expect(
      deleteDialog.getByText(
        "The runtime node record and desired-state history are preserved.",
      ),
    ).toBeVisible();
    await deleteDialog
      .getByRole("button", { name: "Delete edge node config", exact: true })
      .click();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(
      page.getByText("Edge node config edge-2 deleted"),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Edit edge node config edge-2" }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "View desired state for edge-2" }),
    ).toBeVisible();
    await expect
      .poll(() => scale.callsFor("GET", "/nodes").length)
      .toBeGreaterThan(nodeGetsBeforeDelete);
    expect(scale.callsFor("DELETE", "/edge-nodes/edge-2")).toHaveLength(1);
  });

  test("shows a localized retry error for edge node config network failures", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    let putAttempts = 0;
    scale.on("PUT", "/edge-nodes/edge-1", async ({ route }) => {
      if (putAttempts > 0) {
        return false;
      }
      putAttempts += 1;
      await route.abort("failed");
      return true;
    });

    await page
      .getByRole("button", { name: "Edit edge node config edge-1" })
      .click();
    const dialog = page.getByRole("dialog");
    await dialog.locator("#edge-node-budget-max_cameras").fill("5");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(
      dialog.getByText("Configuration request failed"),
    ).toBeVisible();
    await expect(
      dialog.getByText(
        "The configuration is locked or the service is temporarily unavailable. Please retry in a few seconds.",
      ),
    ).toBeVisible();
    await expect(dialog.locator("#edge-node-budget-max_cameras")).toHaveValue(
      "5",
    );

    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByText("Edge node config edge-1 saved")).toBeVisible();
    const putCalls = scale.callsFor("PUT", "/edge-nodes/edge-1");
    expect(putCalls).toHaveLength(2);
    expect(
      (putCalls[1].body as { capacity_budget: { max_cameras: number } })
        .capacity_budget.max_cameras,
    ).toBe(5);
  });

  test("registers a node with structured capabilities and preserves input on errors", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    await page
      .getByRole("button", { name: "Register node", exact: true })
      .click();
    const dialog = page.getByRole("dialog");
    await expect(
      dialog.getByRole("heading", { name: "Register edge node" }),
    ).toBeVisible();

    await dialog.getByRole("button", { name: "Register", exact: true }).click();
    await expect(dialog.locator("#register-node-id-error")).toHaveText(
      "Use a non-empty identifier of 128 characters or fewer without spaces, slashes, or backslashes",
    );

    await dialog.locator("#register-node-id").fill("edge-3");
    await dialog.locator("#register-site-id").fill("front");
    await dialog.locator("#register-version").fill("2.1.0");
    await dialog.locator("#register-gpu").click();
    const embeddingInput = dialog.locator("#register-embedding-models");
    await embeddingInput.fill("clip-v2");
    await embeddingInput.press("Enter");
    const featureInput = dialog.locator("#register-features");
    await featureInput.fill("cuda");
    await featureInput.press("Enter");
    await featureInput.fill("tensorrt");
    await featureInput.press("Enter");
    await dialog.locator("#register-stream_capacity").fill("8");
    await dialog.locator("#register-cpu_cores").fill("4.5");
    await dialog.locator("#register-memory_bytes").fill("1073741824");
    await dialog.locator("#register-disk_bytes").fill("2147483648");
    await dialog.locator("#register-network_mbps").fill("1000");

    let registerAttempts = 0;
    scale.on("POST", "/nodes/register", async ({ route }) => {
      if (registerAttempts === 0) {
        registerAttempts += 1;
        await fulfillJson(
          route,
          structuredError("validation_error", "Invalid node registration", {
            field_path: "capabilities.stream_capacity",
            field_errors: [
              {
                path: "capabilities.stream_capacity",
                message: "Must be positive",
              },
            ],
          }),
          400,
        );
        return true;
      }
      if (registerAttempts === 1) {
        registerAttempts += 1;
        await fulfillJson(
          route,
          structuredError("registry_unavailable", "Registry unavailable"),
          503,
        );
        return true;
      }
      return false;
    });

    await dialog.getByRole("button", { name: "Register", exact: true }).click();
    await expect(
      dialog.getByText("Configuration request failed"),
    ).toBeVisible();
    await expect(dialog.locator("#register-stream_capacity-error")).toHaveText(
      "Enter a valid value",
    );
    await expect(dialog.locator("#register-node-id")).toHaveValue("edge-3");
    await expect(dialog.locator("#register-version")).toHaveValue("2.1.0");
    await expect(dialog.locator("#register-stream_capacity")).toHaveValue("8");
    await expect(dialog.locator("#register-gpu")).toHaveAttribute(
      "aria-checked",
      "true",
    );
    await expect(
      dialog.getByRole("button", { name: "Remove clip-v2" }),
    ).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "Remove tensorrt" }),
    ).toBeVisible();

    await dialog.getByRole("button", { name: "Register", exact: true }).click();
    await expect(
      dialog.getByText(
        "The configuration is locked or the service is temporarily unavailable. Please retry in a few seconds.",
      ),
    ).toBeVisible();
    await expect(dialog.locator("#register-node-id")).toHaveValue("edge-3");
    await expect(dialog.locator("#register-cpu_cores")).toHaveValue("4.5");

    const nodeGetsBefore = scale.callsFor("GET", "/nodes").length;
    await dialog.getByRole("button", { name: "Register", exact: true }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByText("Node edge-3 registered")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Cordon edge-3" }),
    ).toBeVisible();
    await expect
      .poll(() => scale.callsFor("GET", "/nodes").length)
      .toBeGreaterThan(nodeGetsBefore);

    const calls = scale.callsFor("POST", "/nodes/register");
    expect(calls).toHaveLength(3);
    expect(calls[2].body).toEqual({
      node_id: "edge-3",
      site_id: "front",
      version: "2.1.0",
      capabilities: {
        gpu: true,
        npu: false,
        embedding_models: ["clip-v2"],
        stream_capacity: 8,
        cpu_cores: 4.5,
        memory_bytes: 1073741824,
        disk_bytes: 2147483648,
        network_mbps: 1000,
        features: ["cuda", "tensorrt"],
      },
    });
  });

  test("cordon and uncordon nodes with confirmation, disabled submit, and error recovery", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    await page.getByRole("button", { name: "Cordon edge-1" }).click();
    let alertDialog = page.getByRole("alertdialog");
    await expect(
      alertDialog.getByRole("heading", { name: "Cordon edge-1?" }),
    ).toBeVisible();
    await expect(
      alertDialog.getByText(
        "Cordoned nodes stop accepting new camera assignments until they are uncordoned or drained.",
      ),
    ).toBeVisible();
    await alertDialog
      .getByRole("button", { name: "Cancel", exact: true })
      .click();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    expect(scale.callsFor("POST", "/nodes/edge-1/cordon")).toHaveLength(0);

    let cordonAttempts = 0;
    let releaseCordon!: () => void;
    const cordonGate = new Promise<void>((resolve) => {
      releaseCordon = resolve;
    });
    scale.on("POST", "/nodes/edge-1/cordon", async ({ route }) => {
      cordonAttempts += 1;
      if (cordonAttempts === 1) {
        await fulfillJson(
          route,
          structuredError("registry_unavailable", "Registry unavailable"),
          503,
        );
        return true;
      }
      if (cordonAttempts === 2) {
        await cordonGate;
        return false;
      }
      return false;
    });

    await page.getByRole("button", { name: "Cordon edge-1" }).click();
    alertDialog = page.getByRole("alertdialog");
    await alertDialog
      .getByRole("button", { name: "Cordon", exact: true })
      .click();
    await expect(
      alertDialog.getByText(
        "The configuration is locked or the service is temporarily unavailable. Please retry in a few seconds.",
      ),
    ).toBeVisible();
    await expect(
      alertDialog.getByRole("button", { name: "Cordon", exact: true }),
    ).toBeEnabled();

    await alertDialog
      .getByRole("button", { name: "Cordon", exact: true })
      .click();
    await expect(
      alertDialog.getByRole("button", { name: "Submitting...", exact: true }),
    ).toBeDisabled();
    releaseCordon();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Uncordon edge-1" }),
    ).toBeVisible();
    await expect(page.getByText("Cordoned", { exact: true })).toBeVisible();
    const cordonCalls = scale.callsFor("POST", "/nodes/edge-1/cordon");
    expect(cordonCalls).toHaveLength(2);
    expect(cordonCalls[1].body).toEqual({ cordoned: true });

    await page.getByRole("button", { name: "Uncordon edge-1" }).click();
    alertDialog = page.getByRole("alertdialog");
    await expect(
      alertDialog.getByRole("heading", { name: "Uncordon edge-1?" }),
    ).toBeVisible();
    await alertDialog
      .getByRole("button", { name: "Uncordon", exact: true })
      .click();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Cordon edge-1" }),
    ).toBeVisible();
    await expect(page.getByText("Cordoned", { exact: true })).toHaveCount(0);
    expect(scale.callsFor("POST", "/nodes/edge-1/uncordon")).toHaveLength(1);
  });

  test("starts, refreshes to completion, and cancels a drain", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    await page.getByRole("button", { name: "Drain edge-1" }).click();
    let dialog = page.getByRole("dialog");
    await expect(
      dialog.getByRole("heading", { name: "Drain edge-1" }),
    ).toBeVisible();
    await chooseOption(page, dialog.locator("#drain-target-node"), "edge-2");

    let startAttempts = 0;
    scale.on("POST", "/nodes/edge-1/drain", async ({ route }) => {
      if (startAttempts === 0) {
        startAttempts += 1;
        await fulfillJson(
          route,
          structuredError("scheduler_unavailable", "Scheduler unavailable"),
          503,
        );
        return true;
      }
      return false;
    });

    await dialog
      .getByRole("button", { name: "Start drain", exact: true })
      .click();
    await expect(
      dialog.getByText(
        "The configuration is locked or the service is temporarily unavailable. Please retry in a few seconds.",
      ),
    ).toBeVisible();
    await expect(dialog.locator("#drain-target-node")).toContainText("edge-2");

    await dialog
      .getByRole("button", { name: "Start drain", exact: true })
      .click();
    await expect(
      dialog.getByRole("heading", {
        name: "Drain progress for edge-1",
      }),
    ).toBeVisible();
    await expect(dialog.getByText("Remaining cameras")).toBeVisible();
    await expect(dialog.getByText("cam-1, cam-2").first()).toBeVisible();
    const startCalls = scale.callsFor("POST", "/nodes/edge-1/drain");
    expect(startCalls).toHaveLength(2);
    expect(startCalls[1].body).toEqual({ target_node_id: "edge-2" });

    const status = scale.state.drainStatuses["edge-1"];
    if (status) {
      Object.assign(status, {
        draining: false,
        completed: true,
        remaining_cameras: [],
        unmigrated_cameras: [],
        migrated_cameras: ["cam-1", "cam-2"],
        in_progress_segments: [],
        completed_at: 1700000500,
      });
    }
    const node = scale.node("edge-1");
    if (node) {
      node.draining = false;
    }
    await dialog
      .getByRole("button", { name: "Refresh progress", exact: true })
      .click();
    await expect(
      page.getByText("Drain completed. Node and migration data refreshed."),
    ).toBeVisible();
    await expect(dialog.getByText("cam-1, cam-2").first()).toBeVisible();
    await dialog
      .getByRole("button", { name: "Close", exact: true })
      .first()
      .click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Drain edge-1" }),
    ).toBeVisible();

    await page.getByRole("button", { name: "Drain edge-1" }).click();
    dialog = page.getByRole("dialog");
    await dialog
      .getByRole("button", { name: "Start drain", exact: true })
      .click();
    await expect(
      dialog.getByRole("heading", {
        name: "Drain progress for edge-1",
      }),
    ).toBeVisible();
    await dialog
      .getByRole("button", { name: "Cancel drain", exact: true })
      .click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByText("Drain cancelled for edge-1")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Drain edge-1" }),
    ).toBeVisible();
    expect(scale.callsFor("POST", "/nodes/edge-1/drain/cancel")).toHaveLength(
      1,
    );
  });

  test("recovers drain progress from a 503 error with manual refresh", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    let getAttempts = 0;
    scale.on("GET", "/nodes/edge-1/drain", async ({ route }) => {
      if (getAttempts === 0) {
        getAttempts += 1;
        await fulfillJson(
          route,
          structuredError("registry_unavailable", "Progress unavailable"),
          503,
        );
        return true;
      }
      return false;
    });

    await page.getByRole("button", { name: "Drain edge-1" }).click();
    const dialog = page.getByRole("dialog");
    await dialog
      .getByRole("button", { name: "Start drain", exact: true })
      .click();
    await expect(
      dialog.getByRole("heading", {
        name: "Drain progress for edge-1",
      }),
    ).toBeVisible();
    await expect(
      dialog.getByText("Configuration request failed"),
    ).toBeVisible();
    await expect(
      dialog.getByText(
        "The configuration is locked or the service is temporarily unavailable. Please retry in a few seconds.",
      ),
    ).toBeVisible();
    await expect(dialog.getByText("Remaining cameras")).toBeVisible();

    await dialog
      .getByRole("button", { name: "Refresh progress", exact: true })
      .click();
    await expect(dialog.getByText("Configuration request failed")).toHaveCount(
      0,
    );
    await expect(dialog.getByText("Remaining cameras")).toBeVisible();
    expect(
      scale.callsFor("GET", "/nodes/edge-1/drain").length,
    ).toBeGreaterThanOrEqual(2);
  });

  test("shows desired state, handles 304 refresh, non-converged updates, 404 and errors", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    await page
      .getByRole("button", { name: "View desired state for edge-1" })
      .click();
    let dialog = page.getByRole("dialog");
    await expect(
      dialog.getByRole("heading", { name: "Desired state for edge-1" }),
    ).toBeVisible();
    await expect(dialog.getByText("Desired version")).toBeVisible();
    await expect(dialog.getByText("Applied version")).toBeVisible();
    await expect(dialog.getByText("Config version")).toBeVisible();
    await expect(dialog.getByText("ETag")).toBeVisible();
    await expect(dialog.getByText("Convergence state")).toBeVisible();
    await expect(dialog.getByText("Last reported at")).toBeVisible();
    await expect(dialog.getByText("Pending changes")).toBeVisible();
    await expect(dialog.getByText("Conditions", { exact: true })).toBeVisible();
    await expect(dialog.getByText("Error", { exact: true })).toBeVisible();
    await expect(dialog.getByText("Converged", { exact: true })).toHaveCount(2);
    await expect(dialog.getByText("Yes", { exact: true })).toBeVisible();
    await expect(
      dialog.getByText("ConfigLoaded: True (Applied)"),
    ).toBeVisible();
    await expect(dialog.getByText("Desired state payload")).toBeVisible();
    await expect(dialog.locator("pre")).toContainText('"version": 5');

    await dialog.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(
      dialog.getByText("Desired state is up to date (304 Not Modified)."),
    ).toBeVisible();
    await expect(dialog.locator("pre")).toContainText('"version": 5');

    const stateRequests = scale.callsFor("GET", "/nodes/edge-1/desired-state");
    const payloadRequests = stateRequests.filter(
      (call) => call.path === "/nodes/edge-1/desired-state",
    );
    expect(payloadRequests).toHaveLength(2);
    expect(payloadRequests[0].headers["if-none-match"]).toBeUndefined();
    expect(payloadRequests[1].headers["if-none-match"]).toBe('"desired-5"');

    const desiredStatus = scale.state.desiredStatuses["edge-1"];
    if (desiredStatus) {
      Object.assign(desiredStatus, {
        desired_version: 6,
        applied_version: 5,
        etag: '"desired-6"',
        convergence_state: "apply_failed",
        state: "apply_failed",
        converged: false,
        pending_changes: ["camera:cam-2"],
        error: "Apply failed on edge-1",
        conditions: [
          { type: "ConfigApplied", status: "False", reason: "ApplyFailed" },
        ],
        updated_at: 1700000200,
        last_reported_at: 1700000200,
      });
    }
    scale.state.desiredPayloads["edge-1"] = {
      node_id: "edge-1",
      version: 6,
      config: { site: "front", desired: true },
    };

    await dialog.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(
      dialog.getByText("Apply failed", { exact: true }).first(),
    ).toBeVisible();
    await expect(dialog.getByText("No", { exact: true })).toBeVisible();
    await expect(dialog.getByText("camera:cam-2")).toBeVisible();
    await expect(dialog.getByText("Apply failed on edge-1")).toBeVisible();
    await expect(
      dialog.getByText("ConfigApplied: False (ApplyFailed)"),
    ).toBeVisible();
    await expect(dialog.locator("pre")).toContainText('"version": 6');
    await dialog
      .getByRole("button", { name: "Close", exact: true })
      .first()
      .click();
    await expect(page.getByRole("dialog")).toHaveCount(0);

    await page
      .getByRole("button", { name: "View desired state for edge-2" })
      .click();
    dialog = page.getByRole("dialog");
    await expect(
      dialog.getByRole("heading", { name: "Desired state for edge-2" }),
    ).toBeVisible();
    await expect(dialog.getByText("Desired state unavailable")).toBeVisible();
    await expect(
      dialog.getByText(
        "This node is not configured for desired-state management, or its configuration was removed.",
      ),
    ).toBeVisible();
    await expect(dialog.getByText("Configuration request failed")).toHaveCount(
      0,
    );
    await dialog
      .getByRole("button", { name: "Close", exact: true })
      .first()
      .click();
    await expect(page.getByRole("dialog")).toHaveCount(0);

    let statusFailed = false;
    scale.on("GET", "/nodes/edge-1/desired-state/status", async ({ route }) => {
      if (statusFailed) {
        return false;
      }
      statusFailed = true;
      await fulfillJson(
        route,
        structuredError("registry_unavailable", "Status unavailable"),
        503,
      );
      return true;
    });
    await page
      .getByRole("button", { name: "View desired state for edge-1" })
      .click();
    dialog = page.getByRole("dialog");
    await expect(
      dialog.getByText("Configuration request failed"),
    ).toBeVisible();
    await expect(
      dialog.getByText(
        "The configuration is locked or the service is temporarily unavailable. Please retry in a few seconds.",
      ),
    ).toBeVisible();
    await dialog.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(dialog.getByText("Configuration request failed")).toHaveCount(
      0,
    );
    await expect(dialog.getByText("Desired version")).toBeVisible();
  });

  test("deletes a runtime node after confirmation and preserves edge node configuration", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    const deleteButton = page.getByRole("button", {
      name: "Delete runtime node edge-1",
      exact: true,
    });
    await deleteButton.click();
    let alertDialog = page.getByRole("alertdialog");
    await expect(
      alertDialog.getByRole("heading", {
        name: "Delete runtime node edge-1?",
      }),
    ).toBeVisible();
    await expect(
      alertDialog.getByText(
        "Persisted edge node configuration, desired-state history, and lease history are preserved. You can register the node again later.",
      ),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(deleteButton).toBeFocused();
    expect(scale.callsFor("DELETE", "/nodes/edge-1")).toHaveLength(0);

    await deleteButton.click();
    alertDialog = page.getByRole("alertdialog");
    await alertDialog
      .getByRole("button", { name: "Cancel", exact: true })
      .click();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(deleteButton).toBeFocused();
    expect(scale.callsFor("DELETE", "/nodes/edge-1")).toHaveLength(0);

    let deleteAttempts = 0;
    let releaseDelete!: () => void;
    const deleteGate = new Promise<void>((resolve) => {
      releaseDelete = resolve;
    });
    scale.on("DELETE", "/nodes/edge-1", async () => {
      deleteAttempts += 1;
      await deleteGate;
      return false;
    });
    const sitesBefore = scale.callsFor("GET", "/sites").length;
    const nodesBefore = scale.callsFor("GET", "/nodes").length;

    await deleteButton.click();
    alertDialog = page.getByRole("alertdialog");
    await alertDialog
      .getByRole("button", { name: "Delete runtime node", exact: true })
      .click();
    await expect(
      alertDialog.getByRole("button", { name: "Deleting...", exact: true }),
    ).toBeDisabled();
    await expect(
      alertDialog.getByRole("button", { name: "Cancel", exact: true }),
    ).toBeDisabled();
    await expect.poll(() => deleteAttempts).toBe(1);
    releaseDelete();

    await expect(page.getByText("Runtime node edge-1 deleted")).toBeVisible();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(deleteButton).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "View desired state for edge-1" }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", {
        name: "Delete edge node config edge-1",
        exact: true,
      }),
    ).toBeVisible();
    expect(deleteAttempts).toBe(1);
    await expect
      .poll(() => scale.callsFor("GET", "/nodes").length)
      .toBeGreaterThan(nodesBefore);
    await expect
      .poll(() => scale.callsFor("GET", "/sites").length)
      .toBeGreaterThan(sitesBefore);
  });

  test("keeps a runtime node when deletion is rejected because it is in use", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    scale.on("DELETE", "/nodes/edge-1", async ({ route }) => {
      await fulfillJson(
        route,
        structuredError("node_in_use", "Node is draining or has leases", {
          node_id: "edge-1",
          draining: true,
          active_cameras: ["cam-1", "cam-2"],
        }),
        409,
      );
      return true;
    });
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    const deleteButton = page.getByRole("button", {
      name: "Delete runtime node edge-1",
      exact: true,
    });
    await deleteButton.click();
    const alertDialog = page.getByRole("alertdialog");
    await alertDialog
      .getByRole("button", { name: "Delete runtime node", exact: true })
      .click();
    await expect(
      alertDialog.getByText(
        "This node cannot be deleted while it is draining or still owns active camera leases.",
      ),
    ).toBeVisible();
    await expect(
      alertDialog.getByText(
        "The node is currently draining. Cancel the drain before deleting it.",
      ),
    ).toBeVisible();
    await expect(
      alertDialog.getByText("Active cameras: cam-1, cam-2"),
    ).toBeVisible();
    await expect(
      alertDialog.getByRole("button", {
        name: "Delete runtime node",
        exact: true,
      }),
    ).toBeEnabled();

    await alertDialog
      .getByRole("button", { name: "Cancel", exact: true })
      .click();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(deleteButton).toBeVisible();
    await expect(
      page.getByRole("button", { name: "View desired state for edge-1" }),
    ).toBeVisible();
  });

  test("retries runtime node deletion after a 503 error", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    let attempts = 0;
    scale.on("DELETE", "/nodes/edge-1", async ({ route }) => {
      attempts += 1;
      if (attempts === 1) {
        await fulfillJson(
          route,
          structuredError("registry_unavailable", "Registry unavailable"),
          503,
        );
        return true;
      }
      return false;
    });
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    const deleteButton = page.getByRole("button", {
      name: "Delete runtime node edge-1",
      exact: true,
    });
    await deleteButton.click();
    const alertDialog = page.getByRole("alertdialog");
    const confirmButton = alertDialog.getByRole("button", {
      name: "Delete runtime node",
      exact: true,
    });
    await confirmButton.click();
    await expect(
      alertDialog.getByText(
        "The configuration is locked or the service is temporarily unavailable. Please retry in a few seconds.",
      ),
    ).toBeVisible();
    await expect(confirmButton).toBeEnabled();

    await confirmButton.click();
    await expect(page.getByText("Runtime node edge-1 deleted")).toBeVisible();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(deleteButton).toHaveCount(0);
    expect(attempts).toBe(2);
  });

  test("shows localized runtime node deletion permission and not-found errors", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    let attempts = 0;
    scale.on("DELETE", "/nodes/edge-2", async ({ route }) => {
      attempts += 1;
      if (attempts === 1) {
        await fulfillJson(
          route,
          structuredError("permission_denied", "Administrator required"),
          403,
        );
        return true;
      }
      if (attempts === 2) {
        await fulfillJson(
          route,
          structuredError("not_found", "Node edge-2 was not found"),
          404,
        );
        return true;
      }
      return false;
    });
    await scale.install();
    await openScale(frigateApp);
    await openNodes(frigateApp);

    const deleteButton = page.getByRole("button", {
      name: "Delete runtime node edge-2",
      exact: true,
    });
    await deleteButton.click();
    const alertDialog = page.getByRole("alertdialog");
    const confirmButton = alertDialog.getByRole("button", {
      name: "Delete runtime node",
      exact: true,
    });
    await confirmButton.click();
    await expect(
      alertDialog.getByText(
        "You do not have permission to perform this action. Administrator access is required.",
      ),
    ).toBeVisible();

    await confirmButton.click();
    await expect(
      alertDialog.getByText(
        "The requested site, edge node, or desired state was not found.",
      ),
    ).toBeVisible();
    await alertDialog
      .getByRole("button", { name: "Cancel", exact: true })
      .click();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(deleteButton).toBeVisible();
    expect(attempts).toBe(2);
  });

  test("localizes management dialogs in Chinese with keyboard focus restoration", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    await page.addInitScript(() => {
      localStorage.setItem("frigate-ui-language", "zh-CN");
    });
    const scale = new ScaleMock(page);
    await scale.install();
    await frigateApp.goto("/system#scale");

    const newSiteButton = page.getByRole("button", {
      name: "新建站点",
      exact: true,
    });
    await expect(newSiteButton).toBeVisible();
    await newSiteButton.click();
    const dialog = page.getByRole("dialog");
    await expect(
      dialog.getByRole("heading", { name: "新建站点" }),
    ).toBeVisible();
    await expect(dialog.getByLabel("站点 ID")).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "保存", exact: true }),
    ).toBeVisible();
    await dialog.getByRole("button", { name: "保存", exact: true }).click();
    await expect(dialog.locator("#site-id-error")).toHaveText(
      "请输入不超过 128 个字符的非空标识符，不能包含空格、斜杠或反斜杠",
    );

    await page.keyboard.press("Tab");
    await expect(dialog.locator(":focus")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(newSiteButton).toBeFocused();

    await page.getByRole("radio", { name: "节点", exact: true }).click();
    const runtimeDeleteButton = page.getByRole("button", {
      name: "删除运行时节点 edge-1",
      exact: true,
    });
    await expect(runtimeDeleteButton).toBeVisible();
    await runtimeDeleteButton.click();
    const runtimeDeleteDialog = page.getByRole("alertdialog");
    await expect(
      runtimeDeleteDialog.getByRole("heading", {
        name: "删除运行时节点 edge-1？",
      }),
    ).toBeVisible();
    await expect(
      runtimeDeleteDialog.getByText(
        "持久化的边缘节点配置、期望状态历史和租约历史会被保留。之后可以重新注册该节点。",
      ),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("alertdialog")).toHaveCount(0);
    await expect(runtimeDeleteButton).toBeFocused();

    await page.getByRole("radio", { name: "放置", exact: true }).click();
    await expect(
      page.getByRole("columnheader", { name: "租约代次", exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole("columnheader", { name: "Epoch", exact: true }),
    ).toHaveCount(0);
  });
});
