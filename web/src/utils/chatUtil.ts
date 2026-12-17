import type {
  ChatArtifact,
  ChatArtifactKind,
  ChatArtifactPreview,
  ChatArtifactPreviewBlock,
  ChatArtifactPreviewSheet,
  ChatArtifactStatus,
  ChatArtifactStreamChunk,
} from "@/types/artifact";
import type {
  ChatAgentType,
  ChatAttachmentPart,
  ChatConversationResponse,
  ChatMessage,
  ChatNotice,
  ChatPermissionMode,
  ChatStats,
  ChatTraceBlock,
  ChatTraceBlockNode,
  PendingToolCall,
  ToolCall,
  ToolDecision,
} from "@/types/chat";

export type StreamChatCallbacks = {
  /** Streamed delta of the assistant's final answer text. */
  onContentDelta: (delta: string) => void;
  /** Streamed delta of the assistant's reasoning trace. */
  onReasoningDelta: (delta: string) => void;
  /** The full conversation chain so far (system message, history, this turn's
   * tool-call turns, tool results, and — on the final emission — the final
   * assistant message). */
  onChain: (chain: ChatMessage[]) => void;
  /** Token/timing stats for the turn. */
  onStats: (stats: ChatStats) => void;
  /** The backend paused before running state-changing tools; the chain
   * emitted just before this ends with the assistant message requesting
   * them. Send the conversation id with `toolDecisions` to continue. */
  onApprovalRequired?: (toolCalls: PendingToolCall[]) => void;
  /** The conversation the server created or continued for this request. */
  onConversation?: (conversationId: string) => void;
  /** The server has something to tell the user that does not fail the turn. */
  onNotice?: (notice: ChatNotice) => void;
  /** A block of the agent's work started, grew or finished. */
  onTraceChunk?: (chunk: TraceStreamChunk) => void;
  /** An artifact was created during the turn. */
  onArtifact?: (artifact: ChatArtifact) => void;
  /** Called when the stream sends an error or fetch fails. */
  onError: (message: string) => void;
  /** Called when the stream finishes (success or error). */
  onDone: () => void;
  /** Message used when fetch throws and no server error is available. */
  defaultErrorMessage?: string;
};

type StatsChunk = {
  type: "stats";
  prompt_tokens?: number;
  completion_tokens?: number;
  completion_duration_ms?: number;
  tokens_per_second?: number;
};

/**
 * The three chunk types that carry the agent's blocks. The payloads stay
 * `unknown` so a malformed or future shape can be parsed defensively instead
 * of breaking the stream.
 */
export type TraceStreamChunk =
  | { type: "trace"; block: unknown }
  | { type: "trace_delta"; block_id: unknown; delta: unknown }
  | { type: "trace_end"; block: unknown };

type StreamChunk =
  | { type: "error"; error: string }
  | { type: "conversation"; conversation_id: string }
  | { type: "messages"; messages: ChatMessage[] }
  | { type: "approval_required"; tool_calls: PendingToolCall[] }
  | { type: "notice"; code: string; message: string }
  | { type: "content"; delta: string }
  | { type: "reasoning"; delta: string }
  | TraceStreamChunk
  | ChatArtifactStreamChunk
  | StatsChunk;

/**
 * POST to chat/completion with stream: true, parse NDJSON stream, and invoke
 * callbacks so the caller can update UI (e.g. React state).
 */
export type StreamChatOptions = {
  /** The conversation to continue. Omit it to start a new conversation. */
  conversationId?: string | null;
  /** The new message to append. Omit it when resuming a paused conversation. */
  message?: ChatMessage | null;
  enableThinking?: boolean;
  /** Decisions for tool calls that paused for approval, keyed by call id. */
  toolDecisions?: Record<string, ToolDecision>;
  /** Which agent answers this request. Omit it to use the configured agent. */
  agent?: ChatAgentType;
  /** What this request may do. Omit it to use the configured mode. */
  mode?: ChatPermissionMode;
  /** Model for this request. Omit it to use the configured chat model. */
  model?: string;
  /** Uploaded attachment ids to bind to the new user message. */
  attachmentIds?: string[];
};

/** Drop the client-only fields the backend does not accept. */
const toWireMessage = ({
  reasoning: _reasoning,
  stats: _stats,
  trace_blocks: _traceBlocks,
  artifacts: _artifacts,
  ...rest
}: ChatMessage): ChatMessage => rest;

export async function streamChatCompletion(
  url: string,
  headers: Record<string, string>,
  callbacks: StreamChatCallbacks,
  signal?: AbortSignal,
  options: StreamChatOptions = {},
): Promise<void> {
  const {
    onContentDelta,
    onReasoningDelta,
    onChain,
    onStats,
    onApprovalRequired,
    onConversation,
    onNotice,
    onTraceChunk,
    onArtifact,
    onError,
    onDone,
    defaultErrorMessage = "Something went wrong. Please try again.",
  } = callbacks;

  try {
    const body: Record<string, unknown> = {
      stream: true,
    };
    if (options.conversationId) {
      body.conversation_id = options.conversationId;
    }
    if (options.message) {
      body.message = toWireMessage(options.message);
    }
    if (options.attachmentIds?.length) {
      body.attachment_ids = options.attachmentIds;
    }
    if (options.enableThinking !== undefined) {
      body.enable_thinking = options.enableThinking;
    }
    if (options.toolDecisions && Object.keys(options.toolDecisions).length) {
      body.tool_decisions = options.toolDecisions;
    }
    if (options.agent) {
      body.agent = options.agent;
    }
    if (options.mode) {
      body.mode = options.mode;
    }
    if (options.model) {
      body.model = options.model;
    }
    const res = await fetch(url, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
      signal,
    });

    if (!res.ok) {
      const errBody = await res.json().catch(() => ({}));
      const message = (errBody as { error?: string }).error ?? res.statusText;
      onError(message);
      onDone();
      return;
    }

    const reader = res.body?.getReader();
    const decoder = new TextDecoder();
    if (!reader) {
      onError("No response body");
      onDone();
      return;
    }

    let buffer = "";
    let hadStreamError = false;

    const applyChunk = (data: StreamChunk) => {
      if (data.type === "error") {
        onError(data.error);
        return "break";
      }
      if (data.type === "messages") {
        onChain(data.messages ?? []);
        return "continue";
      }
      if (data.type === "conversation") {
        onConversation?.(data.conversation_id);
        return "continue";
      }
      if (data.type === "approval_required") {
        onApprovalRequired?.(data.tool_calls ?? []);
        return "continue";
      }
      if (data.type === "notice") {
        onNotice?.({ code: data.code, message: data.message });
        return "continue";
      }
      if (data.type === "content" && data.delta !== undefined) {
        onContentDelta(data.delta);
        return "continue";
      }
      if (data.type === "reasoning" && data.delta !== undefined) {
        onReasoningDelta(data.delta);
        return "continue";
      }
      if (data.type === "stats") {
        onStats({
          promptTokens: data.prompt_tokens,
          completionTokens: data.completion_tokens,
          completionDurationMs: data.completion_duration_ms,
          tokensPerSecond: data.tokens_per_second,
        });
        return "continue";
      }
      if (data.type === "artifact") {
        const artifact = normalizeChatArtifact(data.artifact);
        if (artifact) onArtifact?.(artifact);
        return "continue";
      }
      if (
        data.type === "trace" ||
        data.type === "trace_delta" ||
        data.type === "trace_end"
      ) {
        onTraceChunk?.(data);
        return "continue";
      }
      // Unknown chunk types are ignored so a newer server cannot break
      // rendering on an older client.
      return "continue";
    };

    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        try {
          const data = JSON.parse(trimmed) as StreamChunk;
          if (applyChunk(data) === "break") {
            hadStreamError = true;
            break;
          }
        } catch {
          // skip malformed JSON lines
        }
      }
      if (hadStreamError) break;
    }

    // Flush remaining buffer
    if (!hadStreamError && buffer.trim()) {
      try {
        const data = JSON.parse(buffer.trim()) as StreamChunk;
        applyChunk(data);
      } catch {
        // ignore final malformed chunk
      }
    }
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      // User stopped generation — not an error
    } else {
      onError(defaultErrorMessage);
    }
  } finally {
    onDone();
  }
}

/**
 * Rebuild the client view of a stored conversation: the transcript with the
 * reasoning of every turn restored from its stored thought blocks, plus the
 * write tool calls that are still waiting for a decision.
 */
export function restoreConversation(data: ChatConversationResponse): {
  messages: ChatMessage[];
  pendingApprovals: PendingToolCall[];
  artifacts: ChatArtifact[];
} {
  const reasoningByMessage = new Map<string, string>();
  const blocksByMessage = new Map<string, ChatTraceBlock[]>();
  const orphans: ChatTraceBlock[] = [];
  const storedMessages = data.messages ?? [];
  const storedMessageIds = new Set(storedMessages.map((message) => message.id));
  const artifactsById = new Map<string, ChatArtifact>();
  const artifactsByMessage = new Map<string, ChatArtifact[]>();
  const orphanArtifacts: ChatArtifact[] = [];

  for (const raw of data.artifacts ?? []) {
    const artifact = normalizeChatArtifact(raw);
    if (!artifact || artifactsById.has(artifact.id)) continue;

    artifactsById.set(artifact.id, artifact);

    if (!artifact.message_id || !storedMessageIds.has(artifact.message_id)) {
      orphanArtifacts.push(artifact);
      continue;
    }

    const stored = artifactsByMessage.get(artifact.message_id) ?? [];
    stored.push(artifact);
    artifactsByMessage.set(artifact.message_id, stored);
  }

  for (const block of data.trace_blocks ?? []) {
    const normalized = normalizeTraceBlock(block);
    if (!normalized) continue;

    if (!normalized.message_id) {
      orphans.push(normalized);
      continue;
    }

    const stored = blocksByMessage.get(normalized.message_id) ?? [];
    stored.push(normalized);
    blocksByMessage.set(normalized.message_id, stored);

    if (normalized.kind === "thought" && normalized.content) {
      reasoningByMessage.set(
        normalized.message_id,
        (reasoningByMessage.get(normalized.message_id) ?? "") +
          normalized.content,
      );
    }
  }

  const messages = storedMessages.map((stored) => {
    const { id: _id, seq: _seq, created_at: _createdAt, ...message } = stored;
    const reasoning = reasoningByMessage.get(stored.id);
    const traceBlocks = blocksByMessage.get(stored.id);
    const artifacts = artifactsByMessage.get(stored.id);
    return {
      ...message,
      ...(reasoning ? { reasoning } : {}),
      ...(traceBlocks ? { trace_blocks: traceBlocks } : {}),
      ...(artifacts ? { artifacts } : {}),
    };
  });

  const lastAssistant = () => {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === "assistant") return i;
    }
    return messages.length - 1;
  };

  // Blocks and artifacts stored without a message (a run that failed or was
  // cut short) are shown with the last assistant turn so they are not lost.
  if (orphans.length) {
    const target = lastAssistant();
    if (target >= 0) {
      messages[target] = {
        ...messages[target],
        trace_blocks: [...(messages[target].trace_blocks ?? []), ...orphans],
      };
    }
  }

  if (orphanArtifacts.length) {
    const target = lastAssistant();
    if (target >= 0) {
      messages[target] = {
        ...messages[target],
        artifacts: [...(messages[target].artifacts ?? []), ...orphanArtifacts],
      };
    }
  }

  const pendingApprovals = (data.pending_approvals ?? []).map((approval) => ({
    id: approval.call_id,
    name: approval.tool_name,
    arguments: approval.arguments ?? {},
  }));

  return {
    messages,
    pendingApprovals,
    artifacts: [...artifactsById.values()],
  };
}

const TRACE_BLOCK_KINDS: string[] = [
  "plan",
  "step",
  "thought",
  "tool",
  "observation",
  "memory",
  "skill",
  "verify",
  "error",
];

/** Unknown kinds fall back to a plain thinking block so nothing is dropped. */
export function normalizeTraceKind(kind: unknown): ChatTraceBlock["kind"] {
  return typeof kind === "string" && TRACE_BLOCK_KINDS.includes(kind)
    ? (kind as ChatTraceBlock["kind"])
    : "thought";
}

export function normalizeTraceStatus(
  status: unknown,
): ChatTraceBlock["status"] {
  return status === "complete" || status === "failed" ? status : "running";
}

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;

const optionalString = (value: unknown): string | null =>
  typeof value === "string" ? value : null;

const ARTIFACT_KINDS: ChatArtifactKind[] = [
  "video",
  "image",
  "docx",
  "xlsx",
  "pdf",
  "markdown",
  "yaml",
  "json",
];

const ARTIFACT_STATUSES: ChatArtifactStatus[] = ["queued", "ready", "failed"];

const PREVIEW_BLOCK_TYPES: ChatArtifactPreviewBlock["type"][] = [
  "heading",
  "paragraph",
  "bullets",
  "table",
  "code",
];

const isArtifactKind = (value: unknown): value is ChatArtifactKind =>
  typeof value === "string" &&
  ARTIFACT_KINDS.includes(value as ChatArtifactKind);

const isArtifactStatus = (value: unknown): value is ChatArtifactStatus =>
  typeof value === "string" &&
  ARTIFACT_STATUSES.includes(value as ChatArtifactStatus);

const stringArray = (value: unknown): string[] | undefined => {
  if (!Array.isArray(value)) return undefined;
  return value.filter((item): item is string => typeof item === "string");
};

const stringRows = (value: unknown): string[][] | undefined => {
  if (!Array.isArray(value)) return undefined;
  const rows: string[][] = [];
  for (const row of value) {
    if (!Array.isArray(row)) continue;
    rows.push(row.filter((cell): cell is string => typeof cell === "string"));
  }
  return rows;
};

const normalizePreviewBlock = (
  raw: unknown,
): ChatArtifactPreviewBlock | null => {
  const record = asRecord(raw);
  if (!record) return null;

  const type = record.type;
  if (
    typeof type !== "string" ||
    !PREVIEW_BLOCK_TYPES.includes(type as ChatArtifactPreviewBlock["type"])
  ) {
    return null;
  }

  const block: ChatArtifactPreviewBlock = {
    type: type as ChatArtifactPreviewBlock["type"],
  };
  if (typeof record.text === "string") block.text = record.text;
  if (typeof record.level === "number" && Number.isFinite(record.level)) {
    block.level = record.level;
  }
  const items = stringArray(record.items);
  if (items) block.items = items;
  const columns = stringArray(record.columns);
  if (columns) block.columns = columns;
  const rows = stringRows(record.rows);
  if (rows) block.rows = rows;
  if (typeof record.language === "string") block.language = record.language;

  return block;
};

const normalizePreviewSheet = (
  raw: unknown,
): ChatArtifactPreviewSheet | null => {
  const record = asRecord(raw);
  if (!record) return null;

  const name = optionalString(record.name);
  if (!name) return null;

  return {
    name,
    columns: stringArray(record.columns) ?? [],
    rows: stringRows(record.rows) ?? [],
  };
};

const normalizeArtifactPreview = (raw: unknown): ChatArtifactPreview | null => {
  const record = asRecord(raw);
  if (!record) return null;

  const preview: ChatArtifactPreview = {};
  if (typeof record.format === "string") preview.format = record.format;
  if (typeof record.title === "string") preview.title = record.title;
  if (typeof record.text === "string") preview.text = record.text;
  if (record.truncated === true) preview.truncated = true;
  if (typeof record.export_id === "string")
    preview.export_id = record.export_id;

  if (Array.isArray(record.blocks)) {
    const blocks: ChatArtifactPreviewBlock[] = [];
    for (const block of record.blocks) {
      const normalized = normalizePreviewBlock(block);
      if (normalized) blocks.push(normalized);
    }
    if (blocks.length) preview.blocks = blocks;
  }

  if (Array.isArray(record.sheets)) {
    const sheets: ChatArtifactPreviewSheet[] = [];
    for (const sheet of record.sheets) {
      const normalized = normalizePreviewSheet(sheet);
      if (normalized) sheets.push(normalized);
    }
    if (sheets.length) preview.sheets = sheets;
  }

  return Object.keys(preview).length ? preview : null;
};

/**
 * Parse an artifact summary from a stream chunk or a stored conversation.
 * Unknown fields and malformed preview data are dropped.
 */
export function normalizeChatArtifact(raw: unknown): ChatArtifact | null {
  const record = asRecord(raw);
  if (!record) return null;

  const id = optionalString(record.id);
  const name = optionalString(record.name);
  const kind = record.kind;
  if (!id || !name || !isArtifactKind(kind)) return null;

  const artifact: ChatArtifact = {
    id,
    name,
    kind,
    status: isArtifactStatus(record.status) ? record.status : "failed",
  };

  const conversationId = optionalString(record.conversation_id);
  if (conversationId) artifact.conversation_id = conversationId;

  if (record.message_id === null || typeof record.message_id === "string") {
    artifact.message_id = record.message_id;
  }

  const mediaType = optionalString(record.media_type);
  if (mediaType) artifact.media_type = mediaType;

  if (
    typeof record.size_bytes === "number" &&
    Number.isFinite(record.size_bytes) &&
    record.size_bytes >= 0
  ) {
    artifact.size_bytes = record.size_bytes;
  }

  const createdAt = optionalString(record.created_at);
  if (createdAt) artifact.created_at = createdAt;

  const expiresAt = optionalString(record.expires_at);
  if (expiresAt) artifact.expires_at = expiresAt;

  const preview = normalizeArtifactPreview(record.preview);
  if (preview) artifact.preview = preview;

  return artifact;
}

/** Parse a block payload. Returns null when it has no usable id. */
export function normalizeTraceBlock(raw: unknown): ChatTraceBlock | null {
  const record = asRecord(raw);
  if (!record) return null;

  const id = record.id;
  if (typeof id !== "string" || !id) return null;

  const block: ChatTraceBlock = {
    id,
    message_id: optionalString(record.message_id),
    kind: normalizeTraceKind(record.kind),
    parent_id: optionalString(record.parent_id),
    title: optionalString(record.title),
    status: normalizeTraceStatus(record.status),
    started_at: optionalString(record.started_at),
    ended_at: optionalString(record.ended_at),
    content: optionalString(record.content) ?? "",
    meta: asRecord(record.meta),
  };

  if (typeof record.seq === "number") block.seq = record.seq;

  return block;
}

/**
 * Fold one block chunk into the blocks collected so far. Unknown or malformed
 * chunks return the same array, so the caller can skip a re-render.
 */
export function applyTraceChunk(
  blocks: ChatTraceBlock[],
  chunk: unknown,
): ChatTraceBlock[] {
  const record = asRecord(chunk);
  if (!record) return blocks;

  if (record.type === "trace" || record.type === "trace_end") {
    const block = normalizeTraceBlock(record.block);
    if (!block) return blocks;

    const index = blocks.findIndex((existing) => existing.id === block.id);
    if (index === -1) return [...blocks, block];

    // The closing payload carries the whole content, but keep what the deltas
    // already accumulated when it does not.
    const next = [...blocks];
    next[index] = {
      ...next[index],
      ...block,
      content: block.content || next[index].content || "",
    };
    return next;
  }

  if (record.type === "trace_delta") {
    const blockId = record.block_id;
    const delta = record.delta;
    if (typeof blockId !== "string" || typeof delta !== "string") {
      return blocks;
    }

    const index = blocks.findIndex((existing) => existing.id === blockId);
    if (index === -1) return blocks;

    const next = [...blocks];
    next[index] = {
      ...next[index],
      content: (next[index].content ?? "") + delta,
    };
    return next;
  }

  return blocks;
}

const createsCycle = (
  node: ChatTraceBlockNode,
  parent: ChatTraceBlockNode,
  nodes: Map<string, ChatTraceBlockNode>,
): boolean => {
  const seen = new Set<string>([node.id]);
  let current: ChatTraceBlockNode | undefined = parent;
  while (current) {
    if (seen.has(current.id)) return true;
    seen.add(current.id);
    current = current.parent_id ? nodes.get(current.parent_id) : undefined;
  }
  return false;
};

/**
 * Attach children to their parents. A block whose parent is missing, that
 * points at itself, or that would form a cycle becomes a root, so every block
 * stays reachable.
 */
export function buildTraceTree(blocks: ChatTraceBlock[]): ChatTraceBlockNode[] {
  const nodes = new Map<string, ChatTraceBlockNode>();
  for (const block of blocks) {
    if (nodes.has(block.id)) continue;
    nodes.set(block.id, { ...block, children: [] });
  }

  const roots: ChatTraceBlockNode[] = [];
  for (const node of nodes.values()) {
    const parent = node.parent_id ? nodes.get(node.parent_id) : undefined;
    if (!parent || parent === node || createsCycle(node, parent, nodes)) {
      roots.push(node);
      continue;
    }
    parent.children.push(node);
  }

  return roots;
}

/**
 * Drop plan blocks that carry nothing: no title, no content, no error and no
 * children. An agent without planning must not leave an empty plan behind.
 */
export function pruneEmptyBlocks(
  nodes: ChatTraceBlockNode[],
): ChatTraceBlockNode[] {
  const kept: ChatTraceBlockNode[] = [];

  for (const node of nodes) {
    const children = pruneEmptyBlocks(node.children);
    const hasError = typeof node.meta?.error === "string" && !!node.meta.error;
    const empty =
      node.kind === "plan" &&
      !node.title?.trim() &&
      !node.content?.trim() &&
      !hasError &&
      children.length === 0;

    if (empty) continue;

    kept.push({ ...node, children });
  }

  return kept;
}

/** Map each tool result message to its tool_call_id for response lookup. */
export function toolResponsesById(
  messages: ChatMessage[],
): Map<string, string> {
  const map = new Map<string, string>();
  for (const m of messages) {
    if (m.role === "tool" && typeof m.tool_call_id === "string") {
      map.set(
        m.tool_call_id,
        typeof m.content === "string" ? m.content : JSON.stringify(m.content),
      );
    }
  }
  return map;
}

/** Derive the display tool calls for one assistant message. */
export function toolCallsForMessage(
  message: ChatMessage,
  responses: Map<string, string>,
): ToolCall[] {
  if (!message.tool_calls?.length) return [];
  return message.tool_calls.map((tc) => {
    let args: Record<string, unknown> | undefined;
    const raw = tc.function?.arguments;
    if (typeof raw === "string") {
      try {
        args = JSON.parse(raw) as Record<string, unknown>;
      } catch {
        args = undefined;
      }
    }
    return {
      id: tc.id,
      name: tc.function?.name ?? "",
      arguments: args,
      response: responses.get(tc.id),
    };
  });
}

/** Human-readable tool name: "search_objects" -> "Search Objects". */
export function formatToolName(name: string): string {
  return name
    .replace(/_/g, " ")
    .split(" ")
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1).toLowerCase())
    .join(" ");
}

const hasStringId = (item: unknown): item is { id: string } =>
  !!item &&
  typeof item === "object" &&
  "id" in item &&
  typeof (item as { id: unknown }).id === "string";

/**
 * Collect event ids from tool responses that reference tracked objects:
 * search_objects returns a list of events while get_event_image and
 * get_event_video return a single event each.
 */
export function getEventIdsFromToolCalls(
  toolCalls: ToolCall[] | undefined,
): { id: string }[] {
  if (!toolCalls?.length) return [];
  const results: { id: string }[] = [];
  const seen = new Set<string>();
  const push = (item: unknown) => {
    if (hasStringId(item) && !seen.has(item.id)) {
      seen.add(item.id);
      results.push({ id: item.id });
    }
  };
  for (const tc of toolCalls) {
    if (!tc.response?.trim()) continue;
    if (
      tc.name !== "search_objects" &&
      tc.name !== "get_event_image" &&
      tc.name !== "get_event_video"
    ) {
      continue;
    }
    try {
      const parsed = JSON.parse(tc.response) as unknown;
      if (Array.isArray(parsed)) {
        parsed.forEach(push);
      } else {
        push(parsed);
      }
    } catch {
      // ignore parse errors
    }
  }
  return results;
}

const ATTACHED_EVENT_MARKER = /^\[attached_event:([A-Za-z0-9._-]+)\]\s*\n?/;

export function parseAttachedEvent(content: string): {
  eventId: string | null;
  body: string;
} {
  if (!content) return { eventId: null, body: content };
  const match = content.match(ATTACHED_EVENT_MARKER);
  if (!match) return { eventId: null, body: content };
  const body = content.slice(match[0].length).replace(/^\n+/, "");
  return { eventId: match[1], body };
}

export function prependAttachment(body: string, eventId: string): string {
  return `[attached_event:${eventId}]\n\n${body}`;
}

export type FindSimilarObjectsResult = {
  anchor: { id: string } | null;
  results: { id: string; score?: number }[];
};

/**
 * Parse find_similar_objects tool call response(s) into anchor + ranked results.
 * Returns null if no find_similar_objects call is present so the caller can
 * decide whether to render.
 */
export function getFindSimilarObjectsFromToolCalls(
  toolCalls: ToolCall[] | undefined,
): FindSimilarObjectsResult | null {
  if (!toolCalls?.length) return null;
  for (const tc of toolCalls) {
    if (tc.name !== "find_similar_objects" || !tc.response?.trim()) continue;
    try {
      const parsed = JSON.parse(tc.response) as {
        anchor?: { id?: unknown };
        results?: unknown;
      };
      const anchorId =
        parsed.anchor && typeof parsed.anchor.id === "string"
          ? parsed.anchor.id
          : null;
      const anchor = anchorId ? { id: anchorId } : null;
      const results: { id: string; score?: number }[] = [];
      if (Array.isArray(parsed.results)) {
        for (const item of parsed.results) {
          if (
            item &&
            typeof item === "object" &&
            "id" in item &&
            typeof (item as { id: unknown }).id === "string"
          ) {
            const entry: { id: string; score?: number } = {
              id: (item as { id: string }).id,
            };
            const rawScore = (item as { score?: unknown }).score;
            if (typeof rawScore === "number") entry.score = rawScore;
            results.push(entry);
          }
        }
      }
      return { anchor, results };
    } catch {
      // ignore parse errors
    }
  }
  return null;
}

export function parseChatContent(content: unknown): {
  text: string;
  attachments: ChatAttachmentPart[];
} {
  if (typeof content === "string") {
    return { text: content, attachments: [] };
  }
  if (!Array.isArray(content)) {
    return { text: "", attachments: [] };
  }
  const textParts: string[] = [];
  const attachments: ChatAttachmentPart[] = [];
  for (const part of content) {
    if (!part || typeof part !== "object") continue;
    const record = part as Record<string, unknown>;
    if (record.type === "text" && typeof record.text === "string") {
      textParts.push(record.text);
    } else if (
      record.type === "attachment" &&
      typeof record.attachment_id === "string" &&
      (record.kind === "image" || record.kind === "video") &&
      typeof record.name === "string"
    ) {
      attachments.push({
        type: "attachment",
        attachment_id: record.attachment_id,
        kind: record.kind,
        name: record.name,
        media_type:
          typeof record.media_type === "string" ? record.media_type : undefined,
        size_bytes:
          typeof record.size_bytes === "number" ? record.size_bytes : undefined,
      });
    }
  }
  return { text: textParts.join("\n"), attachments };
}

export function hasMessageContent(content: unknown): boolean {
  const parsed = parseChatContent(content);
  return parsed.text.trim().length > 0 || parsed.attachments.length > 0;
}

export function updateUserMessageText(
  content: unknown,
  newText: string,
): unknown {
  if (!Array.isArray(content)) return newText;
  const preserved = content.filter((part) => {
    if (!part || typeof part !== "object") return false;
    return (part as Record<string, unknown>).type !== "text";
  });
  if (preserved.length === 0) return newText;
  return [{ type: "text", text: newText }, ...preserved];
}
