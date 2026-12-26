/**
 * Object caption prompt polish tests -- MEDIUM tier.
 *
 * The caption prompt used to be a plain textarea. It now shares the review
 * activity prompt widget, which asks the chat model for a Markdown rewrite and
 * previews the result before it replaces the saved prompt. The object prompts
 * entries stay plain textareas.
 */

import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect } from "../../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import { configFactory } from "../../fixtures/mock-data/config";
import type { GenAIRolesResponse } from "../../../src/types/chat";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

const SETTINGS_URL = "/settings?page=globalObjects";
const POLISHED = "## Polished prompt\n\nFocus on the {label} and its intent.";

type PolishRequest = {
  text?: string;
  language?: string;
  prompt_type?: string;
};

async function installRoutes(page: Page, roles: GenAIRolesResponse) {
  const polishRequests: PolishRequest[] = [];

  await page.route("**/api/config/schema.json", (route) =>
    route.fulfill({ json: CONFIG_SCHEMA }),
  );
  await page.route("**/api/config", (route) => {
    if (route.request().method() === "GET") {
      return route.fulfill({ json: configFactory() });
    }
    return route.fulfill({ json: { success: true } });
  });
  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: {} }),
  );
  await page.route("**/api/genai/roles", (route) =>
    route.fulfill({ json: roles }),
  );
  await page.route("**/api/genai/polish", async (route) => {
    polishRequests.push(route.request().postDataJSON());
    await route.fulfill({
      json: { markdown: POLISHED, success: true },
    });
  });

  return {
    polishRequest: () => polishRequests.at(-1) ?? null,
    polishRequests: () => polishRequests,
  };
}

async function openCaptionPrompt(page: Page) {
  await page.goto(SETTINGS_URL);
  await page.waitForSelector("#pageRoot", { timeout: 10_000 });

  await page
    .getByRole("button", { name: /Advanced Settings|高级设置/ })
    .click();
  await page
    .getByText(/GenAI object config|生成式 AI 目标配置/, { exact: true })
    .first()
    .click();

  const prompt = page.locator("#root_genai_prompt");
  await expect(prompt).toBeVisible();
  return prompt;
}

async function openActivityPrompt(page: Page) {
  await page.goto("/settings?page=globalReview");
  await page.waitForSelector("#pageRoot", { timeout: 10_000 });

  await page
    .getByText(/GenAI config|生成式 AI 配置/)
    .first()
    .click();

  const prompt = page.locator("#root_genai_activity_context_prompt");
  await expect(prompt).toBeVisible();
  return prompt;
}

test.describe("object caption prompt polish @medium", () => {
  test("requests an object caption polish and applies the preview", async ({
    frigateApp,
  }) => {
    const capture = await installRoutes(frigateApp.page, {
      chat: { name: "chat", model: "gpt-4o", context_size: 32000 },
    });
    const prompt = await openCaptionPrompt(frigateApp.page);
    const original = await prompt.inputValue();

    const polish = frigateApp.page.getByRole("button", { name: "Polish" });
    await expect(polish).toBeEnabled();
    await polish.click();

    await expect(
      frigateApp.page.getByText("Polished prompt").first(),
    ).toBeVisible();
    await expect(
      frigateApp.page.getByText(/Focus on the \{label\}/),
    ).toBeVisible();

    await expect
      .poll(() => capture.polishRequest(), { timeout: 5_000 })
      .toMatchObject({ text: original, prompt_type: "object_caption" });
    expect(capture.polishRequest()?.language).toBe("English");

    // Cancel leaves the saved prompt untouched.
    await frigateApp.page.getByRole("button", { name: "Cancel" }).click();
    await expect(
      frigateApp.page.getByText("Polished prompt").first(),
    ).toBeHidden();
    await expect(prompt).toHaveValue(original);

    // A second preview can be applied to the field.
    await polish.click();
    await frigateApp.page.getByRole("button", { name: "Apply" }).click();
    await expect(prompt).toHaveValue(POLISHED);
  });

  test("keeps the prompt when the polish request fails", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, {
      chat: { name: "chat", model: "gpt-4o", context_size: 32000 },
    });
    await frigateApp.page.route("**/api/genai/polish", (route) =>
      route.fulfill({
        status: 500,
        json: { message: "Model unavailable" },
      }),
    );
    const prompt = await openCaptionPrompt(frigateApp.page);
    const original = await prompt.inputValue();

    await frigateApp.page.getByRole("button", { name: "Polish" }).click();

    await expect(
      frigateApp.page.getByText(
        "Could not polish the prompt: Model unavailable",
      ),
    ).toBeVisible();
    await expect(prompt).toHaveValue(original);
    await expect(
      frigateApp.page.getByText("Polished prompt").first(),
    ).toBeHidden();
  });

  test("warns on empty text and when no chat model is assigned", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, {});
    const prompt = await openCaptionPrompt(frigateApp.page);

    await prompt.fill("");
    const polish = frigateApp.page.getByRole("button", { name: "Polish" });
    await polish.click();
    await expect(
      frigateApp.page.getByText("Write a prompt before polishing it."),
    ).toBeVisible();

    await prompt.fill("Describe the {label}.");
    await polish.click();
    await expect(
      frigateApp.page.getByText(
        "Assign a model to the chat role to polish prompts.",
      ),
    ).toBeVisible();
  });
});

test.describe("object caption polish request language @medium", () => {
  test("sends Simplified Chinese for a Chinese UI on object captions", async ({
    frigateApp,
  }) => {
    await frigateApp.page.addInitScript(() => {
      localStorage.setItem("frigate-ui-language", "zh-CN");
    });
    const capture = await installRoutes(frigateApp.page, {
      chat: { name: "chat", model: "gpt-4o", context_size: 32000 },
    });
    await openCaptionPrompt(frigateApp.page);

    await frigateApp.page.getByRole("button", { name: "润色" }).click();

    await expect
      .poll(() => capture.polishRequest(), { timeout: 5_000 })
      .toMatchObject({
        prompt_type: "object_caption",
        language: "Simplified Chinese",
      });
  });

  test("sends Simplified Chinese for a Chinese UI on activity context", async ({
    frigateApp,
  }) => {
    await frigateApp.page.addInitScript(() => {
      localStorage.setItem("frigate-ui-language", "zh-CN");
    });
    const capture = await installRoutes(frigateApp.page, {
      chat: { name: "chat", model: "gpt-4o", context_size: 32000 },
    });
    const prompt = await openActivityPrompt(frigateApp.page);
    await prompt.fill("Describe normal behavior as safe.");

    await frigateApp.page.getByRole("button", { name: "润色" }).click();

    await expect
      .poll(() => capture.polishRequest(), { timeout: 5_000 })
      .toMatchObject({
        prompt_type: "activity_context",
        language: "Simplified Chinese",
      });
    await expect(frigateApp.page.getByText("润色结果").first()).toBeVisible();
  });
});

test.describe("object caption polish chat role states @medium", () => {
  test("disables the polish button while roles are loading", async ({
    frigateApp,
  }) => {
    const capture = await installRoutes(frigateApp.page, {
      chat: { name: "chat", model: "gpt-4o", context_size: 32000 },
    });

    let resolveRoles: () => void = () => {};
    const rolesReady = new Promise<void>((resolve) => {
      resolveRoles = resolve;
    });
    await frigateApp.page.route("**/api/genai/roles", async (route) => {
      await rolesReady;
      await route.fulfill({
        json: { chat: { name: "chat", model: "gpt-4o", context_size: 32000 } },
      });
    });

    const prompt = await openCaptionPrompt(frigateApp.page);
    const polish = frigateApp.page.getByRole("button", { name: "Polish" });
    await expect(polish).toBeDisabled();
    await expect(polish).toHaveAttribute(
      "title",
      "Loading model information...",
    );
    expect(capture.polishRequests()).toHaveLength(0);

    resolveRoles();
    await expect(polish).toBeEnabled();
    await prompt.fill("Describe the {label}.");
    await polish.click();
    await expect
      .poll(() => capture.polishRequest(), { timeout: 5_000 })
      .toMatchObject({ prompt_type: "object_caption" });
  });

  test("reports a roles failure and retries without mislabeling it", async ({
    frigateApp,
  }) => {
    const capture = await installRoutes(frigateApp.page, {});
    let rolesAttempts = 0;
    await frigateApp.page.route("**/api/genai/roles", async (route) => {
      rolesAttempts += 1;
      if (rolesAttempts === 1) {
        return route.fulfill({
          status: 500,
          json: { message: "roles unavailable" },
        });
      }
      return route.fulfill({
        json: { chat: { name: "chat", model: "gpt-4o", context_size: 32000 } },
      });
    });
    const prompt = await openCaptionPrompt(frigateApp.page);
    const polish = frigateApp.page.getByRole("button", { name: "Polish" });

    await expect(polish).toBeEnabled();
    await expect(polish).toHaveAttribute(
      "title",
      "Could not load the available models.",
    );

    await polish.click();
    await expect(
      frigateApp.page.getByText("Could not load the available models."),
    ).toBeVisible();
    expect(capture.polishRequests()).toHaveLength(0);

    await frigateApp.page.getByRole("button", { name: "Retry" }).click();
    await expect(polish).toBeEnabled();
    await expect(polish).toHaveAttribute("title", "Polish");

    await prompt.fill("Describe the {label}.");
    await polish.click();
    await expect
      .poll(() => capture.polishRequest(), { timeout: 5_000 })
      .toMatchObject({ prompt_type: "object_caption" });
  });
});

test.describe("object caption polish namespace wiring @medium", () => {
  test("reads the namespace from ui:options instead of hardcoding it", async () => {
    const helper = readFileSync(
      resolve(
        __dirname,
        "../../../src/components/config-form/theme/polishNamespace.ts",
      ),
      "utf-8",
    );
    const widget = readFileSync(
      resolve(
        __dirname,
        "../../../src/components/config-form/theme/widgets/ActivityPromptTextareaWidget.tsx",
      ),
      "utf-8",
    );

    // The namespace resolution lives in a pure helper so it can be asserted
    // without mounting the widget: explicit options win, otherwise the
    // settings namespace is the fallback.
    expect(helper).toContain("export function resolvePolishNamespace(");
    expect(helper).toContain('typeof options.polishI18nNamespace === "string"');
    expect(helper).toContain("? options.polishI18nNamespace");
    expect(helper).toContain(': "views/settings"');
    expect(widget).toContain("resolvePolishNamespace(options)");
    expect(widget).not.toContain('ns: "views/settings"');
  });
});
