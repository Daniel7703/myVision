import { useState } from "react";
import { useTranslation } from "react-i18next";
import { LuDownload, LuX } from "react-icons/lu";
import { chatAttachmentContentUrl } from "@/api/chat";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { ChatAttachmentPart } from "@/types/chat";
import { cn } from "@/lib/utils";

type ChatMediaAttachmentProps = {
  attachment: ChatAttachmentPart;
  previewUrl?: string;
  onRemove?: () => void;
  className?: string;
  uploading?: boolean;
  progress?: number;
  error?: string | null;
  onRetry?: () => void;
  compact?: boolean;
};

function formatFileSize(bytes?: number): string | null {
  if (bytes === undefined) {
    return null;
  }

  if (bytes < 1024) {
    return `${bytes} B`;
  }

  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }

  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function ChatMediaAttachment({
  attachment,
  previewUrl,
  onRemove,
  className,
  uploading = false,
  progress = 0,
  error = null,
  onRetry,
  compact = false,
}: ChatMediaAttachmentProps) {
  const { t } = useTranslation(["views/chat"]);
  const [previewOpen, setPreviewOpen] = useState(false);
  const hasRemote = Boolean(attachment.attachment_id);
  const contentUrl =
    previewUrl ??
    (hasRemote ? chatAttachmentContentUrl(attachment.attachment_id) : "");
  const downloadUrl = hasRemote
    ? chatAttachmentContentUrl(attachment.attachment_id, true)
    : null;
  const isImage = attachment.kind === "image";
  const sizeLabel = formatFileSize(attachment.size_bytes);
  const clampedProgress = Math.min(100, Math.max(0, progress));

  return (
    <div
      className={cn(
        "flex max-w-sm flex-col gap-1.5 rounded-lg border border-border bg-background/80 p-2",
        className,
      )}
    >
      {isImage ? (
        <button
          type="button"
          className="overflow-hidden rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onClick={() => setPreviewOpen(true)}
          aria-label={t("media_attachment_open", { name: attachment.name })}
        >
          <img
            src={contentUrl}
            alt={t("media_attachment_image_alt", { name: attachment.name })}
            className={cn(
              "max-h-56 w-full rounded-md object-contain",
              compact && "max-h-32",
            )}
            loading="lazy"
          />
        </button>
      ) : (
        <video
          controls
          src={contentUrl}
          aria-label={t("media_attachment_video_label", {
            name: attachment.name,
          })}
          className={cn(
            "max-h-60 w-full rounded-md bg-black",
            compact && "max-h-32",
          )}
        />
      )}

      {uploading && (
        <div className="flex flex-col gap-1">
          <div className="h-1 w-full overflow-hidden rounded bg-muted">
            <div
              className="h-full bg-primary transition-[width]"
              style={{ width: `${clampedProgress}%` }}
            />
          </div>
          <span className="text-[11px] text-muted-foreground">
            {t("media_attachment_uploading", { progress: clampedProgress })}
          </span>
        </div>
      )}

      {error && (
        <div className="flex items-center justify-between gap-2 text-[11px] text-destructive">
          <p role="alert" className="min-w-0 break-words">
            {error}
          </p>
          {onRetry && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-6 shrink-0 px-2 text-[11px]"
              onClick={onRetry}
            >
              {t("media_attachment_retry")}
            </Button>
          )}
        </div>
      )}

      <div className="flex items-center justify-between gap-2 text-xs">
        <div className="min-w-0">
          <div className="truncate font-medium">{attachment.name}</div>
          <div className="flex items-center gap-1 text-muted-foreground">
            <span>
              {t(
                isImage
                  ? "media_attachment_kind_image"
                  : "media_attachment_kind_video",
              )}
            </span>
            {sizeLabel && (
              <>
                <span aria-hidden="true">·</span>
                <span>{sizeLabel}</span>
              </>
            )}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {downloadUrl && (
            <a
              href={downloadUrl}
              download={attachment.name}
              className="flex size-6 shrink-0 items-center justify-center rounded text-muted-foreground hover:text-foreground"
              aria-label={t("media_attachment_download")}
              title={t("media_attachment_download")}
            >
              <LuDownload className="size-3.5" />
            </a>
          )}
          {onRemove && (
            <Button
              variant="ghost"
              size="icon"
              className="size-6 shrink-0 text-muted-foreground hover:text-foreground"
              onClick={onRemove}
              aria-label={t("attachment_chip_remove")}
            >
              <LuX className="size-3.5" />
            </Button>
          )}
        </div>
      </div>

      {isImage && (
        <Dialog open={previewOpen} onOpenChange={setPreviewOpen}>
          <DialogContent className="max-w-4xl">
            <DialogHeader>
              <DialogTitle>{attachment.name}</DialogTitle>
            </DialogHeader>
            <img
              src={contentUrl}
              alt={t("media_attachment_image_alt", { name: attachment.name })}
              className="max-h-[75vh] w-full object-contain"
            />
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}

export default ChatMediaAttachment;
