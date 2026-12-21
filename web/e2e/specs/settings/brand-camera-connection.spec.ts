/**
 * Camera connection information for brand cloud cameras -- MEDIUM tier.
 *
 * A brand camera has no editable address: the section shows the provider, the
 * account, the device and the address the camera actually consumes, and only
 * the binding can be changed. Credentials stay masked until an explicit
 * reveal, which reuses the raw connection endpoint and is dropped again when
 * the dialog closes.
 */

import { test, expect } from "../../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import type { CameraConnectionDetail } from "../../../src/types/cameraConnection";

const BRAND_DETAIL: CameraConnectionDetail = {
  camera: "front_door",
  source_type: "brand",
  upstream: null,
  inputs: [
    {
      path: "rtsp://127.0.0.1:8554/front_door",
      roles: ["detect", "record"],
      restream: true,
      restream_name: "front_door",
      editable: false,
    },
  ],
  go2rtc_stream: {
    name: "front_door",
    source_type: "brand",
    source: ["rtsp://127.0.0.1:8554/front_door"],
    shared: false,
    cameras: ["front_door"],
    editable: false,
  },
  webui_url: null,
  onvif_host: null,
  status: {
    configured: true,
    online: true,
    last_publish_at: null,
    never_published: true,
    error: null,
  },
  capabilities: {
    edit_source: false,
    edit_binding: true,
    read_only: false,
    credentials: true,
    clear_credential: false,
    manage_pairing: false,
    manage_publish: false,
    requires_restart: true,
  },
  brand: {
    provider: "reolink",
    provider_name: "Reolink",
    account: "home",
    device_id: "dev-1",
    device_name: "Front Door Cam",
    stream_name: "front_door",
    credentials: { username: "admin", password: "********" },
    last_error: null,
    last_error_code: null,
  },
};

const RAW_BRAND_DETAIL: CameraConnectionDetail = {
  ...BRAND_DETAIL,
  brand: {
    ...BRAND_DETAIL.brand!,
    credentials: { username: "admin", password: "s3cret" },
  },
};

const ACCOUNTS = [
  {
    id: "home",
    provider: "reolink",
    credentials: {},
    cameras: ["front_door"],
  },
  {
    id: "office",
    provider: "reolink",
    credentials: {},
    cameras: [],
  },
];

const DEVICES = [
  {
    device_id: "dev-1",
    name: "Front Door Cam",
    online: true,
    available: true,
    bound_camera: "front_door",
    constraint_message: null,
  },
  {
    device_id: "dev-2",
    name: "Backyard Cam",
    online: true,
    available: true,
    bound_camera: null,
    constraint_message: null,
  },
];

type BindingUpdate = {
  source?: string;
  account?: string;
  device_id?: string;
};

async function installRoutes(
  page: Page,
  options: {
    detail?: CameraConnectionDetail;
    raw?: CameraConnectionDetail;
    onUpdate?: (body: BindingUpdate) => void;
    updateResponse?: (body: BindingUpdate) => {
      status: number;
      json: Record<string, unknown>;
    };
  } = {},
) {
  const detail = options.detail ?? BRAND_DETAIL;

  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: {} }),
  );
  await page.route("**/api/brand_cameras/accounts", (route) =>
    route.fulfill({ json: { accounts: ACCOUNTS } }),
  );
  await page.route("**/api/brand_cameras/accounts/*/discover", (route) =>
    route.fulfill({
      json: {
        success: true,
        provider: "reolink",
        scope: "lan",
        devices: DEVICES,
      },
    }),
  );
  await page.route("**/api/cameras/front_door/connection/raw", (route) =>
    route.fulfill({ json: options.raw ?? RAW_BRAND_DETAIL }),
  );
  await page.route("**/api/cameras/front_door/connection", (route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON() as BindingUpdate;
      options.onUpdate?.(body);

      if (options.updateResponse) {
        const response = options.updateResponse(body);
        return route.fulfill({
          status: response.status,
          json: response.json,
        });
      }

      return route.fulfill({
        json: {
          success: true,
          applied: true,
          restart_required: true,
          warnings: [],
          camera: {
            ...detail,
            brand: {
              ...detail.brand!,
              device_id: body.device_id ?? detail.brand!.device_id,
              device_name: "Backyard Cam",
            },
          },
        },
      });
    }

    return route.fulfill({ json: detail });
  });
}

async function openConnectionEditor(page: Page) {
  const row = page.getByText("Front Door", { exact: true }).locator("..");
  await row.getByRole("button", { name: "Edit camera details" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByTestId("camera-connection-section")).toBeVisible();
  return dialog;
}

test.describe("brand camera connection @medium", () => {
  test.beforeEach(async ({ frigateApp }) => {
    await frigateApp.page.route("**/api/local_cameras/cameras", (route) =>
      route.fulfill({ json: { cameras: [] } }),
    );
    await frigateApp.goto("/settings?page=cameraManagement");
    await expect(
      frigateApp.page.getByRole("heading", { name: /Manage Cameras/i }),
    ).toBeVisible();
  });

  test("shows the brand source, binding and consumed address", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page);
    const dialog = await openConnectionEditor(frigateApp.page);
    const section = dialog.getByTestId("camera-connection-section");

    await expect(section.getByText("Brand cloud camera")).toBeVisible();
    await expect(section.getByTestId("brand-connection-provider")).toHaveText(
      "Reolink",
    );
    await expect(section.getByTestId("brand-connection-account")).toHaveText(
      "home",
    );
    await expect(section.getByTestId("brand-connection-device")).toContainText(
      "Front Door Cam",
    );
    await expect(
      section.getByText("rtsp://127.0.0.1:8554/front_door").first(),
    ).toBeVisible();
    await expect(section.getByText("front_door").first()).toBeVisible();
  });

  test("keeps credentials masked until an explicit reveal", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page);
    const dialog = await openConnectionEditor(frigateApp.page);
    const section = dialog.getByTestId("camera-connection-section");

    await expect(
      section.getByTestId("brand-connection-credential-password"),
    ).toContainText("********");
    await expect(section.getByText("s3cret")).toHaveCount(0);

    await section.getByRole("button", { name: "Show credentials" }).click();
    await expect(
      section.getByTestId("brand-connection-credential-password"),
    ).toContainText("s3cret");

    await section.getByRole("button", { name: "Hide credentials" }).click();
    await expect(section.getByText("s3cret")).toHaveCount(0);
  });

  test("drops a revealed credential when the dialog closes", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page);
    const dialog = await openConnectionEditor(frigateApp.page);
    const section = dialog.getByTestId("camera-connection-section");

    await section.getByRole("button", { name: "Show credentials" }).click();
    await expect(section.getByText("s3cret")).toBeVisible();

    await dialog
      .getByRole("button", { name: /^Cancel$/ })
      .first()
      .click();
    await expect(dialog).toBeHidden();

    const reopened = await openConnectionEditor(frigateApp.page);
    const reopenedSection = reopened.getByTestId("camera-connection-section");
    await expect(reopenedSection.getByText("s3cret")).toHaveCount(0);
    await expect(
      reopenedSection.getByTestId("brand-connection-credential-password"),
    ).toContainText("********");
  });

  test("changes only the account and device binding", async ({
    frigateApp,
  }) => {
    let update: BindingUpdate | null = null;
    await installRoutes(frigateApp.page, {
      onUpdate: (body) => {
        update = body;
      },
    });
    const dialog = await openConnectionEditor(frigateApp.page);
    const section = dialog.getByTestId("camera-connection-section");

    await section.getByRole("button", { name: "Edit connection" }).click();
    await expect(section.getByTestId("brand-binding-form")).toBeVisible();
    // a brand camera never offers a free-form address field
    await expect(section.locator("#connection-source")).toHaveCount(0);

    await section.locator("#brand-binding-device").click();
    await frigateApp.page.getByRole("option", { name: "Backyard Cam" }).click();
    await section.getByRole("button", { name: /^Save$/i }).click();

    await expect.poll(() => update?.device_id).toBe("dev-2");
    expect(update?.account).toBe("home");
    expect(update?.source).toBeUndefined();
    await expect(
      section.getByText(
        "Connection saved. Restart myVision to apply the new stream.",
      ),
    ).toBeVisible();
  });

  test("refuses to change the binding of a shared stream", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, {
      detail: {
        ...BRAND_DETAIL,
        go2rtc_stream: {
          ...BRAND_DETAIL.go2rtc_stream!,
          shared: true,
          cameras: ["front_door", "backyard"],
        },
      },
    });
    const dialog = await openConnectionEditor(frigateApp.page);
    const section = dialog.getByTestId("camera-connection-section");

    await expect(section.getByText("Shared", { exact: true })).toBeVisible();
    await expect(
      section.getByText("Also used by: front_door, backyard"),
    ).toBeVisible();
    await expect(section.getByTestId("brand-shared-refusal")).toBeVisible();
    await expect(
      section.getByRole("button", { name: "Edit connection" }),
    ).toHaveCount(0);
  });

  test("keeps the selected binding when saving fails", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, {
      updateResponse: () => ({
        status: 500,
        json: {
          success: false,
          code: "save_failed",
          message: "The configuration could not be written.",
        },
      }),
    });
    const dialog = await openConnectionEditor(frigateApp.page);
    const section = dialog.getByTestId("camera-connection-section");

    await section.getByRole("button", { name: "Edit connection" }).click();
    await section.locator("#brand-binding-device").click();
    await frigateApp.page.getByRole("option", { name: "Backyard Cam" }).click();
    await section.getByRole("button", { name: /^Save$/i }).click();

    await expect(
      section.getByText("The configuration could not be written."),
    ).toBeVisible();
    await expect(section.getByTestId("brand-binding-form")).toBeVisible();
    await expect(section.locator("#brand-binding-device")).toContainText(
      "Backyard Cam",
    );
  });
});
