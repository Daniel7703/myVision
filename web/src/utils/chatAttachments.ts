import type { ChatAttachmentKind } from "@/types/chat";

export const MAX_CHAT_ATTACHMENTS = 8;
export const MAX_IMAGE_BYTES = 20 * 1024 * 1024;
export const MAX_VIDEO_BYTES = 300 * 1024 * 1024;

const IMAGE_MIME_TYPES = new Set([
  "image/jpeg",
  "image/png",
  "image/webp",
  "image/gif",
]);
const VIDEO_MIME_TYPES = new Set([
  "video/mp4",
  "video/webm",
  "video/quicktime",
  "video/mpeg",
  "video/x-matroska",
]);
const IMAGE_EXTENSIONS = [".jpg", ".jpeg", ".png", ".webp", ".gif"];
const VIDEO_EXTENSIONS = [".mp4", ".webm", ".mov", ".mpeg", ".mpg", ".mkv"];

export type ChatAttachmentValidation =
  | { ok: true; kind: ChatAttachmentKind }
  | {
      ok: false;
      errorKey:
        | "media_error_too_many"
        | "media_error_type"
        | "media_error_size_image"
        | "media_error_size_video";
    };

export function getAttachmentKind(file: File): ChatAttachmentKind | null {
  const mime = file.type.toLowerCase();
  if (IMAGE_MIME_TYPES.has(mime)) {
    return "image";
  }
  if (VIDEO_MIME_TYPES.has(mime)) {
    return "video";
  }
  const name = file.name.toLowerCase();
  if (IMAGE_EXTENSIONS.some((ext) => name.endsWith(ext))) {
    return "image";
  }
  if (VIDEO_EXTENSIONS.some((ext) => name.endsWith(ext))) {
    return "video";
  }
  return null;
}

export function validateChatAttachmentFiles(
  files: File[],
  existingCount: number,
): ChatAttachmentValidation[] {
  const results: ChatAttachmentValidation[] = [];
  let slots = MAX_CHAT_ATTACHMENTS - existingCount;

  for (const file of files) {
    if (slots <= 0) {
      results.push({ ok: false, errorKey: "media_error_too_many" });
      break;
    }

    const kind = getAttachmentKind(file);
    if (!kind) {
      results.push({ ok: false, errorKey: "media_error_type" });
      continue;
    }

    if (kind === "image" && file.size > MAX_IMAGE_BYTES) {
      results.push({ ok: false, errorKey: "media_error_size_image" });
      continue;
    }

    if (kind === "video" && file.size > MAX_VIDEO_BYTES) {
      results.push({ ok: false, errorKey: "media_error_size_video" });
      continue;
    }

    slots -= 1;
    results.push({ ok: true, kind });
  }

  return results;
}

export function createLocalAttachmentId(): string {
  return `attachment-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export function revokePreviewUrls(items: { previewUrl: string }[]): void {
  items.forEach((item) => URL.revokeObjectURL(item.previewUrl));
}
