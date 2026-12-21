/**
 * Shared helpers for the detection model manager.
 *
 * The manager merges configured models from `/config` with imported assets
 * from `/models`. Keeping the merge rules here makes the catalog and the
 * assignment table agree on which model a camera runs.
 */

import type {
  DetectionModelAsset,
  DetectionModelSource,
} from "@/types/detectionModels";
import {
  getAssetReferencedCameras,
  getAssetScenes,
} from "@/types/detectionModels";
import type {
  DetectionModelConfig,
  FrigateConfig,
} from "@/types/frigateConfig";
import type {
  DetectorRuntimeState,
  FrigateStats,
  ModelOptimization,
  ModelOptimizationLoadLevel,
  ModelOptimizationProbe,
  ModelOptimizationSource,
  ModelOptimizationState,
  ModelOptimizationVerification,
} from "@/types/stats";
import { runnerNames } from "@/utils/health";
import { DEFAULT_SCENE, getModelForCamera } from "@/utils/modelUtil";
import { isReplayCamera } from "@/utils/cameraUtil";

/** `/config` serializes private model fields, so `input_dtype` is present. */
export type RuntimeDetectionModel = DetectionModelConfig & {
  input_dtype?: string;
};

export type DetectionModelConfigPayload = {
  scene: string;
  devices: string[];
  path: string | null;
  labelmap_path: string | null;
  width: number;
  height: number;
  labelmap?: Record<string, unknown>;
  attributes_map?: Record<string, string[]>;
  input_tensor: string;
  input_pixel_format: string;
  input_dtype?: string;
  model_type: string;
};

export type DetectionModelCatalogRow = {
  key: string;
  scene: string;
  model?: RuntimeDetectionModel;
  asset?: DetectionModelAsset;
  source: DetectionModelSource;
  configured: boolean;
  cameras: string[];
  devices: string[];
  state: DetectorRuntimeState;
  reporting: boolean;
  inferenceSpeed?: number;
  optimization: ModelOptimizationSummary;
  governance: ModelGovernanceSummary;
};

/** The optimization status one catalog row shows, merged across detectors. */
export type ModelOptimizationSummary = {
  state: ModelOptimizationState;
  backend: string | null;
  backend_label: string | null;
  artifact_format: string | null;
  source: ModelOptimizationSource | null;
  reason: string;
  load_level: ModelOptimizationLoadLevel | null;
  device: string | null;
  probes: ModelOptimizationProbe[];
  verification: ModelOptimizationVerification | null;
  updated_at: string | null;
};

/** Whether the cameras bound to a model row run with detection governance. */
export type ModelGovernanceState = "enabled" | "disabled" | "mixed" | "unknown";

/** Governance values of one camera bound to a model row. */
export type CameraGovernanceSummary = {
  camera: string;
  /** null while the stats payload does not report this camera */
  enabled: boolean | null;
  tier: string | null;
  maxFps: number | null;
  droppedFrames: number | null;
};

/** Inference latency percentiles of one detector process of a model row. */
export type DetectorLatencySummary = {
  name: string;
  p50: number | null;
  p95: number | null;
  p99: number | null;
};

/** The governance state one catalog row shows. */
export type ModelGovernanceSummary = {
  state: ModelGovernanceState;
  cameras: CameraGovernanceSummary[];
  detectors: DetectorLatencySummary[];
};

/** Governance of a row that runs no detector, such as an imported asset. */
const UNKNOWN_GOVERNANCE: ModelGovernanceSummary = {
  state: "unknown",
  cameras: [],
  detectors: [],
};

export function getRuntimeModels(
  config: FrigateConfig | undefined,
): RuntimeDetectionModel[] {
  return (config?.models ?? []) as RuntimeDetectionModel[];
}

/**
 * Strip runtime-only fields before writing the models list back.
 *
 * `/config` includes `colormap` and `all_attributes`; sending them back would
 * fail validation because neither is a configuration field.
 */
export function toModelConfigPayload(
  model: RuntimeDetectionModel,
): DetectionModelConfigPayload {
  return {
    scene: model.scene || DEFAULT_SCENE,
    devices: model.devices ?? [],
    path: model.path ?? null,
    labelmap_path: model.labelmap_path ?? null,
    width: model.width ?? 320,
    height: model.height ?? 320,
    labelmap: model.labelmap ?? {},
    attributes_map: model.attributes_map ?? {},
    input_tensor: model.input_tensor ?? "nhwc",
    input_pixel_format: model.input_pixel_format ?? "rgb",
    ...(model.input_dtype ? { input_dtype: model.input_dtype } : {}),
    model_type: model.model_type ?? "ssd",
  };
}

export function modelsToConfigPayload(
  models: RuntimeDetectionModel[],
): DetectionModelConfigPayload[] {
  return models.map(toModelConfigPayload);
}

export function payloadToRuntimeModel(
  model: DetectionModelConfigPayload,
): RuntimeDetectionModel {
  return {
    ...model,
    labelmap: model.labelmap ?? {},
    attributes_map: model.attributes_map ?? {},
    colormap: {},
    all_attributes: [],
  };
}

/** Resolve `.` and `..` segments so two spellings of a path compare equal. */
export function normalizeModelPath(path: string | null | undefined): string {
  if (!path) {
    return "";
  }

  const parts: string[] = [];

  for (const part of path.replaceAll("\\", "/").split("/")) {
    if (!part || part === ".") {
      continue;
    }

    if (part === "..") {
      parts.pop();
      continue;
    }

    parts.push(part);
  }

  return `/${parts.join("/")}`;
}

export function findAssetForModel(
  model: RuntimeDetectionModel,
  assets: DetectionModelAsset[] | undefined,
): DetectionModelAsset | undefined {
  const modelPath = normalizeModelPath(model.path);

  if (!modelPath) {
    return undefined;
  }

  return (assets ?? []).find(
    (asset) => normalizeModelPath(asset.path) === modelPath,
  );
}

export function camerasForModel(
  config: FrigateConfig | undefined,
  model: RuntimeDetectionModel,
): string[] {
  if (!config?.cameras) {
    return [];
  }

  return Object.keys(config.cameras).filter(
    (camera) =>
      !isReplayCamera(camera) && getModelForCamera(config, camera) === model,
  );
}

export function getDefaultModel(
  config: FrigateConfig | undefined,
): RuntimeDetectionModel | undefined {
  const models = getRuntimeModels(config);

  return models.find((model) => model.scene === DEFAULT_SCENE) ?? models[0];
}

export function getModelForScene(
  config: FrigateConfig | undefined,
  scene: string | undefined,
): RuntimeDetectionModel | undefined {
  const models = getRuntimeModels(config);

  if (scene) {
    return models.find((model) => model.scene === scene);
  }

  return models.find((model) => model.scene === DEFAULT_SCENE) ?? models[0];
}

/**
 * Detector names and the average inference speed for a model.
 *
 * Stats are keyed by detector process, not by model. When a model runs on
 * several processes the average is the closest available value; callers must
 * label it as device level.
 */
export function getModelDetectorStats(
  config: FrigateConfig | undefined,
  model: RuntimeDetectionModel,
  stats: FrigateStats | undefined,
): {
  names: string[];
  state: DetectorRuntimeState;
  reporting: boolean;
  inferenceSpeed?: number;
} {
  const models = getRuntimeModels(config);
  const names = runnerNames(models);
  const index = models.indexOf(model);

  if (index < 0) {
    return { names: [], state: "unknown", reporting: false };
  }

  let cursor = 0;

  for (let current = 0; current < index; current += 1) {
    cursor += models[current].devices?.length ?? 0;
  }

  const modelNames = names.slice(cursor, cursor + (model.devices?.length ?? 0));
  const detectors = stats?.detectors;
  const states = modelNames.map(
    (name) => detectors?.[name]?.state ?? "unknown",
  );
  let state: DetectorRuntimeState = "unknown";

  if (states.includes("error")) {
    state = "error";
  } else if (states.includes("starting")) {
    state = "starting";
  } else if (states.includes("stopping")) {
    state = "stopping";
  } else if (
    states.length > 0 &&
    states.every((value) => value === "stopped")
  ) {
    state = "stopped";
  } else if (
    states.length > 0 &&
    states.every((value) => value === "running")
  ) {
    state = "running";
  }

  const speeds = modelNames
    .map((name) => detectors?.[name]?.inference_speed)
    .filter(
      (speed): speed is number =>
        typeof speed === "number" && Number.isFinite(speed) && speed > 0,
    );
  const reporting = state === "running";
  const inferenceSpeed =
    reporting && speeds.length > 0
      ? speeds.reduce((total, speed) => total + speed, 0) / speeds.length
      : undefined;

  return { names: modelNames, state, reporting, inferenceSpeed };
}

/** States a detector can report; anything else counts as nothing reported. */
const REPORTED_OPTIMIZATION_STATES: ModelOptimizationState[] = [
  "not_optimized",
  "optimizing",
  "optimized",
  "failed",
];

/** Order the row state is decided in when several detectors report. */
const OPTIMIZATION_STATE_PRIORITY: ModelOptimizationState[] = [
  "optimizing",
  "failed",
  "optimized",
  "not_optimized",
];

function optimizationStateOf(
  status: ModelOptimization | undefined,
): ModelOptimizationState {
  if (!status) {
    return "unknown";
  }

  return REPORTED_OPTIMIZATION_STATES.includes(status.state)
    ? status.state
    : "unknown";
}

function toOptimizationSummary(
  status: ModelOptimization | undefined,
  state: ModelOptimizationState,
): ModelOptimizationSummary {
  const probes = status?.probes;

  return {
    state,
    backend: status?.backend ?? null,
    backend_label: status?.backend_label ?? null,
    artifact_format: status?.artifact_format ?? null,
    source: status?.source ?? null,
    reason: status?.reason ?? "",
    load_level: status?.load_level ?? null,
    device: status?.device ?? null,
    probes: Array.isArray(probes) ? probes : [],
    verification: status?.verification ?? null,
    updated_at: status?.updated_at ?? null,
  };
}

/**
 * Merge the optimization statuses reported for one model row.
 *
 * Statuses are the per-detector reports in detector order. A missing status
 * and an explicit `unknown` state both count as nothing reported, so a model
 * without any report is never shown as not optimized. When several detectors
 * run one model the row takes the most relevant state, and the details come
 * from the first detector that reported that state.
 */
export function aggregateModelOptimization(
  statuses: (ModelOptimization | undefined)[],
): ModelOptimizationSummary {
  const states = statuses.map(optimizationStateOf);
  const state =
    OPTIMIZATION_STATE_PRIORITY.find((candidate) =>
      states.includes(candidate),
    ) ?? "unknown";
  const representative = statuses.find(
    (status) => optimizationStateOf(status) === state,
  );

  return toOptimizationSummary(representative, state);
}

/**
 * Governance state of one model row, read from the stats payload.
 *
 * A model that is not running keeps no governance values, so every tier, cap,
 * drop count, and percentile is null instead of the value from before the
 * model stopped. Null is never shown as zero.
 */
export function buildModelGovernance(
  cameras: string[],
  detectorNames: string[],
  state: DetectorRuntimeState,
  stats: FrigateStats | undefined,
): ModelGovernanceSummary {
  const reporting = state === "running";

  const cameraSummaries: CameraGovernanceSummary[] = cameras.map((camera) => {
    const governance = stats?.cameras?.[camera]?.governance;

    return {
      camera,
      enabled: governance ? governance.enabled : null,
      tier: reporting ? (governance?.tier ?? null) : null,
      maxFps: reporting ? (governance?.max_fps ?? null) : null,
      droppedFrames: reporting ? (governance?.dropped_frames ?? null) : null,
    };
  });

  const detectorSummaries: DetectorLatencySummary[] = detectorNames.map(
    (name) => {
      const percentiles = reporting
        ? stats?.detectors?.[name]?.inference_percentiles
        : undefined;

      return {
        name,
        p50: percentiles?.p50 ?? null,
        p95: percentiles?.p95 ?? null,
        p99: percentiles?.p99 ?? null,
      };
    },
  );

  const flags = cameraSummaries.map((camera) => camera.enabled);
  let governanceState: ModelGovernanceState = "unknown";

  if (flags.length > 0 && flags.every((flag) => flag === true)) {
    governanceState = "enabled";
  } else if (flags.length > 0 && flags.every((flag) => flag === false)) {
    governanceState = "disabled";
  } else if (flags.includes(true) && flags.includes(false)) {
    governanceState = "mixed";
  }

  return {
    state: governanceState,
    cameras: cameraSummaries,
    detectors: detectorSummaries,
  };
}

/** Whether an asset was trained in this deployment instead of imported. */
export function isTrainedAsset(
  asset: DetectionModelAsset | undefined,
): boolean {
  return asset?.origin === "trained" || asset?.source === "trained";
}

export function buildCatalogRows(
  config: FrigateConfig | undefined,
  assets: DetectionModelAsset[] | undefined,
  stats: FrigateStats | undefined,
): DetectionModelCatalogRow[] {
  const models = getRuntimeModels(config);
  const rows: DetectionModelCatalogRow[] = [];
  const matchedAssets = new Set<string>();

  models.forEach((model, index) => {
    const asset = findAssetForModel(model, assets);

    if (asset) {
      matchedAssets.add(asset.model_id);
    }

    const detectorStats = getModelDetectorStats(config, model, stats);
    const cameras = camerasForModel(config, model);

    rows.push({
      key: `model:${model.scene}:${index}`,
      scene: model.scene || DEFAULT_SCENE,
      model,
      asset,
      source: model.plus
        ? "plus"
        : isTrainedAsset(asset)
          ? "trained"
          : asset?.source === "upload" || asset?.source === "url"
            ? asset.source
            : "config",
      configured: true,
      cameras,
      devices: model.devices ?? [],
      state: detectorStats.state,
      reporting: detectorStats.reporting,
      inferenceSpeed: detectorStats.inferenceSpeed,
      optimization: aggregateModelOptimization(
        detectorStats.names.map(
          (name) => stats?.detectors?.[name]?.optimization,
        ),
      ),
      governance: buildModelGovernance(
        cameras,
        detectorStats.names,
        detectorStats.state,
        stats,
      ),
    });
  });

  (assets ?? []).forEach((asset) => {
    if (matchedAssets.has(asset.model_id)) {
      return;
    }

    rows.push({
      key: `asset:${asset.model_id}`,
      scene: "",
      asset,
      source: isTrainedAsset(asset) ? "trained" : "imported",
      configured: false,
      cameras: getAssetReferencedCameras(asset),
      devices: [],
      state: "unknown",
      reporting: false,
      optimization: aggregateModelOptimization([asset.optimization]),
      governance: UNKNOWN_GOVERNANCE,
    });
  });

  return rows;
}

/**
 * Scenes and cameras that use an imported asset.
 *
 * The asset flags from the API can lag behind a config write that still needs
 * a restart, so prefer the configuration that is currently on screen.
 */
export function getAssetUsage(
  config: FrigateConfig | undefined,
  asset: DetectionModelAsset,
): { scenes: string[]; cameras: string[] } {
  const assetPath = normalizeModelPath(asset.path);
  const models = getRuntimeModels(config).filter(
    (model) => normalizeModelPath(model.path) === assetPath,
  );

  if (models.length === 0) {
    return {
      scenes: getAssetScenes(asset),
      cameras: getAssetReferencedCameras(asset),
    };
  }

  const cameras = new Set<string>();
  models.forEach((model) => {
    camerasForModel(config, model).forEach((camera) => cameras.add(camera));
  });

  return {
    scenes: models.map((model) => model.scene || DEFAULT_SCENE),
    cameras: [...cameras],
  };
}

export function modelFileLabel(
  model: DetectionModelConfig | undefined,
  asset: DetectionModelAsset | undefined,
): string {
  return (
    asset?.original_filename ??
    asset?.model_file ??
    model?.path?.replaceAll("\\", "/").split("/").pop() ??
    ""
  );
}

export function assetInputSize(asset: DetectionModelAsset): {
  width: number;
  height: number;
} {
  const shape = asset.input_shape;

  if (!shape || shape.length !== 4) {
    return { width: 320, height: 320 };
  }

  const layout = (asset.input_layout ?? "nchw").toLowerCase();

  if (layout === "nchw") {
    return {
      width: shape[3] > 0 ? shape[3] : 320,
      height: shape[2] > 0 ? shape[2] : 320,
    };
  }

  return {
    width: shape[2] > 0 ? shape[2] : 320,
    height: shape[1] > 0 ? shape[1] : 320,
  };
}

export function buildModelFromAsset(
  asset: DetectionModelAsset,
  scene: string,
  devices: string[],
): DetectionModelConfigPayload {
  const { width, height } = assetInputSize(asset);

  return {
    scene,
    devices,
    path: asset.path ?? null,
    labelmap_path: asset.labelmap_path ?? null,
    width,
    height,
    input_tensor: asset.input_layout ?? "nchw",
    input_pixel_format: asset.input_pixel_format ?? "rgb",
    input_dtype: asset.input_dtype ?? "float",
    model_type: asset.model_type ?? "yolo-generic",
  };
}

/**
 * Turn an imported filename into a scene name.
 *
 * Scene names are limited to letters, numbers, `_`, and `-`. A name that
 * would collide with the default scene starts from the fallback instead.
 */
export function sceneFromFilename(
  filename: string | undefined,
  fallback: string,
): string {
  const base = (filename ?? "").replace(/\.[^.]+$/, "");
  const candidate = base
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 32);

  if (!candidate || candidate === DEFAULT_SCENE) {
    return fallback;
  }

  return candidate;
}

export function formatSpeed(speed: number | undefined): string | undefined {
  if (speed === undefined) {
    return undefined;
  }

  return `${speed.toFixed(1)} ms`;
}

export function formatBytes(bytes: number | undefined): string | undefined {
  if (bytes === undefined || !Number.isFinite(bytes) || bytes < 0) {
    return undefined;
  }

  if (bytes < 1024) {
    return `${bytes} B`;
  }

  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let unit = units[0];

  for (let index = 1; index < units.length && value >= 1024; index += 1) {
    value /= 1024;
    unit = units[index];
  }

  return `${value.toFixed(value >= 10 ? 0 : 1)} ${unit}`;
}
