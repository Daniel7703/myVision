/**
 * Types for the detection fine-tune job API.
 *
 * A job keeps its own state vocabulary (`queued`, `running`, `completed`,
 * `failed`, `cancelled`), and every terminal state records when and why it
 * ended.
 */

export type TrainingJobState =
  "queued" | "running" | "completed" | "failed" | "cancelled";

export type TrainingPreflightCheck = {
  name: string;
  ok: boolean;
  message: string;
  details: Record<string, unknown>;
};

export type TrainingBaseModel = {
  id: string;
  name: string;
  format: string;
  path: string;
  source: string;
  labelmap_path?: string | null;
  class_count?: number | null;
  license?: string | null;
};

export type TrainingArtifactFile = {
  name: string;
  size: number;
  sha256: string;
};

export type TrainingArtifact = {
  job_id: string;
  format: string;
  model_file: string;
  bin_file?: string | null;
  labelmap_file: string;
  files: TrainingArtifactFile[];
  digest: string;
  total_size: number;
  exported_at: string;
  base_model: Record<string, unknown>;
  dataset_id: string;
  version_id: string;
  params: Record<string, unknown>;
  location: string;
};

export type TrainingJob = {
  job_id: string;
  dataset_id: string;
  version_id: string;
  version_name: string;
  base_model: Record<string, unknown>;
  params: Record<string, unknown>;
  device: string;
  state: TrainingJobState;
  submitted_at: string;
  submitted_by?: string | null;
  started_at?: string | null;
  ended_at?: string | null;
  end_reason?: string | null;
  queue_reason?: string | null;
  blocked: boolean;
  preflight: TrainingPreflightCheck[];
  preflight_passed?: boolean | null;
  pid?: number | null;
  artifact?: TrainingArtifact | null;
  artifact_deleted_at?: string | null;
  final_metrics?: Record<string, unknown> | null;
  export_format?: string | null;
  cancelled_at?: string | null;
  cancelled_by?: string | null;
};

export type TrainingTelemetryEvent = {
  job_id: string;
  sequence: number;
  type: "progress" | "metric" | string;
  epoch: number;
  total_epochs?: number | null;
  loss?: number | null;
  metrics: Record<string, unknown>;
  timestamp: string;
};

export type TrainingParameterRange = {
  min: number;
  max: number;
  stride?: number;
};

export type TrainingParameterRanges = Record<string, TrainingParameterRange>;

export type TrainingConfig = {
  max_concurrent_jobs?: number;
  max_wall_clock_seconds?: number;
  workspace_max_bytes?: number;
  artifact_max_bytes?: number;
  min_free_memory_bytes?: number;
  min_free_device_memory_bytes?: number;
  devices?: string[];
};

export type TrainingEvaluationReport = {
  schema_version?: string;
  parameters?: Record<string, number>;
  classes?: string[];
  counts?: Record<string, number>;
  overall?: {
    micro?: {
      precision: number;
      recall: number;
      f1: number;
      true_positives: number;
      false_positives: number;
      false_negatives: number;
    };
    macro?: {
      precision: number;
      recall: number;
      f1: number;
      classes: string[];
    };
  };
  per_class?: {
    label: string;
    true_positives: number;
    false_positives: number;
    false_negatives: number;
    precision: number;
    recall: number;
    f1: number;
  }[];
  map?: {
    map_50: number;
    map_75: number;
    map_50_95: number;
    per_class?: {
      label: string;
      ground_truths: number;
      ap_50: number;
      ap_75: number;
      ap_50_95: number;
    }[];
  };
  size_buckets?: Record<
    string,
    {
      ground_truths: number;
      true_positives: number;
      false_negatives: number;
      false_positives: number;
      recall: number;
    }
  >;
};

export type TrainingEvaluation = {
  report_id: string;
  job_id: string;
  artifact_digest: string;
  artifact_format: string;
  dataset_id: string;
  version_id: string;
  version_name: string;
  confidence_threshold: number;
  iou_threshold: number;
  created_at: string;
  created_by?: string | null;
  report: TrainingEvaluationReport;
  markdown?: string;
};

export type TrainingSubmitInput = {
  dataset_id: string;
  version_id: string;
  base_model: string;
  params: Record<string, number | string>;
};

export type TrainingApiError = {
  success?: false;
  message?: string;
  detail?: unknown;
  details?: Record<string, unknown>;
};
