import axios from "axios";

import type { ChatArtifact } from "@/types/artifact";
import type { ChatAttachment } from "@/types/chat";

export type ChatArtifactsResponse = {
  artifacts: ChatArtifact[];
};

export type ChatArtifactDeleteResponse = {
  success: boolean;
};

/** List the artifacts stored for a conversation, oldest first. */
export async function listChatArtifacts(
  conversationId: string,
): Promise<ChatArtifact[]> {
  const response = await axios.get<ChatArtifactsResponse>("chat/artifacts", {
    params: { conversation_id: conversationId },
  });
  return response.data.artifacts ?? [];
}

/** Build the content URL for inline viewing or a download. */
export function chatArtifactContentUrl(
  artifactId: string,
  download = false,
): string {
  const base = axios.defaults.baseURL ?? "";
  const content = `${base}chat/artifacts/${encodeURIComponent(artifactId)}/content`;
  return download ? `${content}?download=1` : content;
}

/** Build the content URL for an uploaded chat attachment. */
export function chatAttachmentContentUrl(
  attachmentId: string,
  download = false,
): string {
  const base = axios.defaults.baseURL ?? "";
  const content = `${base}chat/attachments/${encodeURIComponent(attachmentId)}/content`;
  return download ? `${content}?download=1` : content;
}

export async function uploadChatAttachment(
  file: File,
  onProgress?: (percent: number) => void,
): Promise<ChatAttachment> {
  const data = new FormData();
  data.append("file", file);
  const response = await axios.post<{ attachment: ChatAttachment }>(
    "chat/attachments",
    data,
    {
      onUploadProgress: (event) => {
        if (onProgress && event.total) {
          onProgress(Math.round((event.loaded * 100) / event.total));
        }
      },
    },
  );
  return response.data.attachment;
}

/** Delete an artifact and its file. Deleting a missing artifact succeeds. */
export async function deleteChatArtifact(artifactId: string): Promise<void> {
  await axios.delete(`chat/artifacts/${encodeURIComponent(artifactId)}`);
}

export type CameraTuningPatchApplyResponse = {
  success: boolean;
  artifact_id: string;
  status: string;
  applied_at: string;
  backup_path?: string | null;
  requires_restart: boolean;
  restart_fields: string[];
};

/** Apply a camera tuning patch after an admin reviews it. */
export async function applyCameraTuningPatch(
  artifactId: string,
): Promise<CameraTuningPatchApplyResponse> {
  const response = await axios.post<CameraTuningPatchApplyResponse>(
    `camera_tuning/patches/${encodeURIComponent(artifactId)}/apply`,
  );
  return response.data;
}
