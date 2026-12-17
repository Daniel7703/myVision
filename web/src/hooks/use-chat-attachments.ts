import axios from "axios";
import type { TFunction } from "i18next";
import { useCallback, useEffect, useRef, useState } from "react";
import { uploadChatAttachment } from "@/api/chat";
import type { ChatAttachmentKind, PendingChatAttachment } from "@/types/chat";
import {
  createLocalAttachmentId,
  MAX_CHAT_ATTACHMENTS,
  revokePreviewUrls,
  validateChatAttachmentFiles,
} from "@/utils/chatAttachments";

type UseChatAttachmentsOptions = {
  isLoading: boolean;
  t: TFunction;
};

export function useChatAttachments({
  isLoading,
  t,
}: UseChatAttachmentsOptions) {
  const [pendingAttachments, setPendingAttachments] = useState<
    PendingChatAttachment[]
  >([]);
  const [mediaError, setMediaError] = useState<string | null>(null);
  const pendingAttachmentsRef = useRef<PendingChatAttachment[]>([]);

  useEffect(() => {
    pendingAttachmentsRef.current = pendingAttachments;
  }, [pendingAttachments]);

  useEffect(() => {
    return () => {
      revokePreviewUrls(pendingAttachmentsRef.current);
    };
  }, []);

  const clearPendingAttachments = useCallback(() => {
    revokePreviewUrls(pendingAttachmentsRef.current);
    setPendingAttachments([]);
    setMediaError(null);
  }, []);

  const startUpload = useCallback(
    async (localId: string, file: File) => {
      setPendingAttachments((prev) =>
        prev.map((item) =>
          item.localId === localId
            ? { ...item, status: "uploading", progress: 0, error: undefined }
            : item,
        ),
      );
      try {
        const uploaded = await uploadChatAttachment(file, (percent) => {
          setPendingAttachments((prev) =>
            prev.map((item) =>
              item.localId === localId
                ? {
                    ...item,
                    progress: Math.min(100, Math.max(0, percent)),
                  }
                : item,
            ),
          );
        });
        setPendingAttachments((prev) =>
          prev.map((item) =>
            item.localId === localId
              ? {
                  ...item,
                  status: "ready",
                  progress: 100,
                  uploaded,
                  error: undefined,
                }
              : item,
          ),
        );
      } catch (err) {
        const serverMessage = axios.isAxiosError(err)
          ? (err.response?.data as { error?: string } | undefined)?.error
          : undefined;
        const message =
          serverMessage || t("media_error_upload", { name: file.name });
        setPendingAttachments((prev) =>
          prev.map((item) =>
            item.localId === localId
              ? { ...item, status: "failed", progress: 0, error: message }
              : item,
          ),
        );
      }
    },
    [t],
  );

  const handleAddMediaFiles = useCallback(
    (files: File[]) => {
      if (isLoading) {
        return;
      }

      const validations = validateChatAttachmentFiles(
        files,
        pendingAttachments.length,
      );
      let nextError: string | null = null;
      const newItems: PendingChatAttachment[] = [];

      validations.forEach((validation, index) => {
        const file = files[index];
        if (!validation.ok) {
          nextError =
            validation.errorKey === "media_error_too_many"
              ? t("media_error_too_many", { count: MAX_CHAT_ATTACHMENTS })
              : t(validation.errorKey, { name: file.name });
          return;
        }

        const kind: ChatAttachmentKind = validation.kind;
        newItems.push({
          localId: createLocalAttachmentId(),
          file,
          kind,
          name: file.name,
          mediaType: file.type || (kind === "image" ? "image/*" : "video/*"),
          sizeBytes: file.size,
          previewUrl: URL.createObjectURL(file),
          status: "uploading",
          progress: 0,
        });
      });

      setMediaError(nextError);
      if (newItems.length > 0) {
        setPendingAttachments((prev) => [...prev, ...newItems]);
        newItems.forEach((item) => {
          void startUpload(item.localId, item.file);
        });
      }
    },
    [isLoading, pendingAttachments.length, startUpload, t],
  );

  const handleRemoveMediaAttachment = useCallback((localId: string) => {
    const target = pendingAttachmentsRef.current.find(
      (item) => item.localId === localId,
    );
    if (target) {
      URL.revokeObjectURL(target.previewUrl);
    }
    setPendingAttachments((prev) =>
      prev.filter((item) => item.localId !== localId),
    );
    setMediaError(null);
  }, []);

  const handleRetryMediaAttachment = useCallback(
    (localId: string) => {
      const target = pendingAttachmentsRef.current.find(
        (item) => item.localId === localId,
      );
      if (target) {
        setMediaError(null);
        void startUpload(target.localId, target.file);
      }
    },
    [startUpload],
  );

  return {
    pendingAttachments,
    mediaError,
    clearPendingAttachments,
    handleAddMediaFiles,
    handleRemoveMediaAttachment,
    handleRetryMediaAttachment,
  };
}
