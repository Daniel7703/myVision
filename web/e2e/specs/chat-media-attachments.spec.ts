import { test, expect } from "../fixtures/frigate-test";
import {
  imageFile,
  installAttachmentRoutes,
  installChatStreamOverride,
  type ChatRequestRecord,
} from "../helpers/chat-mocks";

test.describe("Chat media attachments @medium @mobile", () => {
  test("shows pending media cards, removes one, sends attachment ids, and renders message media", async ({
    frigateApp,
  }) => {
    const messages = [
      { role: "system", content: "sys" },
      {
        role: "user",
        content: [
          { type: "text", text: "analyze these" },
          {
            type: "attachment",
            attachment_id: "att-1",
            kind: "image",
            name: "photo.png",
            media_type: "image/png",
            size_bytes: 1234,
          },
          {
            type: "attachment",
            attachment_id: "att-2",
            kind: "video",
            name: "clip.mp4",
            media_type: "video/mp4",
            size_bytes: 4567,
          },
        ],
      },
      { role: "assistant", content: "I can see both." },
    ];
    await installChatStreamOverride(frigateApp, [
      { type: "conversation", conversation_id: "conv-media" },
      { type: "messages", messages },
      { type: "content", delta: "I can see both." },
      { type: "done" },
    ]);
    const routes = installAttachmentRoutes(frigateApp);

    await frigateApp.goto("/chat");
    const input = frigateApp.page.getByPlaceholder(/ask/i);
    await expect(input).toBeVisible({ timeout: 10_000 });

    const fileInput = frigateApp.page.locator('input[type="file"]');
    await fileInput.setInputFiles([
      imageFile("photo.png"),
      {
        name: "clip.mp4",
        mimeType: "video/mp4",
        buffer: Buffer.from("video"),
      },
      imageFile("remove.png"),
    ]);

    await expect(
      frigateApp.page.getByText("photo.png", { exact: true }).first(),
    ).toBeVisible({ timeout: 10_000 });
    await expect(
      frigateApp.page.getByText("clip.mp4", { exact: true }).first(),
    ).toBeVisible();
    await expect(
      frigateApp.page.getByRole("button", { name: "Remove attachment" }).last(),
    ).toBeVisible();
    await frigateApp.page
      .getByRole("button", { name: "Remove attachment" })
      .last()
      .click();
    await expect(
      frigateApp.page.getByText("remove.png", { exact: true }),
    ).toHaveCount(0);
    await expect.poll(() => routes.uploadRequests, { timeout: 5_000 }).toBe(3);
    await expect(frigateApp.page.getByText(/Uploading/)).toHaveCount(0);

    await input.fill("analyze these");
    await input.press("Enter");

    await expect(
      frigateApp.page.getByText("I can see both.").first(),
    ).toBeVisible({ timeout: 10_000 });
    await expect
      .poll(() =>
        frigateApp.page.evaluate(() => {
          const state = window as unknown as {
            __chatRequests: ChatRequestRecord[];
          };
          return state.__chatRequests[0]?.body?.attachment_ids;
        }),
      )
      .toEqual(["att-1", "att-2"]);

    await expect(
      frigateApp.page.getByRole("button", {
        name: "Open image preview for photo.png",
      }),
    ).toBeVisible();
    await expect(frigateApp.page.locator("video[controls]")).toBeVisible();
    await expect(
      frigateApp.page.getByText("Image", { exact: true }).first(),
    ).toBeVisible();

    await frigateApp.page
      .getByRole("button", { name: "Open image preview for photo.png" })
      .click();
    const dialog = frigateApp.page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("photo.png")).toBeVisible();
  });

  test("streams a multimodal reply after binding uploaded attachments", async ({
    frigateApp,
  }) => {
    await installChatStreamOverride(
      frigateApp,
      [
        { type: "conversation", conversation_id: "conv-stream" },
        { type: "messages", messages: [{ role: "system", content: "sys" }] },
        { type: "content", delta: "Looking " },
        { type: "content", delta: "at the image." },
        { type: "done" },
      ],
      { chunkDelayMs: 50 },
    );
    const routes = installAttachmentRoutes(frigateApp);
    await frigateApp.goto("/chat");
    const input = frigateApp.page.getByPlaceholder(/ask/i);
    await expect(input).toBeVisible({ timeout: 10_000 });
    await frigateApp.page
      .locator('input[type="file"]')
      .setInputFiles(imageFile("stream.png"));
    await expect.poll(() => routes.uploadRequests, { timeout: 5_000 }).toBe(1);
    await expect(frigateApp.page.getByText(/Uploading/)).toHaveCount(0);

    await input.fill("describe");
    await input.press("Enter");
    await expect(
      frigateApp.page.getByText("Looking at the image.").first(),
    ).toBeVisible({ timeout: 10_000 });
    await expect
      .poll(() =>
        frigateApp.page.evaluate(() => {
          const state = window as unknown as {
            __chatStreamsDone: number;
            __chatRequests: ChatRequestRecord[];
          };
          return {
            done: state.__chatStreamsDone,
            attachmentIds: state.__chatRequests[0]?.body?.attachment_ids,
          };
        }),
      )
      .toEqual({ done: 1, attachmentIds: ["att-1"] });
  });

  test("validates attachment count, type, and image size before upload", async ({
    frigateApp,
  }) => {
    const routes = installAttachmentRoutes(frigateApp);
    await frigateApp.goto("/chat");
    const fileInput = frigateApp.page.locator('input[type="file"]');
    await expect(fileInput).toBeAttached();

    await fileInput.setInputFiles({
      name: "notes.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("not an image"),
    });
    await expect(frigateApp.page.getByRole("alert")).toContainText(
      "Unsupported file type: notes.txt",
    );
    expect(routes.uploadRequests).toBe(0);

    await fileInput.setInputFiles({
      name: "huge.png",
      mimeType: "image/png",
      buffer: Buffer.alloc(20 * 1024 * 1024 + 1),
    });
    await expect(frigateApp.page.getByRole("alert")).toContainText(
      "Images must be 20 MiB or smaller: huge.png",
    );
    expect(routes.uploadRequests).toBe(0);

    await fileInput.setInputFiles(
      Array.from({ length: 9 }, (_, index) =>
        imageFile(`file-${index + 1}.png`),
      ),
    );
    await expect(frigateApp.page.getByRole("alert")).toContainText(
      "You can attach up to 8 files.",
    );
    await expect.poll(() => routes.uploadRequests, { timeout: 5_000 }).toBe(8);
  });

  test("shows upload progress and lets a failed upload retry", async ({
    frigateApp,
  }) => {
    const routes = installAttachmentRoutes(frigateApp);
    await frigateApp.goto("/chat");
    const fileInput = frigateApp.page.locator('input[type="file"]');
    await expect(fileInput).toBeAttached();

    let releaseUpload: (() => void) | null = null;
    routes.uploadGate = new Promise<void>((resolve) => {
      releaseUpload = resolve;
    });
    routes.failNextUpload = true;

    await fileInput.setInputFiles(imageFile("retry.png"));
    await expect(frigateApp.page.getByText(/Uploading/)).toBeVisible();
    releaseUpload?.();

    await expect(frigateApp.page.getByRole("alert")).toContainText(
      "upload failed",
    );
    const retryButton = frigateApp.page.getByRole("button", {
      name: "Retry",
      exact: true,
    });
    await expect(retryButton).toBeVisible();
    await retryButton.click();

    await expect.poll(() => routes.uploadRequests, { timeout: 5_000 }).toBe(2);
    await expect(frigateApp.page.getByRole("alert")).toHaveCount(0);
    await expect(
      frigateApp.page.getByText("Retry", { exact: true }),
    ).toHaveCount(0);
  });

  test("restores attachment messages after a reload", async ({
    frigateApp,
  }) => {
    const messages = [
      { role: "system", content: "sys" },
      {
        role: "user",
        content: [
          { type: "text", text: "what is this?" },
          {
            type: "attachment",
            attachment_id: "att-1",
            kind: "image",
            name: "photo.png",
            media_type: "image/png",
            size_bytes: 1234,
          },
        ],
      },
      { role: "assistant", content: "A photo." },
    ];
    await installChatStreamOverride(frigateApp, [
      { type: "conversation", conversation_id: "conv-restore" },
      { type: "messages", messages },
      { type: "content", delta: "A photo." },
      { type: "done" },
    ]);
    installAttachmentRoutes(frigateApp);

    await frigateApp.goto("/chat");
    const input = frigateApp.page.getByPlaceholder(/ask/i);
    await expect(input).toBeVisible({ timeout: 10_000 });
    await frigateApp.page
      .locator('input[type="file"]')
      .setInputFiles(imageFile("photo.png"));
    await expect(
      frigateApp.page.getByText("photo.png", { exact: true }).first(),
    ).toBeVisible();
    await expect(frigateApp.page.getByText(/Uploading/)).toHaveCount(0);
    await input.fill("what is this?");
    await input.press("Enter");
    await expect(frigateApp.page.getByText("A photo.").first()).toBeVisible();

    await frigateApp.page.route(/\/chat\/conversations\//, (route) =>
      route.fulfill({
        json: {
          conversation: {
            id: "conv-restore",
            title: null,
            frozen_at: "2026-01-01T00:00:00",
            created_at: "2026-01-01T00:00:00",
            updated_at: "2026-01-01T00:00:00",
          },
          messages: [
            {
              id: "m1",
              seq: 1,
              role: "user",
              content: messages[1].content,
              created_at: null,
            },
            {
              id: "m2",
              seq: 2,
              role: "assistant",
              content: "A photo.",
              created_at: null,
            },
          ],
          trace_blocks: [],
          pending_approvals: [],
          artifacts: [],
        },
      }),
    );
    await frigateApp.page.reload();
    await expect(
      frigateApp.page.getByRole("button", {
        name: "Open image preview for photo.png",
      }),
    ).toBeVisible({ timeout: 10_000 });
  });

  test("shows server errors when a completion rejects attachments", async ({
    frigateApp,
  }) => {
    await frigateApp.page.route("**/api/chat/completion", (route) =>
      route.fulfill({
        status: 400,
        json: { error: "Attachment not found." },
      }),
    );
    installAttachmentRoutes(frigateApp);
    await frigateApp.goto("/chat");
    const input = frigateApp.page.getByPlaceholder(/ask/i);
    await expect(input).toBeVisible({ timeout: 10_000 });
    await frigateApp.page
      .locator('input[type="file"]')
      .setInputFiles(imageFile("missing.png"));
    await expect(
      frigateApp.page.getByText("missing.png", { exact: true }).first(),
    ).toBeVisible();
    await expect(frigateApp.page.getByText(/Uploading/)).toHaveCount(0);
    await input.fill("analyze");
    await input.press("Enter");
    await expect(frigateApp.page.getByRole("alert")).toContainText(
      "Attachment not found.",
    );
  });

  test("leaves pure text sends and the event paperclip intact", async ({
    frigateApp,
  }) => {
    const messages = [
      { role: "system", content: "sys" },
      { role: "user", content: "hello" },
      { role: "assistant", content: "Hi." },
    ];
    await installChatStreamOverride(frigateApp, [
      { type: "conversation", conversation_id: "conv-text" },
      { type: "messages", messages },
      { type: "content", delta: "Hi." },
      { type: "done" },
    ]);
    await frigateApp.goto("/chat");
    const input = frigateApp.page.getByPlaceholder(/ask/i);
    await expect(input).toBeVisible({ timeout: 10_000 });
    await input.fill("hello");
    await input.press("Enter");
    await expect(frigateApp.page.getByText("Hi.").first()).toBeVisible();
    await expect
      .poll(() =>
        frigateApp.page.evaluate(() => {
          const state = window as unknown as {
            __chatRequests: ChatRequestRecord[];
          };
          return state.__chatRequests[0]?.body?.attachment_ids;
        }),
      )
      .toBeUndefined();
    await expect(
      frigateApp.page.getByRole("button", { name: "Attach an event" }),
    ).toBeVisible();
  });
});
