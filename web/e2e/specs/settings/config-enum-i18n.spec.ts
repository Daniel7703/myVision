import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect, type FrigateApp } from "../../fixtures/frigate-test";
import { configFactory } from "../../fixtures/mock-data/config";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

async function openRecordingSettings(frigateApp: FrigateApp) {
  const page = frigateApp.page;
  const config = configFactory();
  await page.route("**/api/config/schema.json", (route) =>
    route.fulfill({ json: CONFIG_SCHEMA }),
  );
  await page.route("**/api/config", (route) => route.fulfill({ json: config }));
  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: { cameras: {}, go2rtc: { streams: {} } } }),
  );
  await frigateApp.goto("/settings?page=globalRecording");
  const advanced = page.getByRole("button", {
    name: /Advanced Settings|高级设置/,
  });
  await expect(advanced).toBeVisible({ timeout: 10_000 });
  await advanced.click();
}

test.describe("Config enum localization @medium @mobile", () => {
  test("shows localized chapter options in Chinese", async ({ frigateApp }) => {
    await frigateApp.page.addInitScript(() => {
      localStorage.setItem("frigate-ui-language", "zh-CN");
    });
    await openRecordingSettings(frigateApp);
    const page = frigateApp.page;

    const trigger = page.getByRole("combobox", {
      name: /Chapter metadata|导出的录制中嵌入元数据/,
    });
    await expect(trigger).toBeVisible({ timeout: 10_000 });
    await expect(trigger).toContainText("核查项");
    await trigger.click();
    await expect(page.getByRole("option", { name: "无" })).toBeVisible();
    await expect(page.getByRole("option", { name: "录像片段" })).toBeVisible();
    await expect(page.getByRole("option", { name: "核查项" })).toBeVisible();
  });

  test("switches config enum labels after using the language menu", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Sidebar language submenu is desktop-only");
    await frigateApp.page.addInitScript(() => {
      if (!localStorage.getItem("frigate-ui-language")) {
        localStorage.setItem("frigate-ui-language", "en");
      }
    });
    const page = frigateApp.page;
    await openRecordingSettings(frigateApp);
    const trigger = page.getByRole("combobox", {
      name: /Chapter metadata/,
    });
    await expect(trigger).toContainText("Review items", { timeout: 10_000 });

    await page.getByTestId("settings-menu-trigger").click();
    await page.getByRole("menuitem", { name: "Language" }).hover();
    const chinese = page.getByRole("menuitem", {
      name: "简体中文 (Simplified Chinese)",
    });
    await expect(chinese).toBeVisible({ timeout: 5_000 });
    await chinese.click();
    await expect
      .poll(() =>
        page.evaluate(() => localStorage.getItem("frigate-ui-language")),
      )
      .toBe("zh-CN");

    await frigateApp.goto("/settings?page=globalRecording");
    const advancedAfterReload = page.getByRole("button", {
      name: /Advanced Settings|高级设置/,
    });
    await expect(advancedAfterReload).toBeVisible({ timeout: 10_000 });
    await advancedAfterReload.click();

    const localizedTrigger = page.getByRole("combobox", {
      name: /导出的录制中嵌入元数据/,
    });
    await expect(localizedTrigger).toContainText("核查项", {
      timeout: 10_000,
    });
  });

  test("shows localized chapter options in English", async ({ frigateApp }) => {
    await frigateApp.page.addInitScript(() => {
      localStorage.setItem("frigate-ui-language", "en");
    });
    await openRecordingSettings(frigateApp);
    const page = frigateApp.page;

    const trigger = page.getByRole("combobox", {
      name: /Chapter metadata|导出的录制中嵌入元数据/,
    });
    await expect(trigger).toBeVisible({ timeout: 10_000 });
    await expect(trigger).toContainText("Review items");
    await trigger.click();
    await expect(page.getByRole("option", { name: "None" })).toBeVisible();
    await expect(
      page.getByRole("option", { name: "Recording segments" }),
    ).toBeVisible();
    await expect(
      page.getByRole("option", { name: "Review items" }),
    ).toBeVisible();
  });
});
