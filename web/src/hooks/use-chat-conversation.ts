import axios from "axios";
import type { TFunction } from "i18next";
import { useCallback, useEffect, useRef, useState } from "react";
import type { ChatArtifact } from "@/types/artifact";
import type {
  AlwaysAllowResponse,
  ChatAgentType,
  ChatConversationResponse,
  ChatMessage,
  ChatPermissionMode,
  PendingToolCall,
  ToolDecision,
} from "@/types/chat";
import { usePersistence } from "@/hooks/use-persistence";
import { hasMessageContent, restoreConversation } from "@/utils/chatUtil";
import type { ResumeOptions, StreamDoneResult } from "@/hooks/use-chat-stream";
import { useChatStream } from "@/hooks/use-chat-stream";

const NO_TOOLS: string[] = [];

type UseChatConversationOptions = {
  t: TFunction;
  supportsThinking: boolean;
  thinkingEnabled: boolean;
  agentType: ChatAgentType | null;
  permissionMode: ChatPermissionMode | null;
  chatModel: string | null;
  onArtifact: (artifact: ChatArtifact) => void;
  onRestoreConversation: (artifacts: ChatArtifact[]) => void;
};

export function useChatConversation({
  t,
  supportsThinking,
  thinkingEnabled,
  agentType,
  permissionMode,
  chatModel,
  onArtifact,
  onRestoreConversation,
}: UseChatConversationOptions) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [pendingApprovals, setPendingApprovals] = useState<
    PendingToolCall[] | null
  >(null);
  const [approvalDecisions, setApprovalDecisions] = useState<
    Record<string, ToolDecision>
  >({});
  const [alwaysAllowTools, setAlwaysAllowTools] = useState<string[]>(NO_TOOLS);
  const alwaysAllowRef = useRef<string[]>(NO_TOOLS);
  alwaysAllowRef.current = alwaysAllowTools;
  const conversationIdRef = useRef<string | null>(null);
  const [
    storedConversationId,
    setStoredConversationId,
    conversationIdLoaded,
    clearStoredConversationId,
  ] = usePersistence<string | null>("chat-conversation-id", null);
  const onRestoreRef = useRef(onRestoreConversation);
  onRestoreRef.current = onRestoreConversation;

  const handleConversation = useCallback(
    (id: string) => {
      conversationIdRef.current = id;
      setStoredConversationId(id);
    },
    [setStoredConversationId],
  );

  const stream = useChatStream({
    t,
    supportsThinking,
    thinkingEnabled,
    agentType,
    permissionMode,
    chatModel,
    onConversation: handleConversation,
    onArtifact,
  });

  const {
    streaming,
    setStreaming,
    pausedTurn,
    setPausedTurn,
    isLoading,
    error,
    setError,
    notice,
    loadingRef,
    abortRef,
    submitTurn,
    stopStream,
    cancelStream,
  } = stream;

  // Read the always allow policy of this user from the server.
  useEffect(() => {
    let cancelled = false;
    axios
      .get<AlwaysAllowResponse>(
        `${axios.defaults.baseURL ?? ""}chat/always-allow`,
      )
      .then((response) => {
        if (cancelled) return;
        setAlwaysAllowTools(response.data?.tools ?? NO_TOOLS);
      })
      .catch(() => {
        if (cancelled) return;
        setAlwaysAllowTools(NO_TOOLS);
      });

    return () => {
      cancelled = true;
    };
  }, []);

  // Reopen the conversation this browser was last on.
  useEffect(() => {
    if (!conversationIdLoaded) return;
    const id = storedConversationId;
    if (!id) return;
    if (conversationIdRef.current === id) return;
    if (loadingRef.current || abortRef.current) return;

    let cancelled = false;
    axios
      .get<ChatConversationResponse>(
        `${axios.defaults.baseURL ?? ""}chat/conversations/${id}`,
      )
      .then((response) => {
        if (cancelled || loadingRef.current || abortRef.current) return;
        const restored = restoreConversation(response.data);
        const restoredArtifacts = restored.artifacts ?? [];
        conversationIdRef.current = id;
        setMessages(restored.messages);
        onRestoreRef.current(restoredArtifacts);
        setError(null);
        setApprovalDecisions({});
        setPausedTurn(null);
        setPendingApprovals(
          restored.pendingApprovals.length ? restored.pendingApprovals : null,
        );
      })
      .catch(() => {
        if (cancelled) return;
        conversationIdRef.current = null;
        clearStoredConversationId();
      });

    return () => {
      cancelled = true;
    };
  }, [
    abortRef,
    clearStoredConversationId,
    conversationIdLoaded,
    loadingRef,
    setError,
    setPausedTurn,
    storedConversationId,
  ]);

  const submitConversation = useCallback(
    async function submit(
      messagesToSend: ChatMessage[],
      resume?: ResumeOptions,
      attachmentIds?: string[],
    ) {
      if (loadingRef.current) return;
      const last = messagesToSend[messagesToSend.length - 1];
      if (!last) return;
      if (resume) {
        if (
          !resume.paused &&
          (last.role !== "assistant" || !last.tool_calls?.length)
        ) {
          return;
        }
      } else if (
        last.role !== "user" ||
        (!hasMessageContent(last.content) && !attachmentIds?.length)
      ) {
        return;
      }

      setPausedTurn(null);
      setPendingApprovals(null);
      setApprovalDecisions({});
      setMessages(messagesToSend);

      await submitTurn({
        messagesToSend,
        conversationId: conversationIdRef.current,
        resume,
        attachmentIds,
        onDone: ({ chain, approvals, hadError }: StreamDoneResult) => {
          setMessages(chain);
          if (!hadError && approvals?.length) {
            const allowed = alwaysAllowRef.current;
            const auto: Record<string, ToolDecision> = {};
            for (const tc of approvals) {
              if (allowed.includes(tc.name)) auto[tc.id] = "approve";
            }
            if (Object.keys(auto).length === approvals.length) {
              submit(chain, { toolDecisions: auto, paused: true });
            } else {
              setApprovalDecisions(auto);
              setPendingApprovals(approvals);
            }
          }
        },
      });
    },
    [loadingRef, setPausedTurn, submitTurn],
  );

  const applyDecisions = useCallback(
    (next: Record<string, ToolDecision>) => {
      setApprovalDecisions(next);
      if (!pendingApprovals) return;
      if (!pendingApprovals.every((tc) => next[tc.id] !== undefined)) return;
      submitConversation(messages, {
        toolDecisions: next,
        paused: true,
      });
    },
    [messages, pendingApprovals, submitConversation],
  );

  const handleApprove = useCallback(
    (id: string) => applyDecisions({ ...approvalDecisions, [id]: "approve" }),
    [applyDecisions, approvalDecisions],
  );

  const handleReject = useCallback(
    (id: string) => applyDecisions({ ...approvalDecisions, [id]: "reject" }),
    [applyDecisions, approvalDecisions],
  );

  const handleAlwaysAllow = useCallback(
    (id: string, name: string) => {
      const next = { ...approvalDecisions, [id]: "approve" as const };
      for (const tc of pendingApprovals ?? []) {
        if (tc.name === name) next[tc.id] = "approve";
      }
      applyDecisions(next);

      axios
        .post<AlwaysAllowResponse>(
          `${axios.defaults.baseURL ?? ""}chat/always-allow`,
          { tool: name },
        )
        .then((response) => {
          setAlwaysAllowTools(response.data?.tools ?? NO_TOOLS);
        })
        .catch(() => {
          setAlwaysAllowTools(alwaysAllowRef.current);
        });
    },
    [applyDecisions, approvalDecisions, pendingApprovals],
  );

  const clearAlwaysAllowTools = useCallback(() => {
    axios
      .delete<AlwaysAllowResponse>(
        `${axios.defaults.baseURL ?? ""}chat/always-allow`,
      )
      .then((response) => {
        setAlwaysAllowTools(response.data?.tools ?? NO_TOOLS);
      })
      .catch(() => {
        setAlwaysAllowTools(alwaysAllowRef.current);
      });
  }, []);

  const stopGeneration = useCallback(() => {
    stopStream();
    setPendingApprovals(null);
    setApprovalDecisions({});
  }, [stopStream]);

  const startNewConversation = useCallback(() => {
    cancelStream();
    setMessages([]);
    setPendingApprovals(null);
    setApprovalDecisions({});
    conversationIdRef.current = null;
    clearStoredConversationId();
  }, [cancelStream, clearStoredConversationId]);

  return {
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
  };
}
