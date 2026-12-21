/**
 * Types for the detection dataset and annotation API.
 *
 * The API stores everything in a controlled directory and records where each
 * image came from, so provenance fields may be missing. A missing value is
 * shown as the explicit unknown state instead of being treated as an error.
 */

export type DatasetImageSourceType =
  "unknown" | "paused_frame" | "event_snapshot" | "upload";

export type DatasetAnnotationMethod =
  "unknown" | "manual" | "auto_detect" | "segmentation";

export type DatasetImageSource = {
  type: DatasetImageSourceType;
  camera?: string | null;
  event_id?: string | null;
  timestamp?: number | null;
  upload_name?: string | null;
};

export type DatasetAnnotation = {
  annotation_id: string;
  label_id: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  source: DatasetAnnotationMethod;
  corrected: boolean;
  created_at: string;
  updated_at: string;
};

export type DatasetImage = {
  image_id: string;
  sha256: string;
  extension?: string;
  width: number;
  height: number;
  byte_size: number;
  source: DatasetImageSource;
  annotation_method: DatasetAnnotationMethod;
  sequence_id?: string | null;
  created_at: string;
  updated_at: string;
  annotations: DatasetAnnotation[];
};

export type DatasetLabel = {
  label_id: string;
  name: string;
  created_at: string;
  updated_at: string;
};

export type DatasetSequence = {
  sequence_id: string;
  name: string;
  camera?: string | null;
  source_event_id?: string | null;
  start_time?: number | null;
  end_time?: number | null;
  image_ids: string[];
  created_at: string;
};

export type Dataset = {
  dataset_id: string;
  name: string;
  description: string;
  created_at: string;
  updated_at: string;
  labels: DatasetLabel[];
  images: DatasetImage[];
  sequences: DatasetSequence[];
};

export type DatasetSummary = {
  dataset_id: string;
  name: string;
  description: string;
  created_at: string;
  updated_at: string;
  label_count: number;
  image_count: number;
  annotation_count: number;
  sequence_count: number;
};

export type DatasetStatsLabel = {
  label_id: string;
  name: string;
  annotation_count: number;
};

export type DatasetSizeDistribution = {
  small: number;
  medium: number;
  large: number;
};

export type DatasetStats = {
  image_count: number;
  annotated_image_count: number;
  annotation_count: number;
  labels: DatasetStatsLabel[];
  size_distribution: DatasetSizeDistribution;
  sequence_count: number;
  version_id?: string;
  dataset_id?: string;
};

export type DatasetSplit = {
  ratio: number;
  train: string[];
  val: string[];
};

export type DatasetVersionSummary = {
  version_id: string;
  dataset_id: string;
  name: string;
  created_at: string;
  image_count: number;
  annotation_count: number;
};

export type DatasetVersionImageEntry = {
  image_id: string;
  sha256: string;
  width: number;
  height: number;
  sequence_id?: string | null;
  annotation_method: DatasetAnnotationMethod;
  annotation_count: number;
  source: DatasetImageSource;
};

export type DatasetVersionDetail = {
  version: DatasetVersionSummary;
  stats: DatasetStats;
  images: DatasetVersionImageEntry[];
  labels: DatasetLabel[];
  sequences: DatasetSequence[];
};

export type DatasetSequenceDetail = {
  sequence: DatasetSequence;
  images: {
    image_id: string;
    width: number;
    height: number;
    annotation_count: number;
    annotation_method: DatasetAnnotationMethod;
    source: DatasetImageSource;
  }[];
};

export type DatasetExportFormat = "coco" | "yolo" | "voc";

export type DatasetExport = {
  export_id: string;
  dataset_id: string;
  version_id: string;
  format: string;
  created_at: string;
  size: number;
  sha256: string;
  file_count: number;
  image_count: number;
  annotation_count: number;
  classes: string[];
  split_ratio?: number | null;
};

export type DatasetCandidate = {
  label: string;
  confidence: number;
  box: [number, number, number, number];
  source: string;
  confirmed: boolean;
};

export type DatasetCandidateStatus =
  "ok" | "unavailable" | "failed" | "timeout";

export type DatasetCandidateResult = {
  status: DatasetCandidateStatus;
  message?: string | null;
  candidates: DatasetCandidate[];
};

export type DatasetPromptPoint = {
  x: number;
  y: number;
};

export type DatasetPromptBox = {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
};

/** The dataset and training limits that are currently in effect. */
export type DetectionFinetuneConfig = {
  dataset_max_bytes: number;
  dataset_max_file_bytes: number;
  export_max_bytes: number;
  max_concurrent_jobs: number;
  max_wall_clock_seconds: number;
  workspace_max_bytes: number;
  artifact_max_bytes: number;
  min_free_memory_bytes: number;
  min_free_device_memory_bytes: number;
  devices: string[];
};

export type DatasetApiError = {
  success?: false;
  message?: string;
  detail?: unknown;
  details?: Record<string, unknown>;
};
