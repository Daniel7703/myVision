import type { ChatArtifact } from "@/types/artifact";
import { GenAIRole } from "@/types/frigateConfig";

export type ToolCallFunction = {
  name: string;
  arguments: string;
};

export type WireToolCall = {
  id: string;
  type?: string;
  function: ToolCallFunction;
};

export type ChatAttachmentKind = "image" | "video";

export type ChatAttachmentPart = {
  type: "attachment";
  attachment_id: string;
  kind: ChatAttachmentKind;
  name: string;
  media_type?: string;
  size_bytes?: number;
};

export type ChatAttachment = {
  id: string;
  kind: ChatAttachmentKind;
  name: string;
  media_type: string;
  size_bytes: number;
  status: "pending" | "bound" | "failed";
  preview?: {
    width?: number;
    height?: number;
    duration?: number;
    analysis_file?: string;
    thumbnail_file?: string;
  } | null;
  url?: string;
  conversation_id?: string | null;
  message_id?: string | null;
  created_at?: string | null;
  expires_at?: string | null;
};

export type PendingChatAttachment = {
  localId: string;
  file: File;
  kind: ChatAttachmentKind;
  name: string;
  mediaType: string;
  sizeBytes: number;
  previewUrl: string;
  status: "uploading" | "ready" | "failed";
  progress: number;
  uploaded?: ChatAttachment;
  error?: string;
};

export type ChatMessage = {
  role: "system" | "user" | "assistant" | "tool";
  content: unknown;
  tool_call_id?: string;
  name?: string;
  tool_calls?: WireToolCall[];
  reasoning?: string;
  stats?: ChatStats;
  /** The agent's work for this message. Client-only: never sent back. */
  trace_blocks?: ChatTraceBlock[];
  /** Artifacts created during this message's turn. Client-only. */
  artifacts?: ChatArtifact[];
};

export type ToolCall = {
  id?: string;
  name: string;
  arguments?: Record<string, unknown>;
  response?: string;
};

export type ToolDecision = "approve" | "reject";

/** A state-changing tool call the backend paused on, awaiting the user. */
export type PendingToolCall = {
  id: string;
  name: string;
  arguments: Record<string, unknown>;
};

/** One block of the agent's work, as stored with the conversation. */
export type ChatTraceBlock = {
  id: string;
  message_id?: string | null;
  /** Only stored blocks carry a position; streamed blocks do not. */
  seq?: number;
  kind:
    | "plan"
    | "step"
    | "thought"
    | "tool"
    | "observation"
    | "memory"
    | "skill"
    | "verify"
    | "error";
  parent_id?: string | null;
  title?: string | null;
  status: "running" | "complete" | "failed";
  started_at?: string | null;
  ended_at?: string | null;
  content?: string | null;
  meta?: Record<string, unknown> | null;
};

/** A block with its children attached, ready to render as a tree. */
export type ChatTraceBlockNode = ChatTraceBlock & {
  children: ChatTraceBlockNode[];
};

/** A write tool call the backend stored while it waited for a decision. */
export type ChatPendingApproval = {
  id: string;
  run_id: string;
  call_id: string;
  tool_name: string;
  arguments?: Record<string, unknown> | null;
  status: "pending" | "approved" | "rejected" | "failed";
  created_at?: string | null;
  decided_at?: string | null;
};

/** A message as the server stored it, with its place in the transcript. */
export type StoredChatMessage = ChatMessage & {
  id: string;
  seq: number;
  created_at?: string | null;
};

export type ChatConversation = {
  id: string;
  title?: string | null;
  frozen_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
};

export type ChatConversationResponse = {
  conversation: ChatConversation;
  messages: StoredChatMessage[];
  trace_blocks: ChatTraceBlock[];
  pending_approvals: ChatPendingApproval[];
  artifacts?: ChatArtifact[];
};

export type StartingRequest = {
  label: string;
  prompt: string;
};

export type ChatStats = {
  promptTokens?: number;
  completionTokens?: number;
  completionDurationMs?: number;
  tokensPerSecond?: number;
};

export type ShowStatsMode = "while_generating" | "always";

// Capability flags a provider can report for a model it has not loaded.
// Keyed by model name (and alias) in GenAIProviderInfo.model_capabilities.
export type GenAIModelCapabilities = {
  supports_vision?: boolean;
  supports_embeddings?: boolean;
  supports_transcription?: boolean;
};

export type GenAIProviderInfo = {
  models: string[];
  default_model: string;
  roles: string[];
  supports_toggleable_thinking: boolean;
  supports_embeddings: boolean;
  supports_transcription: boolean;
  // Per-model capabilities, when the provider can report them without loading
  // the model. The top-level flags above describe the configured model only.
  model_capabilities?: Record<string, GenAIModelCapabilities>;
};

export type GenAIModelsResponse = Record<string, GenAIProviderInfo>;

export type GenAIRoleInfo = {
  name: string;
  model: string;
  context_size: number;
};

export type GenAIRolesResponse = Partial<Record<GenAIRole, GenAIRoleInfo>>;

/** Which prebuilt agent answers a request. */
export type ChatAgentType = "react" | "deep";

/** What a request may do: read-only tools, or write tools as well. */
export type ChatPermissionMode = "readonly" | "full";

/** The write tools this user always allows, as the server holds them. */
export type AlwaysAllowResponse = {
  tools: string[];
};

/** Something the server wants the user to know, without failing the turn. */
export type ChatNotice = {
  code: string;
  message: string;
};
