/**
 * Types for the detection model asset manager API.
 *
 * The API records everything it can infer from an imported model, so most
 * fields are optional: an entry is still usable when the backend could not
 * determine one of them.
 */

import type { DetectorRuntimeState, ModelOptimization } from "./stats";

export type DetectionModelFormat = string;

export type DetectionModelSource =
  "upload" | "url" | "config" | "imported" | "plus" | "trained";

/** Where an asset came from: imported through the model manager or trained here. */
export type DetectionModelOrigin = "imported" | "trained";

/**
 * The training provenance of an asset that was trained in this deployment.
 * A field the backend could not read is null, which the catalog shows as the
 * explicit unknown state.
 */
export type DetectionModelTrainingInfo = {
  job_id?: string | null;
  base_model?: string | null;
  base_model_id?: string | null;
  dataset_id?: string | null;
  dataset_version?: string | null;
  version_id?: string | null;
  artifact_digest?: string | null;
  evaluation_report_id?: string | null;
  published_at?: string | null;
  published_by?: string | null;
};

export type DetectionModelAsset = {
  model_id: string;
  original_filename?: string;
  model_file?: string;
  bin_file?: string | null;
  labelmap_file?: string | null;
  labelmap_original_filename?: string | null;
  size?: number;
  total_size?: number;
  sha256?: string;
  bin_sha256?: string | null;
  source?: string;
  url?: string | null;
  resolved_url?: string | null;
  labelmap_url?: string | null;
  imported_at?: string;
  license?: string;
  format?: DetectionModelFormat;
  input_shape?: number[];
  output_shapes?: number[][];
  input_layout?: string;
  input_pixel_format?: string;
  input_dtype?: string;
  model_type?: string;
  class_count?: number | null;
  labelmap_class_count?: number | null;
  preset?: string | null;
  path?: string | null;
  bin_path?: string | null;
  labelmap_path?: string | null;
  exists?: boolean;
  configured?: boolean;
  configured_scenes?: string[];
  referenced_by?: string[];
  /** Older backend spelling of `referenced_by`. */
  referenced_by_cameras?: string[];
  /**
   * Hardware optimization status of the asset. Absent means no detector has
   * reported a status, which is shown as the explicit unknown state.
   */
  optimization?: ModelOptimization;
  /** Whether the asset was imported or trained in this deployment. */
  origin?: DetectionModelOrigin;
  /** Training provenance, present only on assets that were trained here. */
  training?: DetectionModelTrainingInfo;
};

export type DetectionModelMetadata = {
  model_type?: string;
  preset?: string;
  license?: string;
  input_layout?: string;
  input_pixel_format?: string;
  input_dtype?: string;
  expected_classes?: number;
};

export type DetectionModelUrlImport = {
  url: string;
  model_bin_url?: string;
  labelmap_url?: string;
  model_filename?: string;
  labelmap_filename?: string;
  metadata?: DetectionModelMetadata;
};

export type DetectionModelUploadImport = {
  model: File;
  model_bin?: File;
  labelmap?: File;
  metadata?: DetectionModelMetadata;
  onUploadProgress?: (percent: number) => void;
};

export type DetectionModelValidation = {
  format?: string;
  input_shape?: number[];
  output_shapes?: number[][];
  input_layout?: string;
  input_pixel_format?: string;
  input_dtype?: string;
  model_type?: string;
  class_count?: number | null;
  labelmap_class_count?: number | null;
};

export type DetectionModelImportResponse = {
  success: boolean;
  model?: DetectionModelAsset;
};

export type DetectionModelValidateResponse = DetectionModelImportResponse & {
  validation?: DetectionModelValidation;
};

export type DetectionModelApiError = {
  success?: false;
  message?: string;
  detail?: unknown;
  configured_scenes?: string[];
  referenced_by?: string[];
  referenced_by_cameras?: string[];
};

export type DetectionModelErrorDetails = {
  message?: string;
  configuredScenes?: string[];
  referencedCameras?: string[];
};

export function getAssetReferencedCameras(
  asset: DetectionModelAsset | undefined,
): string[] {
  return asset?.referenced_by ?? asset?.referenced_by_cameras ?? [];
}

export function getAssetScenes(
  asset: DetectionModelAsset | undefined,
): string[] {
  return asset?.configured_scenes ?? [];
}

export type DetectionModelLifecycleResult = {
  success: boolean;
  scene: string;
  state: DetectorRuntimeState;
  affected_cameras: string[];
  persisted?: boolean;
};
