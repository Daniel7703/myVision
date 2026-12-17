import axios from "axios";
import type { TFunction } from "i18next";
import { useCallback, useRef, useState } from "react";
import type { ChatArtifact } from "@/types/artifact";
import type {
  ChatAgentType,
  ChatMessage,
  ChatNotice,
  ChatPermissionMode,
  ChatStats,
  ChatTraceBlock,
  PendingToolCall,
  ToolDecision,
} from "@/types/chat";
import {
  applyTraceChunk,
  hasMessageContent,
  streamChatCompletion,
} from "@/utils/chatUtil";
import { mergeChatArtifacts } from "@/utils/chatStream";

export type StreamingTurn = {
  content: string;
  reasoning: string;
  chain: ChatMessage[];
  /** The blocks of the model call that is still in flight. */
  blocks: ChatTraceBlock[];
  stats?: ChatStats;
};

export type PausedTurn = {
  content: string;
  reasoning: string;
  blocks: ChatTraceBlock[];
  stats?: ChatStats;
};

export type ResumeOptions = {
  toolDecisions: Record<string, ToolDecision>;
  paused?: boolean;
};

export type StreamDoneResult = {
  chain: ChatMessage[];
  approvals: PendingToolCall[] | null;
  hadError: boolean;
};

type UseChatStreamOptions = {
  t: TFunction;
  supportsThinking: boolean;
  thinkingEnabled: boolean;
  agentType: ChatAgentType | null;
  permissionMode: ChatPermissionMode | null;
  chatModel: string | null;
  onConversation: (id: string) => void;
  onArtifact: (artifact: ChatArtifact) => void;
};

type SubmitTurnArgs = {
  messagesToSend: ChatMessage[];
  conversationId: string | null;
  resume?: ResumeOptions;
  attachmentIds?: string[];
  onDone: (result: StreamDoneResult) => void;
};

export function useChatStream({
  t,
  supportsThinking,
  thinkingEnabled,
  agentType,
  permissionMode,
  chatModel,
  onConversation,
  onArtifact,
}: UseChatStreamOptions) {
  const [streaming, setStreaming] = useState<StreamingTurn | null>(null);
  const [pausedTurn, setPausedTurn] = useState<PausedTurn | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<ChatNotice | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const loadingRef = useRef(false);

  const submitTurn = useCallback(
    async ({
      messagesToSend,
      conversationId,
      resume,
      attachmentIds,
      onDone,
    }: SubmitTurnArgs) => {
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

      setError(null);
      setNotice(null);
      setPausedTurn(null);
      setStreaming({ content: "", reasoning: "", chain: [], blocks: [] });
      loadingRef.current = true;
      setIsLoading(true);

      const baseURL = axios.defaults.baseURL ?? "";
      const url = `${baseURL}chat/completion`;
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        ...(axios.defaults.headers.common as Record<string, string>),
      };

      const controller = new AbortController();
      abortRef.current = controller;

      let chain: ChatMessage[] = [];
      let hadError = false;
      let approvals: PendingToolCall[] | null = null;
      let segmentReasoning = "";
      let segmentStats: ChatStats | undefined;
      let segmentBlocks: ChatTraceBlock[] = [];
      let seenChainLength = messagesToSend.length;
      let turnContent = "";
      let turnArtifacts: ChatArtifact[] = [];
      const extrasByIndex = new Map<
        number,
        Pick<ChatMessage, "reasoning" | "stats" | "trace_blocks" | "artifacts">
      >();

      const decorate = (raw: ChatMessage[]): ChatMessage[] => {
        const offset =
          raw[0]?.role === "system" && messagesToSend[0]?.role !== "system"
            ? 1
            : 0;
        return raw.map((m, i) => {
          const prior = i >= offset ? messagesToSend[i - offset] : undefined;
          const extras = extrasByIndex.get(i);
          const reasoning = extras?.reasoning ?? prior?.reasoning;
          const stats = extras?.stats ?? prior?.stats;
          const traceBlocks = extras?.trace_blocks ?? prior?.trace_blocks;
          const artifacts = extras?.artifacts ?? prior?.artifacts;
          return reasoning || stats || traceBlocks || artifacts
            ? { ...m, reasoning, stats, trace_blocks: traceBlocks, artifacts }
            : m;
        });
      };

      const attachArtifactsToLatestAssistant = () => {
        if (turnArtifacts.length === 0) return;
        let assistantIndex = -1;
        for (let i = chain.length - 1; i >= 0; i--) {
          if (chain[i].role === "assistant") {
            assistantIndex = i;
            break;
          }
        }
        if (assistantIndex < 0) return;
        const turnIds = new Set(turnArtifacts.map((artifact) => artifact.id));
        chain = chain.map((msg, index) => {
          const kept = msg.artifacts?.filter(
            (artifact) => !turnIds.has(artifact.id),
          );
          const artifacts =
            index === assistantIndex
              ? mergeChatArtifacts(kept, turnArtifacts)
              : kept;
          return {
            ...msg,
            artifacts: artifacts?.length ? artifacts : undefined,
          };
        });
        const extras = extrasByIndex.get(assistantIndex);
        extrasByIndex.set(assistantIndex, {
          ...extras,
          artifacts: mergeChatArtifacts(extras?.artifacts, turnArtifacts),
        });
      };

      const owns = () => abortRef.current === controller;
      const message = resume ? null : last;

      await streamChatCompletion(
        url,
        headers,
        {
          onConversation: (id) => {
            if (!owns()) return;
            onConversation(id);
          },
          onNotice: (next) => {
            if (!owns()) return;
            setNotice(next);
          },
          onContentDelta: (delta) => {
            if (!owns()) return;
            turnContent += delta;
            setStreaming((s) => (s ? { ...s, content: s.content + delta } : s));
          },
          onReasoningDelta: (delta) => {
            if (!owns()) return;
            segmentReasoning += delta;
            setStreaming((s) =>
              s ? { ...s, reasoning: s.reasoning + delta } : s,
            );
          },
          onTraceChunk: (chunk) => {
            if (!owns()) return;
            segmentBlocks = applyTraceChunk(segmentBlocks, chunk);
            setStreaming((s) => (s ? { ...s, blocks: segmentBlocks } : s));
          },
          onChain: (fullChain) => {
            if (!owns()) return;
            for (let i = fullChain.length - 1; i >= seenChainLength; i--) {
              if (fullChain[i].role !== "assistant") continue;
              if (segmentReasoning || segmentStats || segmentBlocks.length) {
                extrasByIndex.set(i, {
                  reasoning: segmentReasoning || undefined,
                  stats: segmentStats,
                  trace_blocks: segmentBlocks.length
                    ? segmentBlocks
                    : undefined,
                });
              }
              segmentReasoning = "";
              segmentStats = undefined;
              segmentBlocks = [];
              break;
            }
            seenChainLength = fullChain.length;
            chain = decorate(fullChain);
            attachArtifactsToLatestAssistant();
            const decorated = chain;
            setStreaming((s) =>
              s
                ? {
                    ...s,
                    chain: decorated,
                    content: "",
                    reasoning: segmentReasoning,
                    blocks: segmentBlocks,
                    stats: segmentStats,
                  }
                : s,
            );
          },
          onStats: (s) => {
            if (!owns()) return;
            segmentStats = s;
            setStreaming((cur) => (cur ? { ...cur, stats: s } : cur));
          },
          onArtifact: (artifact) => {
            if (!owns()) return;
            turnArtifacts = mergeChatArtifacts(turnArtifacts, [artifact]);
            onArtifact(artifact);
            attachArtifactsToLatestAssistant();
            setStreaming((s) => (s ? { ...s, chain } : s));
          },
          onApprovalRequired: (toolCalls) => {
            approvals = toolCalls;
          },
          onError: (message) => {
            if (!owns()) return;
            hadError = true;
            setError(message);
          },
          onDone: () => {
            if (!owns()) return;
            abortRef.current = null;
            loadingRef.current = false;
            setIsLoading(false);
            setStreaming(null);
            if (chain.length === 0) return;
            let committed = chain;
            if (turnArtifacts.length > 0) {
              const turnIds = new Set(
                turnArtifacts.map((artifact) => artifact.id),
              );
              let assistantIndex = -1;
              for (let i = committed.length - 1; i >= 0; i--) {
                if (committed[i].role === "assistant") {
                  assistantIndex = i;
                  break;
                }
              }
              if (assistantIndex >= 0) {
                committed = committed.map((msg, index) => {
                  const kept = msg.artifacts?.filter(
                    (artifact) => !turnIds.has(artifact.id),
                  );
                  const artifacts =
                    index === assistantIndex
                      ? mergeChatArtifacts(kept, turnArtifacts)
                      : kept;
                  return {
                    ...msg,
                    artifacts: artifacts?.length ? artifacts : undefined,
                  };
                });
              }
            }
            const lastMsg = committed[committed.length - 1];
            const paused = !hadError && !!approvals?.length;
            if (paused && lastMsg?.role !== "assistant") {
              setPausedTurn({
                content: turnContent,
                reasoning: segmentReasoning,
                blocks: segmentBlocks,
                stats: segmentStats,
              });
            } else {
              setPausedTurn(null);
            }
            onDone({ chain: committed, approvals, hadError });
          },
          defaultErrorMessage: t("error"),
        },
        controller.signal,
        {
          conversationId,
          message,
          attachmentIds,
          ...(supportsThinking ? { enableThinking: !!thinkingEnabled } : {}),
          toolDecisions: resume?.toolDecisions,
          agent: agentType ?? "react",
          mode: permissionMode ?? "readonly",
          model: chatModel ?? undefined,
        },
      );
    },
    [
      agentType,
      chatModel,
      onArtifact,
      onConversation,
      permissionMode,
      supportsThinking,
      t,
      thinkingEnabled,
    ],
  );

  const stopStream = useCallback(() => {
    abortRef.current?.abort();
    loadingRef.current = false;
    setIsLoading(false);
    setStreaming(null);
  }, []);

  const cancelStream = useCallback(() => {
    const controller = abortRef.current;
    abortRef.current = null;
    controller?.abort();
    loadingRef.current = false;
    setIsLoading(false);
    setStreaming(null);
    setPausedTurn(null);
    setError(null);
    setNotice(null);
  }, []);

  return {
    streaming,
    setStreaming,
    pausedTurn,
    setPausedTurn,
    isLoading,
    error,
    setError,
    notice,
    setNotice,
    abortRef,
    loadingRef,
    submitTurn,
    stopStream,
    cancelStream,
  };
}
