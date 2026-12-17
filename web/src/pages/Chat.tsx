import { Button } from "@/components/ui/button";
import { LuMessageSquarePlus } from "react-icons/lu";
import { useTranslation } from "react-i18next";
import { useState, useCallback, useRef, useEffect, useMemo } from "react";
import useSWR from "swr";
import { ChatArtifactPanel } from "@/components/chat/ChatArtifactPanel";
import { ChatArtifactProvider } from "@/components/chat/ChatArtifactProvider";
import { ChatStartingState } from "@/components/chat/ChatStartingState";
import { ChatComposer } from "@/components/chat/ChatComposer";
import ChatSettings from "@/components/chat/ChatSettings";
import { ChatMessageList } from "@/components/chat/ChatMessageList";
import type {
  ChatAgentType,
  ChatMessage,
  ChatPermissionMode,
  GenAIModelsResponse,
  ShowStatsMode,
} from "@/types/chat";
import type { ChatArtifact } from "@/types/artifact";
import { deleteChatArtifact, listChatArtifacts } from "@/api/chat";
import { usePersistence } from "@/hooks/use-persistence";
import { useChatAttachments } from "@/hooks/use-chat-attachments";
import { useChatConversation } from "@/hooks/use-chat-conversation";
import {
  getEventIdsFromToolCalls,
  getFindSimilarObjectsFromToolCalls,
  prependAttachment,
  toolCallsForMessage,
  toolResponsesById,
  updateUserMessageText,
} from "@/utils/chatUtil";
import { removeArtifactFromMessages } from "@/utils/chatStream";

export default function ChatPage() {
  const { t } = useTranslation(["views/chat"]);
  const [input, setInput] = useState("");
  const [attachedEventId, setAttachedEventId] = useState<string | null>(null);
  const [blockOpenState, setBlockOpenState] = useState<Record<string, boolean>>(
    {},
  );
  const handleBlockOpenChange = useCallback(
    (blockId: string, open: boolean) =>
      setBlockOpenState((previous) => ({ ...previous, [blockId]: open })),
    [],
  );
  const [artifactsById, setArtifactsById] = useState<
    Record<string, ChatArtifact>
  >({});
  const [selectedArtifactId, setSelectedArtifactId] = useState<string | null>(
    null,
  );
  const artifactsByIdRef = useRef<Record<string, ChatArtifact>>({});
  const dismissedArtifactIdsRef = useRef<Set<string>>(new Set());
  const onArtifactRef = useRef<(artifact: ChatArtifact) => void>(() => {});
  const onRestoreRef = useRef<(artifacts: ChatArtifact[]) => void>(() => {});
  const scrollRef = useRef<HTMLDivElement>(null);
  const approvalFocusRef = useRef<HTMLDivElement>(null);

  const [showStats, setShowStats] = usePersistence<ShowStatsMode>(
    "chat-show-stats",
    "while_generating",
  );
  const [autoScroll, setAutoScroll] = usePersistence<boolean>(
    "chat-auto-scroll",
    true,
  );
  const [thinkingEnabled, setThinkingEnabled] = usePersistence<boolean>(
    "chat-thinking-enabled",
    false,
  );
  const [agentType, setAgentType] = usePersistence<ChatAgentType>(
    "chat-agent",
    "react",
  );
  const [permissionMode, setPermissionMode] =
    usePersistence<ChatPermissionMode>("chat-permission-mode", "readonly");
  const [preferredModel, setPreferredModel] = usePersistence<string | null>(
    "chat-model",
    null,
  );

  const { data: genaiInfo } = useSWR<GenAIModelsResponse>("genai/models", {
    revalidateOnFocus: false,
  });
  const supportsThinking = useMemo(() => {
    if (!genaiInfo) return false;
    for (const entry of Object.values(genaiInfo)) {
      if (entry.roles?.includes("chat") && entry.supports_toggleable_thinking) {
        return true;
      }
    }
    return false;
  }, [genaiInfo]);
  const chatModels = useMemo(() => {
    if (!genaiInfo) return [];
    const models: string[] = [];
    for (const entry of Object.values(genaiInfo)) {
      if (!entry.roles?.includes("chat") || !entry.default_model) continue;
      if (!models.includes(entry.default_model)) {
        models.push(entry.default_model);
      }
    }
    return models;
  }, [genaiInfo]);
  const chatModel = useMemo(() => {
    if (preferredModel && chatModels.includes(preferredModel)) {
      return preferredModel;
    }
    return chatModels[0] ?? null;
  }, [chatModels, preferredModel]);

  useEffect(() => {
    document.title = t("documentTitle");
  }, [t]);

  const handleArtifactReceived = useCallback((artifact: ChatArtifact) => {
    onArtifactRef.current(artifact);
  }, []);
  const handleConversationRestored = useCallback(
    (artifacts: ChatArtifact[]) => {
      onRestoreRef.current(artifacts);
    },
    [],
  );

  const conversation = useChatConversation({
    t,
    supportsThinking,
    thinkingEnabled: !!thinkingEnabled,
    agentType: agentType ?? null,
    permissionMode: permissionMode ?? null,
    chatModel,
    onArtifact: handleArtifactReceived,
    onRestoreConversation: handleConversationRestored,
  });
  const {
    messages,
    setMessages,
    streaming,
    setStreaming,
    pausedTurn,
    isLoading,
    error,
    notice,
    pendingApprovals,
    approvalDecisions,
    alwaysAllowTools,
    conversationIdRef,
    submitConversation,
    handleApprove,
    handleReject,
    handleAlwaysAllow,
    clearAlwaysAllowTools,
    stopGeneration,
    startNewConversation,
  } = conversation;

  const attachments = useChatAttachments({ isLoading, t });
  const {
    pendingAttachments,
    mediaError,
    clearPendingAttachments,
    handleAddMediaFiles,
    handleRemoveMediaAttachment,
    handleRetryMediaAttachment,
  } = attachments;

  // Auto-scroll to bottom when messages change, but only if near bottom
  useEffect(() => {
    if (!autoScroll) return;
    const el = scrollRef.current;
    if (!el) return;
    const isNearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 150;
    if (isNearBottom) {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    }
  }, [messages, streaming, autoScroll]);

  useEffect(() => {
    if (!pendingApprovals?.length) return;
    approvalFocusRef.current?.scrollIntoView({
      behavior: "smooth",
      block: "center",
    });
  }, [pendingApprovals]);

  useEffect(() => {
    artifactsByIdRef.current = artifactsById;
  }, [artifactsById]);

  const applyArtifactUpdates = useCallback(
    (updated: ChatArtifact[]) => {
      if (updated.length === 0) return;

      const updates = new Map(
        updated.map((artifact) => [artifact.id, artifact] as const),
      );
      const previous = artifactsByIdRef.current;
      setArtifactsById((current) => {
        const next = { ...current };
        for (const [id, artifact] of updates) {
          next[id] = { ...next[id], ...artifact };
        }
        return next;
      });

      const justReady = updated.find(
        (artifact) =>
          artifact.status === "ready" &&
          previous[artifact.id]?.status === "queued" &&
          !dismissedArtifactIdsRef.current.has(artifact.id),
      );
      if (justReady) {
        setSelectedArtifactId((current) => current ?? justReady.id);
      }

      const mergeIntoMessages = (list: ChatMessage[]) =>
        list.map((message) => {
          if (!message.artifacts?.length) return message;
          let changed = false;
          const artifacts = message.artifacts.map((artifact) => {
            const update = updates.get(artifact.id);
            if (!update) return artifact;
            changed = true;
            return { ...artifact, ...update };
          });
          return changed ? { ...message, artifacts } : message;
        });
      setMessages(mergeIntoMessages);
      setStreaming((current) =>
        current
          ? { ...current, chain: mergeIntoMessages(current.chain) }
          : current,
      );
    },
    [setMessages, setStreaming],
  );

  onArtifactRef.current = (artifact) => {
    applyArtifactUpdates([artifact]);
  };
  onRestoreRef.current = (restoredArtifacts) => {
    setArtifactsById(
      Object.fromEntries(
        restoredArtifacts.map((artifact) => [artifact.id, artifact]),
      ),
    );
    const latestReady = [...restoredArtifacts]
      .filter((artifact) => artifact.status === "ready")
      .sort((a, b) => (a.created_at ?? "").localeCompare(b.created_at ?? ""))
      .at(-1);
    dismissedArtifactIdsRef.current.clear();
    setSelectedArtifactId(latestReady?.id ?? null);
  };

  const refetchArtifacts = useCallback(async () => {
    const conversationId = conversationIdRef.current;
    if (!conversationId) return;
    applyArtifactUpdates(await listChatArtifacts(conversationId));
  }, [applyArtifactUpdates, conversationIdRef]);

  const hasQueuedArtifacts = useMemo(
    () =>
      Object.values(artifactsById).some(
        (artifact) => artifact.status === "queued",
      ),
    [artifactsById],
  );

  useEffect(() => {
    if (!hasQueuedArtifacts) return;
    const timer = window.setInterval(() => {
      void refetchArtifacts().catch(() => {});
    }, 4000);
    return () => window.clearInterval(timer);
  }, [hasQueuedArtifacts, refetchArtifacts]);

  const handleOpenArtifact = useCallback(
    (artifact: ChatArtifact | null, artifactId?: string) => {
      const targetId = artifact?.id ?? artifactId;
      if (!targetId) return;
      if (artifact) {
        setArtifactsById((previous) => ({
          ...previous,
          [artifact.id]: { ...previous[artifact.id], ...artifact },
        }));
      }
      setSelectedArtifactId(targetId);
      void refetchArtifacts().catch(() => {});
    },
    [refetchArtifacts],
  );

  const handleArtifactUpdated = useCallback(
    (artifact: ChatArtifact) => {
      applyArtifactUpdates([artifact]);
    },
    [applyArtifactUpdates],
  );

  const handleDeleteArtifact = useCallback(
    async (artifact: ChatArtifact) => {
      await deleteChatArtifact(artifact.id);
      setArtifactsById((previous) => {
        const next = { ...previous };
        delete next[artifact.id];
        return next;
      });
      const withoutArtifact = (list: ChatMessage[]) =>
        removeArtifactFromMessages(list, artifact.id);
      setMessages(withoutArtifact);
      setStreaming((current) =>
        current
          ? { ...current, chain: withoutArtifact(current.chain) }
          : current,
      );
      setSelectedArtifactId((current) =>
        current === artifact.id ? null : current,
      );
    },
    [setMessages, setStreaming],
  );

  const recentEventIds = useMemo(() => {
    const responses = toolResponsesById(messages);
    for (let i = messages.length - 1; i >= 0; i--) {
      const msg = messages[i];
      if (msg.role !== "assistant" || !msg.tool_calls?.length) continue;
      const calls = toolCallsForMessage(msg, responses);
      const similar = getFindSimilarObjectsFromToolCalls(calls);
      if (similar) return similar.results.map((e) => e.id);
      const events = getEventIdsFromToolCalls(calls);
      if (events.length > 0) return events.map((e) => e.id);
    }
    return [];
  }, [messages]);

  const sendMessage = useCallback(
    (textOverride?: string, attachmentIds?: string[]) => {
      const text = (textOverride ?? input).trim();
      const pendingUploading = pendingAttachments.some(
        (item) => item.status === "uploading",
      );
      const pendingFailed = pendingAttachments.some(
        (item) => item.status === "failed",
      );
      const readyIds = pendingAttachments.flatMap((item) =>
        item.status === "ready" && item.uploaded ? [item.uploaded.id] : [],
      );
      const ids = attachmentIds ?? (readyIds.length > 0 ? readyIds : undefined);

      if (isLoading || pendingUploading || pendingFailed) {
        return;
      }
      if (!text && (!ids || ids.length === 0)) {
        return;
      }

      const wireText = attachedEventId
        ? prependAttachment(text, attachedEventId)
        : text;
      setInput("");
      setAttachedEventId(null);
      clearPendingAttachments();
      submitConversation(
        [...messages, { role: "user", content: wireText }],
        undefined,
        ids,
      );
    },
    [
      attachedEventId,
      clearPendingAttachments,
      input,
      isLoading,
      messages,
      pendingAttachments,
      submitConversation,
    ],
  );

  const startNewChat = useCallback(() => {
    startNewConversation();
    setInput("");
    setAttachedEventId(null);
    clearPendingAttachments();
    setBlockOpenState({});
    setArtifactsById({});
    setSelectedArtifactId(null);
    dismissedArtifactIdsRef.current.clear();
  }, [clearPendingAttachments, startNewConversation]);

  const handleEditSubmit = useCallback(
    (messageIndex: number, newContent: string) => {
      const original = messages[messageIndex];
      const content = original
        ? updateUserMessageText(original.content, newContent)
        : newContent;
      submitConversation([...messages, { role: "user", content }]);
    },
    [messages, submitConversation],
  );

  const handleClearAttachment = useCallback(() => {
    setAttachedEventId(null);
  }, []);

  const hasStarted = messages.length > 0 || streaming != null;
  const selectedArtifact = selectedArtifactId
    ? (artifactsById[selectedArtifactId] ?? null)
    : null;

  return (
    <ChatArtifactProvider onOpenArtifact={handleOpenArtifact}>
      <div className="flex size-full flex-col">
        <div className="flex shrink-0 items-center justify-end gap-2 px-2 pb-3 pt-2 md:px-4 md:pt-4">
          {hasStarted && (
            <Button
              className="flex items-center md:gap-2"
              aria-label={t("new_chat")}
              size="sm"
              onClick={startNewChat}
            >
              <LuMessageSquarePlus className="text-secondary-foreground" />
              <span className="hidden md:inline">{t("new_chat")}</span>
            </Button>
          )}
          <ChatSettings
            showStats={showStats ?? "while_generating"}
            setShowStats={setShowStats}
            autoScroll={autoScroll ?? true}
            setAutoScroll={setAutoScroll}
            alwaysAllowTools={alwaysAllowTools}
            clearAlwaysAllowTools={clearAlwaysAllowTools}
            agent={agentType ?? "react"}
            setAgent={setAgentType}
            mode={permissionMode ?? "readonly"}
            setMode={setPermissionMode}
          />
        </div>
        <div
          ref={scrollRef}
          className="scrollbar-container flex min-h-0 flex-1 flex-col overflow-y-auto"
        >
          <div className="flex flex-1 justify-center px-2 md:px-4">
            <div className="flex w-full flex-col xl:w-[50%] 3xl:w-[35%]">
              {hasStarted ? (
                <ChatMessageList
                  messages={messages}
                  streaming={streaming}
                  pausedTurn={pausedTurn}
                  pendingApprovals={pendingApprovals}
                  approvalDecisions={approvalDecisions}
                  error={error}
                  notice={notice}
                  isLoading={isLoading}
                  showStats={showStats}
                  blockOpenState={blockOpenState}
                  onBlockOpenChange={handleBlockOpenChange}
                  onEditSubmit={handleEditSubmit}
                  onApprove={handleApprove}
                  onAlwaysAllow={handleAlwaysAllow}
                  onReject={handleReject}
                  onAttach={setAttachedEventId}
                  approvalFocusRef={approvalFocusRef}
                />
              ) : (
                <ChatStartingState
                  onSendMessage={sendMessage}
                  supportsThinking={supportsThinking}
                  thinkingEnabled={!!thinkingEnabled}
                  setThinkingEnabled={setThinkingEnabled}
                  models={chatModels}
                  model={chatModel ?? undefined}
                  setModel={setPreferredModel}
                  mediaAttachments={pendingAttachments}
                  onAddMediaFiles={handleAddMediaFiles}
                  onRemoveMediaAttachment={handleRemoveMediaAttachment}
                  onRetryMediaAttachment={handleRetryMediaAttachment}
                  mediaError={mediaError}
                />
              )}
            </div>
          </div>
        </div>
        {hasStarted && (
          <div className="flex shrink-0 justify-center p-2 md:px-4 md:pb-4">
            <div className="flex w-full xl:w-[50%] 3xl:w-[35%]">
              <ChatComposer
                input={input}
                setInput={setInput}
                sendMessage={sendMessage}
                isLoading={isLoading}
                disabled={pendingApprovals != null}
                placeholder={
                  pendingApprovals != null
                    ? t("approval.placeholder")
                    : t("placeholder")
                }
                attachedEventId={attachedEventId}
                onClearAttachment={handleClearAttachment}
                onAttach={setAttachedEventId}
                onStop={stopGeneration}
                recentEventIds={recentEventIds}
                supportsThinking={supportsThinking}
                thinkingEnabled={!!thinkingEnabled}
                setThinkingEnabled={setThinkingEnabled}
                models={chatModels}
                model={chatModel ?? undefined}
                setModel={setPreferredModel}
                mediaAttachments={pendingAttachments}
                onAddMediaFiles={handleAddMediaFiles}
                onRemoveMediaAttachment={handleRemoveMediaAttachment}
                onRetryMediaAttachment={handleRetryMediaAttachment}
                mediaError={mediaError}
              />
            </div>
          </div>
        )}
        <ChatArtifactPanel
          artifact={selectedArtifact}
          open={!!selectedArtifactId}
          onOpenChange={(open) => {
            if (!open) {
              setSelectedArtifactId((current) => {
                if (current) dismissedArtifactIdsRef.current.add(current);
                return null;
              });
            }
          }}
          onDelete={handleDeleteArtifact}
          onArtifactUpdated={handleArtifactUpdated}
        />
      </div>
    </ChatArtifactProvider>
  );
}
