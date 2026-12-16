import axios from "axios";

import type {
  DetectionEvaluationError,
  DetectionEvaluationResponse,
  DetectionEvaluationRunInput,
} from "@/types/detectionEvaluation";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

export function getDetectionEvaluationError(
  error: unknown,
): DetectionEvaluationError {
  if (axios.isAxiosError(error)) {
    const data: unknown = error.response?.data;
    if (isRecord(data)) {
      const message =
        typeof data.message === "string" ? data.message : undefined;
      const issues = Array.isArray(data.issues)
        ? data.issues.filter((item): item is string => typeof item === "string")
        : Array.isArray(data.detail)
          ? data.detail
              .map((item) => {
                if (typeof item === "string") {
                  return item;
                }
                if (isRecord(item) && typeof item.msg === "string") {
                  return item.msg;
                }
                return null;
              })
              .filter((item): item is string => item !== null)
          : [];
      if (message || issues.length > 0) {
        return { message, issues };
      }
    }
    if (error.message) {
      return { message: error.message, issues: [] };
    }
  }
  if (error instanceof Error) {
    return { message: error.message, issues: [] };
  }
  return { issues: [] };
}

export async function runDetectionEvaluation(
  input: DetectionEvaluationRunInput,
): Promise<DetectionEvaluationResponse> {
  const formData = new FormData();
  formData.append("format", input.format);
  formData.append("images_zip", input.imagesZip);
  if (input.labelsZip) {
    formData.append("labels_zip", input.labelsZip);
  }
  if (input.classesFile) {
    formData.append("classes_file", input.classesFile);
  }
  if (input.annotationsFile) {
    formData.append("annotations_file", input.annotationsFile);
  }
  formData.append("predictions", input.predictionsFile);
  formData.append("confidence_threshold", String(input.confidenceThreshold));
  formData.append("iou_threshold", String(input.iouThreshold));
  formData.append(
    "generate_overlays",
    input.generateOverlays ? "true" : "false",
  );

  const response = await axios.post<DetectionEvaluationResponse>(
    "detection-evaluation/run",
    formData,
    {
      headers: { "Content-Type": "multipart/form-data" },
    },
  );
  return response.data;
}
