import type { ChatArtifact } from "@/types/artifact";
import type { ChatMessage } from "@/types/chat";

export const hasChatText = (content: unknown): content is string =>
  typeof content === "string" && content.trim().length > 0;

export const mergeChatArtifacts = (
  current: ChatArtifact[] | undefined,
  incoming: ChatArtifact[],
): ChatArtifact[] => {
  const merged = [...(current ?? [])];
  for (const artifact of incoming) {
    const index = merged.findIndex((item) => item.id === artifact.id);
    if (index >= 0) {
      merged[index] = { ...merged[index], ...artifact };
    } else {
      merged.push(artifact);
    }
  }
  return merged;
};

export function removeArtifactFromMessages(
  messages: ChatMessage[],
  artifactId: string,
): ChatMessage[] {
  return messages.map((message) => {
    if (!message.artifacts?.some((item) => item.id === artifactId)) {
      return message;
    }
    const artifacts = message.artifacts.filter(
      (item) => item.id !== artifactId,
    );
    return {
      ...message,
      artifacts: artifacts.length ? artifacts : undefined,
    };
  });
}
