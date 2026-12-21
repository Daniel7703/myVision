export interface FrigateStats {
  cameras: { [camera_name: string]: CameraStats };
  cpu_usages: { [pid: string]: CpuStats };
  detectors: { [detectorKey: string]: DetectorStats };
  embeddings?: EmbeddingsStats;
  gpu_usages?: { [gpuKey: string]: GpuStats };
  npu_usages?: { [npuKey: string]: NpuStats };
  processes: { [processKey: string]: ExtraProcessStats };
  service: ServiceStats;
  camera_fps: number;
  process_fps: number;
  skipped_fps: number;
  detection_fps: number;
}

export type CameraStats = {
  audio_dBFPS: number;
  audio_rms: number;
  camera_fps: number;
  capture_pid: number;
  detection_enabled: number;
  detection_fps: number;
  ffmpeg_pid: number;
  pid: number;
  process_fps: number;
  skipped_fps: number;
  skipped_pct: number;
  connection_quality: "excellent" | "fair" | "poor" | "unusable";
  expected_fps: number;
  reconnects_last_hour: number;
  stalls_last_hour: number;
  ffmpeg_cpu?: string;
  capture_cpu?: string;
  detect_cpu?: string;
  governance?: CameraGovernanceStats;
};

/**
 * Frame rate governance of one camera, as reported in the stats payload.
 *
 * `tier`, `max_fps`, and `dropped_frames` are null while the values are
 * unavailable: governance is disabled, or the camera's model is not running.
 * `null` never means zero and never means the last value before a stop.
 */
export type CameraGovernanceStats = {
  enabled: boolean;
  tier: string | null;
  max_fps: number | null;
  dropped_frames: number | null;
};

/**
 * Inference latency percentiles of one detector process, in milliseconds.
 *
 * Every percentile is null while the detector holds no sample in its window or
 * is not running.
 */
export type InferencePercentiles = {
  p50: number | null;
  p95: number | null;
  p99: number | null;
};

export type CpuStats = {
  cmdline: string;
  cpu: string;
  cpu_average: string;
  mem: string;
};

export type DetectorRuntimeState =
  "starting" | "running" | "stopping" | "stopped" | "error" | "unknown";

export type ModelOptimizationState =
  "not_optimized" | "optimizing" | "optimized" | "failed" | "unknown";

export type ModelOptimizationSource = "auto_export" | "cache";

export type ModelOptimizationLoadLevel =
  "cache" | "export" | "original" | "cpu";

/** One candidate backend that was probed before a model was loaded. */
export type ModelOptimizationProbe = {
  key: string;
  label: string;
  detector: string;
  accelerated: boolean;
  available: boolean;
  /** Readable reason: why the candidate is usable, or why it was skipped. */
  reason: string;
  /** e.g. "device_absent", "driver_missing", "timeout", "error". */
  reason_kind: string | null;
  /** "device_presence" | "runtime_capability" | "trial_load". */
  stage: string | null;
  /** Dropped when the status did not fit in the shared status channel. */
  details?: Record<string, unknown>;
};

export type ModelOptimizationVerification = {
  passed: boolean;
  completed: boolean;
  reason: string;
  max_abs_diff: number | null;
  max_rel_diff: number | null;
  output_count: number;
};

/**
 * Hardware optimization status of one model, as reported by a detector.
 *
 * The API returns the explicit `unknown` state when no detector has reported
 * a status yet, which is different from a model that is not optimized. A
 * status that did not fit in the shared status channel omits fields, so every
 * field a detector may drop is optional and is treated as absent.
 */
export type ModelOptimization = {
  state: ModelOptimizationState;
  /** Selected backend key, e.g. "openvino:GPU". */
  backend: string | null;
  backend_label?: string | null;
  artifact_format?: string | null;
  source?: ModelOptimizationSource | null;
  /** Fallback, downgrade, or not-optimized reason, may be empty. */
  reason: string;
  load_level?: ModelOptimizationLoadLevel | null;
  device?: string | null;
  fingerprint?: string | null;
  verification?: ModelOptimizationVerification | null;
  probes?: ModelOptimizationProbe[];
  updated_at: string | null;
  /** Per detector process detail, only on `GET /models` entries. */
  detectors?: { [detectorName: string]: ModelOptimization };
};

export type DetectorStats = {
  detection_start: number;
  inference_speed: number;
  pid: number;
  state?: DetectorRuntimeState;
  optimization?: ModelOptimization;
  inference_percentiles?: InferencePercentiles;
  temperature?: number;
  cpu?: string;
  mem?: string;
};

export type EmbeddingsStats = {
  image_embedding_speed: number;
  face_embedding_speed: number;
  plate_recognition_speed: number;
  text_embedding_speed: number;
  face_recognition_speed?: number;
  yolov9_plate_detection_speed?: number;
  fast_triage_speed?: number;
  fast_triage_events_per_second?: number;
  devices?: Record<string, string>;
};

export type ExtraProcessStats = {
  pid: number;
  cpu?: string;
  mem?: string;
};

export type GpuVendor = "intel" | "amd" | "nvidia" | "rockchip" | "rpi";

export type GpuStats = {
  vendor?: GpuVendor;
  gpu: string;
  mem: string;
  enc?: string;
  dec?: string;
  compute?: string;
  pstate?: string;
  temp?: number;
  clients?: { [pid: string]: string };
};

export type NpuStats = {
  npu: number;
  mem: string;
  temp?: number;
};

export type GpuInfo = "vainfo" | "nvinfo";

export type ServiceStats = {
  last_updated: number;
  storage: { [path: string]: StorageStats };
  uptime: number;
  latest_version: string;
  version: string;
  retention_unmet: boolean;
};

export type StorageStats = {
  free: number;
  total: number;
  used: number;
  mount_type: string;
  min_shm?: number;
  shm_frame_count?: number;
};

export type StreamStorage = {
  usage: number;
  bandwidth: number | null;
};

export type CameraStorage = {
  [camera: string]: {
    bandwidth: number;
    usage: number;
    usage_percent: number;
    // absent for stream types with no segments on disk
    streams?: {
      main?: StreamStorage;
      sub?: StreamStorage;
    };
  };
};

export type ProblemSeverity = "error" | "warning" | "info";

export type PotentialProblem = {
  text: string;
  severity: ProblemSeverity;
  relevantLink?: string;
};

export type Vainfo = {
  return_code: number;
  stdout: string;
  stderr: string;
};

export type Nvinfo = {
  [key: string]: {
    name: string;
    driver: string;
    cuda_compute: string;
    vbios: string;
  };
};

export type Ffprobe = {
  return_code: number;
  stderr: string;
  stdout: {
    programs: string[];
    streams: {
      avg_frame_rate: string;
      codec_long_name: string;
      height?: number;
      width?: number;
    }[];
  };
};

export type KeyframeSeverity =
  "ok" | "warning" | "error" | "unknown" | "record_disabled";

export type KeyframeGapPattern = "fixed" | "variable";

export type KeyframeAnalysis = {
  severity: KeyframeSeverity;
  stream_index?: number;
  keyframe_count?: number;
  max_gap?: number | null;
  mean_gap?: number | null;
  min_gap?: number | null;
  pattern?: KeyframeGapPattern | null;
  duration_observed?: number | null;
  segment_time?: number;
  thresholds?: { warning: number; error: number };
};
