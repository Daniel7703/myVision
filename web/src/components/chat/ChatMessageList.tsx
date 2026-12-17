import { useTranslation } from "react-i18next";
import { LuCircleAlert } from "react-icons/lu";
import { MessageBubble } from "@/components/chat/ChatMessage";
import { ReasoningBubble } from "@/components/chat/ReasoningBubble";
import { ToolCallsGroup } from "@/components/chat/ToolCallsGroup";
import { ToolApprovalCard } from "@/components/chat/ToolApprovalCard";
import { ChatEventThumbnailsRow } from "@/components/chat/ChatEventThumbnailsRow";
import { ChatArtifactChips } from "@/components/chat/ChatArtifactChips";
import type {
  ChatMessage,
  ChatNotice,
  PendingToolCall,
  ShowStatsMode,
  ToolDecision,
} from "@/types/chat";
import type { PausedTurn, StreamingTurn } from "@/hooks/use-chat-stream";
import {
  getEventIdsFromToolCalls,
  getFindSimilarObjectsFromToolCalls,
  hasMessageContent,
  toolCallsForMessage,
  toolResponsesById,
} from "@/utils/chatUtil";
import { hasChatText } from "@/utils/chatStream";

type ChatMessageListProps = {
  messages: ChatMessage[];
  streaming: StreamingTurn | null;
  pausedTurn: PausedTurn | null;
  pendingApprovals: PendingToolCall[] | null;
  approvalDecisions: Record<string, ToolDecision>;
  error: string | null;
  notice: ChatNotice | null;
  isLoading: boolean;
  showStats: ShowStatsMode | null | undefined;
  blockOpenState: Record<string, boolean>;
  onBlockOpenChange: (blockId: string, open: boolean) => void;
  onEditSubmit: (messageIndex: number, newContent: string) => void;
  onApprove: (id: string) => void;
  onAlwaysAllow: (id: string, name: string) => void;
  onReject: (id: string) => void;
  onAttach: (eventId: string | null) => void;
  approvalFocusRef: React.RefObject<HTMLDivElement | null>;
};

export function ChatMessageList({
  messages,
  streaming,
  pausedTurn,
  pendingApprovals,
  approvalDecisions,
  error,
  notice,
  isLoading,
  showStats,
  blockOpenState,
  onBlockOpenChange,
  onEditSubmit,
  onApprove,
  onAlwaysAllow,
  onReject,
  onAttach,
  approvalFocusRef,
}: ChatMessageListProps) {
  const { t } = useTranslation(["views/chat"]);

  const renderList =
    streaming && streaming.chain.length ? streaming.chain : messages;
  const responses = toolResponsesById(renderList);
  const renderTail = renderList[renderList.length - 1];
  const finalShown =
    renderTail?.role === "assistant" && hasChatText(renderTail.content);

  const renderMessage = (msg: ChatMessage, i: number) => {
    if (msg.role === "system" || msg.role === "tool") return null;

    if (msg.role === "user") {
      if (!hasMessageContent(msg.content)) return null;
      return (
        <div key={i} className="flex flex-col gap-2">
          <MessageBubble
            role="user"
            content={msg.content}
            messageIndex={i}
            onEditSubmit={isLoading ? undefined : onEditSubmit}
            isComplete
            showStats={showStats ?? undefined}
          />
        </div>
      );
    }

    const calls = toolCallsForMessage(msg, responses);
    const contentText = hasChatText(msg.content) ? msg.content : "";
    const similar = getFindSimilarObjectsFromToolCalls(calls);
    const events = similar ? [] : getEventIdsFromToolCalls(calls);

    return (
      <div key={i} className="flex flex-col gap-2">
        {(msg.trace_blocks?.length ?? 0) > 0 || hasChatText(msg.reasoning) ? (
          <ReasoningBubble
            reasoning={msg.reasoning ?? ""}
            answerStarted
            blocks={msg.trace_blocks}
            openState={blockOpenState}
            onOpenStateChange={onBlockOpenChange}
          />
        ) : null}
        {calls.length > 0 && <ToolCallsGroup toolCalls={calls} />}
        {contentText && (
          <MessageBubble
            role="assistant"
            content={contentText}
            messageIndex={i}
            isComplete
            stats={msg.stats}
            showStats={showStats ?? undefined}
          />
        )}
        {msg.artifacts?.length ? (
          <ChatArtifactChips artifacts={msg.artifacts} />
        ) : null}
        {similar ? (
          <ChatEventThumbnailsRow
            events={similar.results}
            anchor={similar.anchor}
            onAttach={onAttach}
          />
        ) : (
          <ChatEventThumbnailsRow events={events} onAttach={onAttach} />
        )}
      </div>
    );
  };

  const processingDots = (
    <div className="flex items-center gap-2 self-start rounded-2xl bg-muted px-5 py-4">
      <span className="size-2.5 animate-bounce rounded-full bg-muted-foreground/60 [animation-delay:-0.32s]" />
      <span className="size-2.5 animate-bounce rounded-full bg-muted-foreground/60 [animation-delay:-0.16s]" />
      <span className="size-2.5 animate-bounce rounded-full bg-muted-foreground/60" />
    </div>
  );

  return (
    <div className="flex w-full flex-1 flex-col gap-3 pb-3">
      {renderList.map((msg, i) => renderMessage(msg, i))}
      {(pausedTurn || pendingApprovals) && (
        <div ref={approvalFocusRef} className="flex flex-col gap-2">
          {pausedTurn && !streaming && (
            <>
              {(pausedTurn.blocks.length > 0 ||
                hasChatText(pausedTurn.reasoning)) && (
                <ReasoningBubble
                  reasoning={pausedTurn.reasoning}
                  answerStarted={!!pausedTurn.content}
                  blocks={pausedTurn.blocks}
                  openState={blockOpenState}
                  onOpenStateChange={onBlockOpenChange}
                />
              )}
              {pausedTurn.content && (
                <MessageBubble
                  role="assistant"
                  content={pausedTurn.content}
                  messageIndex={-1}
                  isComplete
                  stats={pausedTurn.stats}
                  showStats={showStats ?? undefined}
                />
              )}
            </>
          )}
          {pendingApprovals &&
            !streaming &&
            pendingApprovals.map((tc) => (
              <ToolApprovalCard
                key={tc.id}
                toolCall={tc}
                decision={approvalDecisions[tc.id]}
                onApprove={onApprove}
                onAlwaysAllow={onAlwaysAllow}
                onReject={onReject}
              />
            ))}
        </div>
      )}
      {streaming &&
        !finalShown &&
        (streaming.content || streaming.reasoning || streaming.blocks.length ? (
          <div className="flex flex-col gap-2">
            {(streaming.blocks.length > 0 ||
              hasChatText(streaming.reasoning)) && (
              <ReasoningBubble
                reasoning={streaming.reasoning}
                answerStarted={!!streaming.content}
                blocks={streaming.blocks}
                openState={blockOpenState}
                onOpenStateChange={onBlockOpenChange}
              />
            )}
            {streaming.content && (
              <MessageBubble
                role="assistant"
                content={streaming.content}
                messageIndex={-1}
                isComplete={false}
                stats={streaming.stats}
                showStats={showStats ?? undefined}
              />
            )}
          </div>
        ) : (
          processingDots
        ))}
      {error && (
        <p
          className="flex items-center gap-1.5 self-start text-sm text-destructive"
          role="alert"
        >
          <LuCircleAlert className="size-3.5 shrink-0" />
          {error}
        </p>
      )}
      {notice && (
        <p
          className="flex items-center gap-1.5 self-start text-sm text-muted-foreground"
          role="status"
        >
          <LuCircleAlert className="size-3.5 shrink-0" />
          {notice.code === "harness_unavailable"
            ? t("notice.harness_unavailable")
            : notice.message}
        </p>
      )}
    </div>
  );
}
