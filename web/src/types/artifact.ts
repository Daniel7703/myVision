/** A result produced during a chat, such as a report or an exported video. */
export type ChatArtifactKind =
  "video" | "image" | "docx" | "xlsx" | "pdf" | "markdown" | "yaml" | "json";

/** Whether an artifact can be opened yet. */
export type ChatArtifactStatus = "queued" | "ready" | "failed";

/** One content section in a rendered document preview. */
export type ChatArtifactPreviewBlock = {
  type: "heading" | "paragraph" | "bullets" | "table" | "code";
  text?: string;
  level?: number;
  items?: string[];
  columns?: string[];
  rows?: string[][];
  language?: string;
};

/** One worksheet in a spreadsheet preview. */
export type ChatArtifactPreviewSheet = {
  name: string;
  columns: string[];
  rows: string[][];
};

/**
 * One before/after row of a camera configuration patch.
 */
export type ChatArtifactConfigPatchChange = {
  path: string;
  before: unknown;
  after: unknown;
  reason?: string;
};

/** A camera tuning patch stored as a YAML artifact. */
export type ChatArtifactConfigPatchPreview = ChatArtifactPreview & {
  category: "config_patch";
  camera: string;
  rationale?: string;
  changes: ChatArtifactConfigPatchChange[];
  baseline?: Record<string, unknown>;
  observations?: Record<string, unknown>;
  requires_restart?: boolean;
  restart_fields?: string[];
  status?: string;
  applied_at?: string | null;
  backup_path?: string | null;
};

/**
 * Structured preview stored with an artifact. Rich documents carry blocks or
 * sheets, text files carry `text`, export videos carry their export id, and
 * event clips carry their source, event id, and camera.
 */
export type ChatArtifactPreview = {
  format?: string;
  title?: string;
  text?: string;
  truncated?: boolean;
  blocks?: ChatArtifactPreviewBlock[];
  sheets?: ChatArtifactPreviewSheet[];
  source?: "event_clip" | string;
  event_id?: string;
  export_id?: string;
  category?: string;
  camera?: string;
  rationale?: string;
  changes?: ChatArtifactConfigPatchChange[];
  baseline?: Record<string, unknown>;
  observations?: Record<string, unknown>;
  requires_restart?: boolean;
  restart_fields?: string[];
  status?: string;
  applied_at?: string | null;
  backup_path?: string | null;
};

/**
 * A chat artifact summary. Streamed artifacts carry only the identifying
 * fields; the conversation detail endpoint fills in the rest.
 */
export type ChatArtifact = {
  id: string;
  name: string;
  kind: ChatArtifactKind;
  status: ChatArtifactStatus;
  conversation_id?: string;
  message_id?: string | null;
  media_type?: string;
  size_bytes?: number;
  created_at?: string | null;
  expires_at?: string | null;
  preview?: ChatArtifactPreview | null;
};

/** The stream chunk that announces an artifact created during a turn. */
export type ChatArtifactStreamChunk = {
  type: "artifact";
  artifact: unknown;
};
