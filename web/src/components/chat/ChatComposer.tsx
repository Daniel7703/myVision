import { useRef } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { FaArrowUpLong, FaStop } from "react-icons/fa6";
import { LuBrain, LuImagePlus } from "react-icons/lu";
import { useTranslation } from "react-i18next";
import { cn } from "@/lib/utils";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { ChatAttachmentChip } from "@/components/chat/ChatAttachmentChip";
import { ChatMediaAttachment } from "@/components/chat/ChatMediaAttachment";
import { ChatQuickReplies } from "@/components/chat/ChatQuickReplies";
import { ChatPaperclipButton } from "@/components/chat/ChatPaperclipButton";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type { PendingChatAttachment } from "@/types/chat";

type ChatComposerProps = {
  input: string;
  setInput: (value: string) => void;
  sendMessage: (textOverride?: string) => void;
  placeholder: string;

  supportsThinking: boolean;
  thinkingEnabled: boolean;
  setThinkingEnabled: (value: boolean | undefined) => void;

  /** Chat-role models and the browser's current choice. Hidden when empty. */
  models?: string[];
  model?: string;
  setModel?: (value: string) => void;

  isLoading?: boolean;
  onStop?: () => void;
  /** Blocks input without showing the stop button, e.g. while a tool call
   * is waiting for the user's approval. */
  disabled?: boolean;

  attachedEventId?: string | null;
  onClearAttachment?: () => void;
  onAttach?: (eventId: string) => void;
  recentEventIds?: string[];

  mediaAttachments?: PendingChatAttachment[];
  onAddMediaFiles?: (files: File[]) => void;
  onRemoveMediaAttachment?: (localId: string) => void;
  onRetryMediaAttachment?: (localId: string) => void;
  mediaError?: string | null;

  large?: boolean;
};

export function ChatComposer({
  input,
  setInput,
  sendMessage,
  placeholder,
  supportsThinking,
  thinkingEnabled,
  setThinkingEnabled,
  models,
  model,
  setModel,
  isLoading = false,
  onStop,
  disabled = false,
  attachedEventId,
  onClearAttachment,
  onAttach,
  recentEventIds,
  mediaAttachments,
  onAddMediaFiles,
  onRemoveMediaAttachment,
  onRetryMediaAttachment,
  mediaError,
  large = false,
}: ChatComposerProps) {
  const { t } = useTranslation(["views/chat"]);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const mediaUploading =
    mediaAttachments?.some((item) => item.status === "uploading") ?? false;
  const mediaHasFailed =
    mediaAttachments?.some((item) => item.status === "failed") ?? false;
  const hasReadyMedia =
    mediaAttachments?.some((item) => item.status === "ready") ?? false;

  const showPaperclip = !!onAttach;
  const showStop = isLoading && !!onStop;
  const inputBlocked = isLoading || disabled;
  const sendBlocked = inputBlocked || mediaUploading || mediaHasFailed;
  const canSend = !sendBlocked && (input.trim().length > 0 || hasReadyMedia);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (canSend) {
        sendMessage();
      }
    }
  };

  return (
    <div className="flex w-full flex-col items-stretch justify-center gap-2 rounded-xl bg-secondary p-3">
      {mediaAttachments && mediaAttachments.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {mediaAttachments.map((item) => (
            <ChatMediaAttachment
              key={item.localId}
              attachment={{
                type: "attachment",
                attachment_id: item.uploaded?.id ?? "",
                kind: item.kind,
                name: item.name,
                media_type: item.mediaType,
                size_bytes: item.sizeBytes,
              }}
              previewUrl={item.previewUrl}
              onRemove={() => onRemoveMediaAttachment?.(item.localId)}
              uploading={item.status === "uploading"}
              progress={item.progress}
              error={item.error}
              onRetry={
                item.status === "failed" && onRetryMediaAttachment
                  ? () => onRetryMediaAttachment(item.localId)
                  : undefined
              }
              className="max-w-[16rem]"
            />
          ))}
        </div>
      )}
      {mediaError && (
        <p className="text-xs text-destructive" role="alert">
          {mediaError}
        </p>
      )}
      {attachedEventId && onClearAttachment && (
        <div className="flex items-center">
          <ChatAttachmentChip
            eventId={attachedEventId}
            mode="composer"
            onRemove={onClearAttachment}
          />
        </div>
      )}
      {attachedEventId && (
        <ChatQuickReplies
          onSend={(text) => sendMessage(text)}
          disabled={sendBlocked}
        />
      )}
      <div className="flex w-full flex-row items-center gap-2">
        {onAddMediaFiles && (
          <>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept="image/jpeg,image/png,image/webp,image/gif,video/mp4,video/webm,video/quicktime,video/mpeg,video/x-matroska,.jpg,.jpeg,.png,.webp,.gif,.mp4,.webm,.mov,.mpeg,.mpg,.mkv"
              className="hidden"
              aria-hidden="true"
              tabIndex={-1}
              onChange={(e) => {
                if (e.target.files?.length) {
                  onAddMediaFiles(Array.from(e.target.files));
                }
                e.target.value = "";
              }}
            />
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-10 shrink-0 rounded-full"
              disabled={inputBlocked}
              aria-label={t("media_upload_button")}
              onClick={() => fileInputRef.current?.click()}
            >
              <LuImagePlus className="size-4" />
            </Button>
          </>
        )}
        {showPaperclip && (
          <ChatPaperclipButton
            recentEventIds={recentEventIds ?? []}
            onAttach={onAttach!}
            disabled={inputBlocked || attachedEventId != null}
          />
        )}
        {supportsThinking && (
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  size="sm"
                  variant={thinkingEnabled ? "select" : "ghost"}
                  aria-pressed={thinkingEnabled}
                  aria-label={t("thinking.toggle")}
                  className={cn(
                    "flex size-9 shrink-0 items-center justify-center rounded-full p-0",
                    !thinkingEnabled && "text-secondary-foreground",
                  )}
                  onClick={() => setThinkingEnabled(!thinkingEnabled)}
                  disabled={inputBlocked}
                >
                  <LuBrain className="size-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>{t("thinking.toggle")}</TooltipContent>
            </Tooltip>
          </TooltipProvider>
        )}
        {models && models.length > 0 && setModel && model && (
          <Select
            value={model}
            onValueChange={setModel}
            disabled={inputBlocked}
          >
            <SelectTrigger
              aria-label={t("model.select")}
              className="h-9 w-auto max-w-[10rem] shrink-0 gap-1 rounded-full border-transparent bg-transparent px-2 text-xs shadow-none dark:bg-transparent"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {models.map((name) => (
                <SelectItem key={name} value={name} className="text-xs">
                  {name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
        <Input
          className={cn(
            "w-full flex-1 border-transparent bg-transparent shadow-none focus-visible:ring-0 dark:bg-transparent",
            large && "h-12 text-base",
          )}
          placeholder={placeholder}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
          aria-busy={isLoading}
          disabled={disabled}
        />
        {showStop ? (
          <Button
            variant="destructive"
            className="size-10 shrink-0 rounded-full"
            onClick={onStop}
          >
            <FaStop className="size-3" />
          </Button>
        ) : (
          <Button
            variant="select"
            className="size-10 shrink-0 rounded-full"
            disabled={!canSend}
            onClick={() => sendMessage()}
          >
            <FaArrowUpLong className="size-4" />
          </Button>
        )}
      </div>
    </div>
  );
}
