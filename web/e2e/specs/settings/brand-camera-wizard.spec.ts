/**
 * Add-camera wizard -- brand cloud account cameras.
 *
 * The brand branch replaces the stream-address steps with: choose a provider,
 * enter the account credentials the provider declares, discover and select a
 * device, then name and confirm. Providers, discovery and creation are mocked
 * because the brand endpoints are not part of the default API mocker.
 */

import { test, expect } from "../../fixtures/frigate-test";
import type { Locator, Page } from "@playwright/test";

const PROVIDER = {
  id: "reolink",
  display_name: "Reolink",
  capabilities: ["discovery", "live_stream"],
  discovery_scope: "lan",
  credential_fields: [
    {
      name: "host",
      title: "Host",
      kind: "host",
      required: true,
      description: "Hostname or IP address of the camera or NVR.",
    },
    {
      name: "username",
      title: "Username",
      kind: "username",
      required: true,
    },
    {
      name: "password",
      title: "Password",
      kind: "password",
      required: true,
    },
  ],
  interface: {
    source: "vendor_documented_local_interface",
    documentation: "Reolink HTTP and RTSP interface",
    endpoints: ["GET /api.cgi?cmd=GetDevInfo"],
    min_version: null,
  },
  constraints: {
    supported_models: ["RLC-810A", "RLC-520A"],
    required_firmware: "v3.1.0.0 or newer",
    network_requirements: [
      "The camera must be reachable on the local network.",
    ],
    capability_gaps: ["Event clips are not available."],
    known_limitations: ["Only the main stream is used."],
    stream_source_ttl_seconds: 300,
  },
};

const DEVICES = [
  {
    device_id: "dev-1",
    name: "Front Door Cam",
    online: true,
    available: true,
    bound_camera: null,
    constraint_message: null,
  },
  {
    device_id: "dev-2",
    name: "Backyard Cam",
    online: false,
    available: true,
    bound_camera: null,
    constraint_message: null,
  },
];

type RouteResult = {
  status?: number;
  json: unknown;
};

type BrandRoutes = {
  providers?: RouteResult;
  accounts?: unknown[];
  accountSave?: RouteResult;
  discover?: RouteResult;
  create?: RouteResult;
};

type BrandCalls = {
  accountSave: Record<string, unknown>[];
  discover: string[];
  create: Record<string, unknown>[];
};

async function installBrandRoutes(
  page: Page,
  options: BrandRoutes = {},
): Promise<BrandCalls> {
  const calls: BrandCalls = { accountSave: [], discover: [], create: [] };

  await page.route("**/api/brand_cameras/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();

    if (path.endsWith("/providers")) {
      const result = options.providers ?? {
        json: { providers: [PROVIDER] },
      };
      return route.fulfill({ status: result.status ?? 200, json: result.json });
    }

    if (path.endsWith("/accounts") && method === "GET") {
      return route.fulfill({ json: { accounts: options.accounts ?? [] } });
    }

    if (path.endsWith("/discover")) {
      calls.discover.push(path);
      const result = options.discover ?? {
        json: {
          success: true,
          provider: "reolink",
          scope: "lan",
          devices: DEVICES,
        },
      };
      return route.fulfill({ status: result.status ?? 200, json: result.json });
    }

    if (path.includes("/accounts/") && method === "PUT") {
      calls.accountSave.push(request.postDataJSON() as Record<string, unknown>);
      const result = options.accountSave ?? {
        json: {
          success: true,
          account: {
            id: "home",
            provider: "reolink",
            credentials: {},
            cameras: [],
          },
          refreshed_cameras: [],
          failed_cameras: [],
        },
      };
      return route.fulfill({ status: result.status ?? 200, json: result.json });
    }

    if (path.endsWith("/cameras") && method === "POST") {
      calls.create.push(request.postDataJSON() as Record<string, unknown>);
      const result = options.create ?? {
        json: {
          success: true,
          camera: {
            camera: "brand_cam",
            provider: "reolink",
            account: "home",
            device_id: "dev-1",
            device_name: "Front Door Cam",
            stream_name: "brand_cam",
            last_error: null,
            last_error_code: null,
            last_error_at: null,
          },
          restart_required: true,
          go2rtc_restarted: true,
        },
      };
      return route.fulfill({ status: result.status ?? 200, json: result.json });
    }

    return route.fulfill({
      status: 404,
      json: {
        success: false,
        code: "not_found",
        message: "Unknown brand camera route.",
      },
    });
  });

  return calls;
}

async function openBrandWizard(page: Page): Promise<Locator> {
  await page.getByRole("button", { name: /Add New Camera/i }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await dialog
    .getByRole("button", { name: "Use a brand cloud account" })
    .click();
  await expect(dialog.getByTestId("brand-camera-wizard")).toBeVisible();
  return dialog;
}

async function chooseProvider(dialog: Locator) {
  await dialog.locator("#brand-provider-option-reolink").click();
  await expect(dialog.getByTestId("brand-provider-details")).toBeVisible();
  await dialog.getByRole("button", { name: /^Continue$/i }).click();
}

async function fillAccount(dialog: Locator) {
  await dialog.locator("#brand-account-id").fill("home");
  await dialog.locator("#brand-credential-host").fill("10.0.0.2");
  await dialog.locator("#brand-credential-username").fill("admin");
  await dialog.locator("#brand-credential-password").fill("s3cret");
  await dialog.getByRole("button", { name: /^Continue$/i }).click();
}

test.describe("brand camera wizard @medium", () => {
  test.beforeEach(async ({ frigateApp }) => {
    // not in the default mock; unmocked they 500 and trip the error collector
    await frigateApp.page.route("**/api/config/raw_paths", (route) =>
      route.fulfill({ json: {} }),
    );
    await frigateApp.page.route("**/api/onvif/probe**", (route) =>
      route.fulfill({ json: { success: false } }),
    );
    await frigateApp.page.route("**/api/local_cameras/cameras", (route) =>
      route.fulfill({ json: { cameras: [] } }),
    );
    await frigateApp.goto("/settings?page=cameraManagement");
    await expect(
      frigateApp.page.getByRole("heading", { name: /Manage Cameras/i }),
    ).toBeVisible();
  });

  test("offers the brand source and shows the provider constraints", async ({
    frigateApp,
  }) => {
    await installBrandRoutes(frigateApp.page);
    const dialog = await openBrandWizard(frigateApp.page);

    await dialog.locator("#brand-provider-option-reolink").click();
    const details = dialog.getByTestId("brand-provider-details");
    await expect(details).toBeVisible();
    await expect(details.getByText("RLC-810A")).toBeVisible();
    await expect(details.getByText("v3.1.0.0 or newer")).toBeVisible();
    await expect(
      details.getByText("The camera must be reachable on the local network."),
    ).toBeVisible();
    await expect(
      details.getByText("Only the main stream is used."),
    ).toBeVisible();

    // an undeclared capability must be marked, never silently omitted
    await expect(
      dialog.getByTestId("brand-capability-event_clips"),
    ).toContainText("not declared");
    await expect(
      dialog.getByTestId("brand-capability-reason-event_clips"),
    ).toBeVisible();
  });

  test("shows the readable message when discovery fails", async ({
    frigateApp,
  }) => {
    await installBrandRoutes(frigateApp.page, {
      discover: {
        status: 502,
        json: {
          success: false,
          code: "network_unreachable",
          message: "The account host could not be reached.",
        },
      },
    });
    const dialog = await openBrandWizard(frigateApp.page);

    await chooseProvider(dialog);
    await fillAccount(dialog);

    await expect(
      dialog.getByText("The account host could not be reached."),
    ).toBeVisible();
    await expect(dialog.getByTestId("brand-device-list")).toHaveCount(0);
  });

  test("keeps everything entered when the camera name is taken", async ({
    frigateApp,
  }) => {
    const calls = await installBrandRoutes(frigateApp.page, {
      create: {
        status: 409,
        json: {
          success: false,
          code: "name_conflict",
          message: "A camera named front_door already exists.",
        },
      },
    });
    const dialog = await openBrandWizard(frigateApp.page);

    await chooseProvider(dialog);
    await fillAccount(dialog);
    await dialog.locator("#brand-device-option-dev-1").click();
    await dialog.getByRole("button", { name: /^Continue$/i }).click();

    await dialog.locator("#brand-camera-name").fill("front_door");
    await dialog.getByRole("button", { name: "Create camera" }).click();

    await expect(
      dialog.getByText("A camera named front_door already exists."),
    ).toBeVisible();
    await expect(dialog.locator("#brand-camera-name")).toHaveValue(
      "front_door",
    );
    await expect(dialog.getByTestId("brand-summary")).toContainText("home");
    await expect(dialog.getByTestId("brand-summary")).toContainText(
      "Front Door Cam",
    );
    expect(calls.create).toHaveLength(1);
  });

  test("creates a brand camera from the selected device", async ({
    frigateApp,
  }) => {
    const calls = await installBrandRoutes(frigateApp.page);
    const dialog = await openBrandWizard(frigateApp.page);

    await chooseProvider(dialog);
    await fillAccount(dialog);
    await dialog.locator("#brand-device-option-dev-1").click();
    await dialog.getByRole("button", { name: /^Continue$/i }).click();

    await dialog.locator("#brand-camera-name").fill("brand_cam");
    await dialog.getByRole("button", { name: "Create camera" }).click();

    await expect.poll(() => calls.create.length).toBe(1);
    expect(calls.create[0]).toMatchObject({
      name: "brand_cam",
      account: "home",
      device_id: "dev-1",
    });
    await expect(dialog).toBeHidden();
  });
});
