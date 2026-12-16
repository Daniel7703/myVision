export type DetectionEvaluationFormat = "yolo" | "coco";

export interface DetectionEvaluationParameters {
  confidence_threshold: number;
  iou_threshold: number;
  max_detections_per_image_per_class: number;
  recall_interpolation_points: number;
}

export interface DetectionEvaluationCounts {
  ground_truths: number;
  predictions_total: number;
  predictions_evaluated: number;
  predictions_below_threshold: number;
  true_positives: number;
  false_positives: number;
  false_negatives: number;
  confusions: number;
}

export interface DetectionEvaluationMicroMetrics {
  precision: number;
  recall: number;
  f1: number;
  true_positives: number;
  false_positives: number;
  false_negatives: number;
}

export interface DetectionEvaluationMacroMetrics {
  precision: number;
  recall: number;
  f1: number;
  classes: string[];
}

export interface DetectionEvaluationClassMetrics {
  label: string;
  true_positives: number;
  false_positives: number;
  false_negatives: number;
  precision: number;
  recall: number;
  f1: number;
}

export interface DetectionEvaluationConfusionMatrix {
  row_labels: string[];
  column_labels: string[];
  matrix: number[][];
}

export interface DetectionEvaluationClassAveragePrecision {
  label: string;
  ground_truths: number;
  ap_50: number;
  ap_75: number;
  ap_50_95: number;
}

export interface DetectionEvaluationAveragePrecision {
  map_50: number;
  map_75: number;
  map_50_95: number;
  per_class: DetectionEvaluationClassAveragePrecision[];
}

export interface DetectionEvaluationSizeBucket {
  ground_truths: number;
  true_positives: number;
  false_negatives: number;
  false_positives: number;
  recall: number;
}

export interface DetectionEvaluationSizeBuckets {
  small: DetectionEvaluationSizeBucket;
  medium: DetectionEvaluationSizeBucket;
  large: DetectionEvaluationSizeBucket;
}

export interface DetectionEvaluationReport {
  schema_version: string;
  parameters: DetectionEvaluationParameters;
  classes: string[];
  counts: DetectionEvaluationCounts;
  overall: {
    micro: DetectionEvaluationMicroMetrics;
    macro: DetectionEvaluationMacroMetrics;
  };
  per_class: DetectionEvaluationClassMetrics[];
  confusion_matrix: DetectionEvaluationConfusionMatrix;
  map: DetectionEvaluationAveragePrecision;
  size_buckets: DetectionEvaluationSizeBuckets;
}

export interface DetectionEvaluationOverlay {
  path: string;
  content_type: string;
  data_base64: string;
}

export interface DetectionEvaluationResponse {
  success: boolean;
  report: DetectionEvaluationReport;
  markdown: string;
  overlays: DetectionEvaluationOverlay[];
}

export interface DetectionEvaluationRunInput {
  format: DetectionEvaluationFormat;
  imagesZip: File;
  labelsZip?: File;
  classesFile?: File;
  annotationsFile?: File;
  predictionsFile: File;
  confidenceThreshold: number;
  iouThreshold: number;
  generateOverlays: boolean;
}

export interface DetectionEvaluationError {
  message?: string;
  issues: string[];
}
