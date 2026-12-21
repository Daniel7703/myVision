/**
 * Assistant agent settings -- MEDIUM tier.
 *
 * Covers the admin view for the OpenJiuwen harness connection and skills. The
 * chat model now comes from the Generative AI chat role, so the view no longer
 * edits agent type, permission mode, model settings, or generation parameters.
 * These routes are not part of the default API mocker, so each test mocks them.
 */

import { test, expect } from "../../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import { configFactory } from "../../fixtures/mock-data/config";
import { viewerProfile } from "../../fixtures/mock-data/profile";

const SETTINGS_URL = "/settings?page=integrationChatAgent";

const BASE_CHAT = {
  harness: {
    enabled: true,
    url: "http://chat-agent:8000",
    agent: "react" as const,
    mode: "readonly" as const,
    mcp_host: "127.0.0.1",
    mcp_port: 5002,
    mcp_url: "http://127.0.0.1:5002/mcp",
    model: {
      base_url: "https://api.example.com/v1",
      model: "legacy-model",
      api_key: "__FRIGATE_SAVED_CREDENTIAL__",
    },
    runtime: {
      temperature: 0.2,
      max_tokens: 1024,
      timeout_seconds: 60,
      max_retries: 2,
    },
  },
  skills: {
    enabled: [] as string[],
  },
};

type SaveCall = {
  config_data?: {
    chat?: {
      harness?: Record<string, unknown>;
      skills?: { enabled?: string[] };
    };
  };
};

type ProbeCall = {
  url?: string;
  model?: unknown;
  runtime?: unknown;
};

async function installRoutes(
  page: Page,
  options: {
    chat?: typeof BASE_CHAT;
    status?: Record<string, unknown>;
    skills?: Record<string, unknown>;
    probe?: Record<string, unknown>;
    onSave?: (body: SaveCall) => void;
    onProbe?: (body: ProbeCall) => void;
    saveResponse?: {
      status: number;
      json: Record<string, unknown>;
    };
  } = {},
) {
  const config = configFactory({
    chat: options.chat ?? BASE_CHAT,
  } as never);

  await page.route("**/api/config", (route) => {
    if (route.request().method() === "GET") {
      return route.fulfill({ json: config });
    }
    return route.fulfill({ json: { success: true } });
  });
  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: { chat: options.chat ?? BASE_CHAT } }),
  );
  await page.route("**/api/chat/harness/status", (route) =>
    route.fulfill({
      json: options.status ?? {
        enabled: true,
        reachable: true,
        model_provider: "openai",
        model_name: "gpt-4o-mini",
        skill_count: 2,
        mcp_url: "http://127.0.0.1:5002/mcp",
        last_error: null,
      },
    }),
  );
  await page.route("**/api/chat/skills", (route) =>
    route.fulfill({
      json: options.skills ?? {
        skills: [
          {
            name: "camera-status",
            description: "Report camera status.",
            source: "builtin",
          },
          {
            name: "review-search",
            description: "Search reviews.",
            source: "user",
          },
        ],
        problems: [{ name: "broken-skill", reason: "missing description" }],
      },
    }),
  );
  await page.route("**/api/chat/harness/probe", (route) => {
    options.onProbe?.(route.request().postDataJSON() as ProbeCall);
    return route.fulfill({
      json: options.probe ?? {
        success: true,
        reachable: true,
        model: "qwen2.5-72b-instruct",
        latency_ms: 42,
        error: null,
      },
    });
  });
  await page.route("**/api/config/set", (route) => {
    const body = route.request().postDataJSON() as SaveCall;
    options.onSave?.(body);
    return route.fulfill(
      options.saveResponse ?? {
        json: { success: true, restart_required: false },
      },
    );
  });
}

test.describe("assistant agent settings @medium", () => {
  test("shows the Generative AI model, skills, and problems", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page);
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");
    await expect(view).toBeVisible();
    await expect(
      view.getByRole("heading", { name: "Assistant agent" }),
    ).toBeVisible();
    await expect(view.getByText("Online")).toBeVisible();
    await expect(view.getByText("openai")).toBeVisible();
    await expect(view.getByText("gpt-4o-mini")).toBeVisible();
    await expect(view.getByText("camera-status")).toBeVisible();
    await expect(view.getByText("review-search")).toBeVisible();
    await expect(view.getByText("broken-skill")).toBeVisible();
    await expect(
      view.getByText("Skills that could not be loaded"),
    ).toBeVisible();
  });

  test("does not render the agent, model, or generation controls", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page);
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");
    await expect(view).toBeVisible();
    await expect(view.getByText("Agent", { exact: true })).toHaveCount(0);
    await expect(view.getByText("Permission mode")).toHaveCount(0);
    await expect(view.getByText("Model configuration")).toHaveCount(0);
    await expect(view.getByText("Generation parameters")).toHaveCount(0);
    await expect(view.getByText("Model source")).toHaveCount(0);
    await expect(view.getByRole("button", { name: "Test model" })).toHaveCount(
      0,
    );
    await expect(
      view.getByRole("button", { name: "Use sidecar environment" }),
    ).toHaveCount(0);
  });

  test("saves skills and leaves the deprecated model fields alone", async ({
    frigateApp,
  }) => {
    let saved: SaveCall | null = null;
    await installRoutes(frigateApp.page, {
      onSave: (body) => {
        saved = body;
      },
    });
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");
    // Turn off "enable all", then select only camera-status.
    await view.getByRole("checkbox").first().click();
    await view.getByRole("checkbox").nth(1).click();
    await view.getByRole("button", { name: /^Save$/i }).click();

    await expect
      .poll(() => saved?.config_data?.chat?.skills?.enabled)
      .toEqual(["camera-status"]);
    const harness = (saved as SaveCall | null)?.config_data?.chat?.harness;
    expect(harness).toMatchObject({
      enabled: true,
      url: "http://chat-agent:8000",
      mcp_host: "127.0.0.1",
      mcp_port: 5002,
      mcp_url: "http://127.0.0.1:5002/mcp",
    });
    expect(harness).not.toHaveProperty("model");
    expect(harness).not.toHaveProperty("runtime");
  });

  test("tests the connection without sending a model override", async ({
    frigateApp,
  }) => {
    let probe: ProbeCall | null = null;
    await installRoutes(frigateApp.page, {
      onProbe: (body) => {
        probe = body;
      },
    });
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");
    await view.getByRole("button", { name: "Test connection" }).click();

    await expect(
      view.getByText("Harness reachable. Model: qwen2.5-72b-instruct (42 ms)."),
    ).toBeVisible();
    expect(probe).toEqual({
      url: "http://chat-agent:8000",
      model: null,
      runtime: null,
    });
  });

  test("rejects an invalid harness URL without saving", async ({
    frigateApp,
  }) => {
    let saves = 0;
    await installRoutes(frigateApp.page, {
      onSave: () => {
        saves += 1;
      },
    });
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");
    await view.getByPlaceholder("http://chat-agent:8000").fill("ftp://bad");
    await view.getByRole("button", { name: /^Save$/i }).click();

    await expect(
      view.getByText("Use an http:// or https:// harness URL."),
    ).toBeVisible();
    expect(saves).toBe(0);
  });

  test("reports a restart when the MCP port changes", async ({
    frigateApp,
  }) => {
    let saved: SaveCall | null = null;
    await installRoutes(frigateApp.page, {
      onSave: (body) => {
        saved = body;
      },
      saveResponse: {
        status: 200,
        json: {
          success: true,
          restart_required: true,
          restart_message:
            "Restart myVision to apply the MCP host or port change.",
        },
      },
    });
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");
    await view
      .getByText("MCP listen port")
      .locator("..")
      .getByRole("spinbutton")
      .fill("6001");
    await view.getByRole("button", { name: /^Save$/i }).click();

    await expect
      .poll(() => saved?.config_data?.chat?.harness?.mcp_port)
      .toBe(6001);
    await expect(
      view.getByText("Restart myVision to apply the MCP host or port change."),
    ).toBeVisible();
  });

  test("shows the API message when saving fails", async ({ frigateApp }) => {
    await installRoutes(frigateApp.page, {
      saveResponse: {
        status: 500,
        json: { message: "MCP port is already in use." },
      },
    });
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");
    await view.getByRole("button", { name: /^Save$/i }).click();

    await expect(view.getByText("MCP port is already in use.")).toBeVisible();
    await expect(view).toBeVisible();
  });

  test("shows a harness probe failure", async ({ frigateApp }) => {
    await installRoutes(frigateApp.page, {
      probe: {
        success: false,
        reachable: false,
        model: null,
        latency_ms: 0,
        error: "Connection refused",
      },
    });
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");
    await view.getByRole("button", { name: "Test connection" }).click();

    await expect(view.getByText("Connection refused")).toBeVisible();
  });

  test("explains the built-in loop when the harness is disabled", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, {
      chat: {
        ...BASE_CHAT,
        harness: { ...BASE_CHAT.harness, enabled: false },
      },
      status: {
        enabled: false,
        reachable: null,
        model_provider: "openai",
        model_name: "gpt-4o-mini",
        skill_count: 2,
        mcp_url: "http://127.0.0.1:5002/mcp",
        last_error: null,
      },
    });
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");
    await expect(
      view.getByText(
        "The harness is disabled. Chat uses the built-in tool loop with the Generative AI chat model.",
      ),
    ).toBeVisible();
  });

  test("points at Generative AI when no chat model is configured", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, {
      status: {
        enabled: true,
        reachable: true,
        model_provider: null,
        model_name: null,
        skill_count: 2,
        mcp_url: "http://127.0.0.1:5002/mcp",
        last_error: null,
      },
    });
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");
    await expect(
      view.getByText(
        "No chat model is configured. Set a chat role provider in Generative AI.",
      ),
    ).toBeVisible();
  });

  const TYPED_SKILLS = {
    skills: [
      {
        name: "clip-notes",
        description: "Summarize a clip.",
        source: "user",
        kind: "process",
        registry: {
          source: "user",
          status: "unavailable",
          status_reason: "The executable skill runtime is not enabled.",
          version: "1.0.0",
          capabilities: ["file_inputs"],
          platform_hints: ["linux"],
          dependency_hints: ["ffmpeg"],
          unlockable_ui_items: ["clip-panel"],
        },
        parameters: [
          {
            name: "detail",
            type: "string",
            required: true,
            description: "How much detail to write.",
            default: "brief",
            choices: ["brief", "full"],
            minimum: null,
            maximum: null,
            min_length: null,
            max_length: null,
            items: null,
          },
          {
            name: "threshold",
            type: "integer",
            required: false,
            description: "",
            default: 5,
            choices: null,
            minimum: 1,
            maximum: 60,
            min_length: null,
            max_length: null,
            items: null,
          },
          {
            name: "verbose",
            type: "boolean",
            required: false,
            description: "",
            default: false,
            choices: null,
            minimum: null,
            maximum: null,
            min_length: null,
            max_length: null,
            items: null,
          },
          {
            name: "labels",
            type: "array",
            required: false,
            description: "",
            default: null,
            choices: null,
            minimum: null,
            maximum: null,
            min_length: null,
            max_length: 2,
            items: "string",
          },
          {
            name: "mapping",
            type: "object",
            required: false,
            description: "",
            default: null,
            choices: null,
            minimum: null,
            maximum: null,
            min_length: null,
            max_length: null,
            items: null,
          },
        ],
      },
      {
        name: "camera-status",
        description: "Report camera status.",
        source: "builtin",
      },
    ],
    problems: [],
  };

  test("renders typed parameter fields and read-only registry information", async ({
    frigateApp,
  }) => {
    await installRoutes(frigateApp.page, { skills: TYPED_SKILLS });
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");

    // Every declared type renders a field of its own type.
    await expect(view.getByRole("combobox", { name: /detail/ })).toBeVisible();
    await expect(
      view.getByRole("spinbutton", { name: /threshold/ }),
    ).toBeVisible();
    await expect(view.getByRole("switch", { name: /verbose/ })).toBeVisible();
    await expect(view.getByRole("textbox", { name: /labels/ })).toBeVisible();
    await expect(view.getByRole("textbox", { name: /mapping/ })).toBeVisible();

    // The declaration itself is shown next to the field.
    await expect(view.getByText("Whole number")).toBeVisible();
    await expect(view.getByText("Default: 5")).toBeVisible();
    await expect(view.getByText("Range: 1 to 60")).toBeVisible();
    await expect(view.getByText("Item type: string")).toBeVisible();

    // The registry information is shown and cannot be edited.
    await expect(view.getByText("1.0.0")).toBeVisible();
    await expect(view.getByText("file_inputs")).toBeVisible();
    await expect(view.getByText("linux")).toBeVisible();
    await expect(view.getByText("ffmpeg")).toBeVisible();
    await expect(view.getByText("clip-panel")).toBeVisible();
    await expect(
      view.getByText("The executable skill runtime is not enabled."),
    ).toBeVisible();
    await expect(
      view.getByText(
        "Shown for reference. The registry information comes from the skill manifest and cannot be changed here.",
      ),
    ).toBeVisible();
    await expect(view.getByRole("textbox", { name: /version/i })).toHaveCount(
      0,
    );
    await expect(view.getByRole("combobox", { name: /version/i })).toHaveCount(
      0,
    );
    await expect(
      view.getByRole("switch", { name: /capabilities/i }),
    ).toHaveCount(0);

    // A skill that declares nothing shows neither parameters nor a registry.
    await expect(view.getByText("Parameters", { exact: true })).toHaveCount(1);
    await expect(view.getByText("Registry", { exact: true })).toHaveCount(1);
  });

  test("rejects an illegal parameter value with a readable error", async ({
    frigateApp,
  }) => {
    let requests = 0;
    let body: unknown = null;

    await installRoutes(frigateApp.page, { skills: TYPED_SKILLS });
    await frigateApp.page.route(
      "**/api/chat/skills/clip-notes/parameters",
      (route) => {
        requests += 1;
        body = route.request().postDataJSON();
        return route.fulfill({
          status: 400,
          json: {
            success: false,
            message: "The parameter threshold must be at most 60",
          },
        });
      },
    );
    await frigateApp.goto(SETTINGS_URL);

    const view = frigateApp.page.getByTestId("chat-agent-settings");

    // A value the field cannot even read is refused before it is sent.
    await view.getByRole("textbox", { name: /labels/ }).fill("not json");
    await view.getByRole("button", { name: "Save parameters" }).click();
    await expect(view.getByText("Enter valid JSON.")).toBeVisible();
    expect(requests).toBe(0);

    // A value the server refuses is reported with the reason it gave.
    await view.getByRole("textbox", { name: /labels/ }).fill("");
    await view.getByRole("spinbutton", { name: /threshold/ }).fill("500");
    await view.getByRole("button", { name: "Save parameters" }).click();
    await expect(
      view.getByText("The parameter threshold must be at most 60"),
    ).toBeVisible();
    expect(requests).toBe(1);
    expect(body).toEqual({ values: { threshold: 500 } });
  });

  test("hides the settings entry from viewers", async ({ frigateApp }) => {
    await frigateApp.page.route("**/profile", (route) =>
      route.fulfill({ json: viewerProfile() }),
    );
    await installRoutes(frigateApp.page);
    await frigateApp.goto("/settings?page=uiSettings");

    await expect(
      frigateApp.page.getByRole("button", { name: "Assistant agent" }),
    ).toHaveCount(0);
  });
});
