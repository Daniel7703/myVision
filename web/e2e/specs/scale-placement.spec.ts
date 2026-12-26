import { test, expect, type FrigateApp } from "../fixtures/frigate-test";
import { ScaleMock } from "../helpers/scale-mock";

async function openScale(frigateApp: FrigateApp) {
  await frigateApp.goto("/system#scale");
  await expect(
    frigateApp.page.getByRole("radio", { name: "Sites", exact: true }),
  ).toBeVisible();
}

async function openPlacement(frigateApp: FrigateApp) {
  await openScale(frigateApp);
  await frigateApp.page
    .getByRole("radio", { name: "Placement", exact: true })
    .click();
  await expect(frigateApp.page.locator("#placement-filter-site")).toBeVisible();
}

async function openSection(frigateApp: FrigateApp, name: string) {
  await openScale(frigateApp);
  await frigateApp.page.getByRole("radio", { name, exact: true }).click();
}

test.describe("Scale placement and operations @mobile", () => {
  test.use({
    expectedErrors: [
      /status of (?:400|403|404|409|503)|503 Service Unavailable|net::ERR_FAILED/,
    ],
  });

  test("lists placement state, filters cameras, and assigns a camera", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openPlacement(frigateApp);

    await expect(page.getByText("front_door")).toBeVisible();
    await expect(
      page.getByText("Assign a site to this camera before placing it"),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Assign camera lobby" }),
    ).toHaveCount(0);

    await page.locator("#placement-filter-site").selectOption("front");
    await expect(page.getByText("garage")).toBeVisible();
    await expect
      .poll(() =>
        scale
          .callsFor("GET", "/placements")
          .some((call) => call.url.searchParams.get("site_id") === "front"),
      )
      .toBe(true);
    await page.getByRole("button", { name: "Clear filters" }).click();

    await page
      .getByRole("button", { name: "Assign camera front_door", exact: true })
      .click();
    const dialog = page.getByRole("dialog");
    await expect(
      dialog.getByText("Scheduler precheck", { exact: true }),
    ).toBeVisible();
    await expect(dialog.getByText("Accepted by edge-1")).toBeVisible();
    await dialog
      .getByRole("button", { name: "Assign camera", exact: true })
      .click();
    await expect
      .poll(
        () =>
          scale.state.placements.find((item) => item.camera_id === "front_door")
            ?.state,
      )
      .toBe("active");
    await expect(page.getByRole("cell", { name: "Active" })).toBeVisible();
  });

  test("blocks unavailable hard affinity and restores focus on cancel", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    scale.state.nodes = scale.state.nodes.map((node) =>
      node.node_id === "edge-1" ? { ...node, cordoned: true } : node,
    );
    await openPlacement(frigateApp);

    const assignButton = page.getByRole("button", {
      name: "Assign camera garage",
      exact: true,
    });
    await assignButton.click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText(/Blocked:/)).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "Assign camera", exact: true }),
    ).toBeDisabled();
    const assignCalls = scale.callsFor("POST", "/placements").length;
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    expect(scale.callsFor("POST", "/placements")).toHaveLength(assignCalls);
    await expect(assignButton).toBeFocused();

    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(
      page.getByRole("button", { name: "Assign camera garage" }),
    ).toBeVisible();
  });

  test("releases an active camera placement with epoch and history hint", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    const front = scale.state.placements.find(
      (item) => item.camera_id === "front_door",
    )!;
    Object.assign(front, {
      node_id: "edge-1",
      state: "active",
      epoch: 3,
      fencing_token: 3,
      granted_at: 1700000000,
      expires_at: 1700000300,
      grace_until: 1700000310,
    });
    await openPlacement(frigateApp);

    await page
      .getByRole("button", { name: "Release camera front_door", exact: true })
      .click();
    const alert = page.getByRole("alertdialog");
    await expect(alert.getByText(/No automatic reassignment/i)).toBeVisible();
    await alert
      .getByRole("button", { name: "Release camera", exact: true })
      .click();
    await expect
      .poll(() =>
        scale
          .callsFor("DELETE", "/placements/front_door")[0]
          ?.url.searchParams.get("expected_epoch"),
      )
      .toBe("3");
    await expect(page.getByRole("cell", { name: "Released" })).toBeVisible();
  });

  test("capacity filters, time window, and scheduler status render", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openSection(frigateApp, "Capacity");

    await page.locator("#capacity-filter-node").fill("edge-1");
    await page.locator("#capacity-filter-camera").fill("front");
    await page.locator("#capacity-filter-window").selectOption("21600");
    await expect
      .poll(() =>
        scale
          .callsFor("GET", "/capacity/summary")
          .some(
            (call) =>
              call.url.searchParams.get("node_id") === "edge-1" &&
              call.url.searchParams.get("camera_id") === "front" &&
              call.url.searchParams.get("window_seconds") === "21600",
          ),
      )
      .toBe(true);
    await page.locator("#capacity-filter-window").selectOption("3600");
    await expect
      .poll(() =>
        scale
          .callsFor("GET", "/capacity/summary")
          .some(
            (call) => call.url.searchParams.get("window_seconds") === "3600",
          ),
      )
      .toBe(true);
    await expect(page.getByText("Scheduler status")).toBeVisible();
    await expect(page.getByText("edge-1").last()).toBeVisible();
    await expect(page.getByText("Capabilities")).toBeVisible();
  });

  test("edits runtime node capabilities and refreshes node summary", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openSection(frigateApp, "Nodes");
    await expect(page.getByText("Runtime nodes")).toBeVisible();
    await expect(page.getByText(/gpu:true/)).toBeVisible();

    await page
      .getByRole("button", { name: "Edit capabilities for edge-1" })
      .click();
    const dialog = page.getByRole("dialog");
    await dialog.locator("#capabilities-npu").click();
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect
      .poll(() => scale.callsFor("PATCH", "/nodes/edge-1/capabilities").length)
      .toBe(1);
    await expect(page.getByText(/npu:true/)).toBeVisible();
  });

  test("filters migrations and shows reassign result summary", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    scale.state.migrations = [
      {
        camera_id: "front_door",
        from_node_id: "edge-1",
        to_node_id: "edge-2",
        from_epoch: 1,
        to_epoch: 2,
        migrated: true,
        outcome: "migrated",
        reason: null,
        attempted_at: 1700000000,
      },
    ];
    scale.state.unresolvedInterruptions = [
      {
        interruption_id: 1,
        camera_id: "garage",
        previous_node_id: "edge-2",
        previous_epoch: 1,
      },
    ];
    await openSection(frigateApp, "Migrations");
    await page.locator("#migration-filter-from-node").fill("edge-1");
    await page.locator("#migration-filter-to-node").fill("edge-2");
    await page.locator("#migration-filter-outcome").selectOption("migrated");
    await expect
      .poll(() =>
        scale
          .callsFor("GET", "/migrations")
          .some(
            (call) =>
              call.url.searchParams.get("from_node_id") === "edge-1" &&
              call.url.searchParams.get("to_node_id") === "edge-2" &&
              call.url.searchParams.get("outcome") === "migrated",
          ),
      )
      .toBe(true);
    await page.getByRole("button", { name: "Clear filters" }).click();

    await page
      .getByRole("button", { name: "Reassign expired cameras" })
      .click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", { name: "Reassign expired" }).click();
    await expect(dialog.getByText(/Reassigned 0 camera/)).toBeVisible();
    await expect(
      dialog.getByText(/Unresolved interruptions: garage/),
    ).toBeVisible();
    expect(scale.callsFor("POST", "/migrations/reassign")).toHaveLength(1);
  });

  test("shows retention viewer 404 and filters media index", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openSection(frigateApp, "Indexes");
    await expect(page.getByText("Effective retention policy")).toBeVisible();
    await expect(page.getByText("30d")).toBeVisible();
    await page.locator("#retention-filter-site").fill("missing");
    await expect
      .poll(() => page.getByText(/could not be found|not found/i).count())
      .toBeGreaterThan(0);

    await page.locator("#retention-filter-site").fill("front");
    await page.locator("#media-filter-node").fill("edge-1");
    await page.locator("#media-filter-kind").selectOption("event_clip");
    await page.locator("#media-filter-available").selectOption("unavailable");
    await expect
      .poll(() =>
        scale
          .callsFor("GET", "/media/index")
          .some(
            (call) =>
              call.url.searchParams.get("node_id") === "edge-1" &&
              call.url.searchParams.get("kind") === "event_clip" &&
              call.url.searchParams.get("available") === "false",
          ),
      )
      .toBe(true);
  });

  test("assigns a site to a camera without one and enables placement", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    await scale.install();
    await openPlacement(frigateApp);

    await expect(
      page.getByText("Assign a site to this camera before placing it"),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Assign camera lobby" }),
    ).toHaveCount(0);

    await page
      .getByRole("button", { name: "Change site for lobby", exact: true })
      .click();
    const dialog = page.getByRole("dialog");
    await dialog.locator("#camera-site-select").selectOption("front");
    await dialog
      .getByRole("button", { name: "Save site", exact: true })
      .click();
    await expect
      .poll(() => {
        const body = scale.callsFor("PUT", "/cameras/lobby/site")[0]?.body;
        return body && typeof body === "object"
          ? (body as { site?: string }).site
          : null;
      })
      .toBe("front");
    await expect(dialog).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Assign camera lobby", exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText("Assign a site to this camera before placing it"),
    ).toHaveCount(0);
  });

  test("keeps scale section tabs visible for tall placement and index content", async ({
    frigateApp,
  }) => {
    const page = frigateApp.page;
    const scale = new ScaleMock(page);
    const template = scale.state.placements[0];
    for (let index = 0; index < 30; index += 1) {
      scale.state.placements.push({
        ...template,
        camera_id: `extra-${index}`,
        site_id: "front",
      });
    }
    await scale.install();
    await openPlacement(frigateApp);

    const sitesTab = page.getByRole("radio", { name: "Sites", exact: true });
    const indexesTab = page.getByRole("radio", {
      name: "Indexes",
      exact: true,
    });
    await expect(page.locator("#placement-filter-site")).toBeVisible();
    await expect(sitesTab).toBeVisible();

    await indexesTab.click();
    await expect(page.getByText("Effective retention policy")).toBeVisible();
    await expect(
      page.getByRole("radio", { name: "Sites", exact: true }),
    ).toBeVisible();
    await sitesTab.click();
    await expect(sitesTab).toHaveAttribute("aria-checked", "true");
  });
});
