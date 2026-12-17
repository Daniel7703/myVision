import assert from "node:assert/strict";
import { test } from "node:test";
import {
  createLocalAttachmentId,
  getAttachmentKind,
  MAX_CHAT_ATTACHMENTS,
  MAX_IMAGE_BYTES,
  validateChatAttachmentFiles,
} from "../../src/utils/chatAttachments.ts";

function file(name: string, type: string, size = 1024): File {
  return new File([new Uint8Array(size)], name, { type });
}

test("identifies image and video attachments by mime type and extension", () => {
  assert.equal(getAttachmentKind(file("photo.unknown", "image/png")), "image");
  assert.equal(getAttachmentKind(file("clip.unknown", "video/mp4")), "video");
  assert.equal(
    getAttachmentKind(file("photo.JPG", "application/octet-stream")),
    "image",
  );
  assert.equal(getAttachmentKind(file("clip.MKV", "")), "video");
  assert.equal(getAttachmentKind(file("notes.txt", "text/plain")), null);
});

test("validates count, type and size limits", () => {
  const oversizedImage = file("large.png", "image/png", MAX_IMAGE_BYTES + 1);
  const validVideo = file("clip.mp4", "video/mp4");
  const unsupported = file("notes.txt", "text/plain");

  const results = validateChatAttachmentFiles(
    [oversizedImage, unsupported, validVideo],
    0,
  );

  assert.deepEqual(
    results.map((result) => (result.ok ? result.kind : result.errorKey)),
    ["media_error_size_image", "media_error_type", "video"],
  );

  const tooMany = validateChatAttachmentFiles(
    [file("a.png", "image/png"), file("b.png", "image/png")],
    MAX_CHAT_ATTACHMENTS - 1,
  );
  assert.equal(tooMany[0].ok, true);
  assert.deepEqual(tooMany[1], {
    ok: false,
    errorKey: "media_error_too_many",
  });
});

test("local attachment ids are unique and prefixed", () => {
  const first = createLocalAttachmentId();
  const second = createLocalAttachmentId();
  assert.ok(first.startsWith("attachment-"));
  assert.notEqual(first, second);
});
