/**
 * Client for the detection dataset and annotation API.
 *
 * Every endpoint is administrator only. Images are fetched as blobs so the
 * annotation canvas can display the stored copy without a second download
 * path.
 */

import axios from "axios";

import type {
  Dataset,
  DatasetAnnotation,
  DatasetCandidateResult,
  DatasetExport,
  DatasetExportFormat,
  DatasetImage,
  DatasetPromptBox,
  DatasetPromptPoint,
  DatasetSequence,
  DatasetSequenceDetail,
  DatasetSplit,
  DatasetStats,
  DatasetSummary,
  DatasetVersionDetail,
  DatasetVersionSummary,
  DetectionFinetuneConfig,
} from "@/types/detectionDatasets";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/** Read the readable message of a failed dataset or training request. */
export function getDetectionDatasetErrorMessage(error: unknown): string {
  if (axios.isAxiosError(error)) {
    const data: unknown = error.response?.data;

    if (isRecord(data)) {
      if (typeof data.message === "string" && data.message.trim()) {
        return data.message;
      }

      if (typeof data.detail === "string" && data.detail.trim()) {
        return data.detail;
      }

      if (Array.isArray(data.detail)) {
        const messages = data.detail
          .map((entry) =>
            isRecord(entry) && typeof entry.msg === "string"
              ? entry.msg
              : undefined,
          )
          .filter((entry): entry is string => !!entry);

        if (messages.length > 0) {
          return messages.join("; ");
        }
      }
    }

    if (error.message) {
      return error.message;
    }
  }

  if (error instanceof Error) {
    return error.message;
  }

  return "";
}

const base = "detection-datasets";

export async function getDetectionFinetuneConfig(): Promise<DetectionFinetuneConfig> {
  const response = await axios.get<{ config: DetectionFinetuneConfig }>(
    `${base}/config`,
  );

  return response.data.config;
}

export async function listDatasets(): Promise<DatasetSummary[]> {
  const response = await axios.get<{ datasets: DatasetSummary[] }>(base);

  return response.data.datasets;
}

export async function createDataset(
  name: string,
  description: string,
): Promise<Dataset> {
  const response = await axios.post<{ dataset: Dataset }>(base, {
    name,
    description,
  });

  return response.data.dataset;
}

export async function getDataset(datasetId: string): Promise<Dataset> {
  const response = await axios.get<{ dataset: Dataset }>(
    `${base}/${encodeURIComponent(datasetId)}`,
  );

  return response.data.dataset;
}

export async function updateDataset(
  datasetId: string,
  body: { name?: string; description?: string },
): Promise<Dataset> {
  const response = await axios.patch<{ dataset: Dataset }>(
    `${base}/${encodeURIComponent(datasetId)}`,
    body,
  );

  return response.data.dataset;
}

export async function deleteDataset(datasetId: string): Promise<void> {
  await axios.delete(`${base}/${encodeURIComponent(datasetId)}`);
}

export async function getDatasetStats(
  datasetId: string,
): Promise<DatasetStats> {
  const response = await axios.get<{ stats: DatasetStats }>(
    `${base}/${encodeURIComponent(datasetId)}/stats`,
  );

  return response.data.stats;
}

export async function getDatasetSplit(
  datasetId: string,
  ratio: number,
): Promise<DatasetSplit> {
  const response = await axios.get<{ split: DatasetSplit }>(
    `${base}/${encodeURIComponent(datasetId)}/split`,
    { params: { ratio } },
  );

  return response.data.split;
}

// ---- labels ---------------------------------------------------------------

export async function createDatasetLabel(
  datasetId: string,
  name: string,
): Promise<Dataset["labels"][number]> {
  const response = await axios.post<{ label: Dataset["labels"][number] }>(
    `${base}/${encodeURIComponent(datasetId)}/labels`,
    { name },
  );

  return response.data.label;
}

export async function renameDatasetLabel(
  datasetId: string,
  labelId: string,
  name: string,
): Promise<Dataset> {
  const response = await axios.patch<{ dataset: Dataset }>(
    `${base}/${encodeURIComponent(datasetId)}/labels/${encodeURIComponent(labelId)}`,
    { name },
  );

  return response.data.dataset;
}

export async function deleteDatasetLabel(
  datasetId: string,
  labelId: string,
  migrateTo?: string,
): Promise<Dataset> {
  const response = await axios.delete<{ dataset: Dataset }>(
    `${base}/${encodeURIComponent(datasetId)}/labels/${encodeURIComponent(labelId)}`,
    { params: migrateTo ? { migrate_to: migrateTo } : undefined },
  );

  return response.data.dataset;
}

// ---- images ---------------------------------------------------------------

export async function addPausedFrameImage(
  datasetId: string,
  camera: string,
  frameTime: number,
): Promise<DatasetImage> {
  const response = await axios.post<{ image: DatasetImage }>(
    `${base}/${encodeURIComponent(datasetId)}/images/paused-frame`,
    { camera, frame_time: frameTime },
  );

  return response.data.image;
}

export async function addEventImage(
  datasetId: string,
  eventId: string,
): Promise<DatasetImage> {
  const response = await axios.post<{ image: DatasetImage }>(
    `${base}/${encodeURIComponent(datasetId)}/images/event`,
    { event_id: eventId },
  );

  return response.data.image;
}

export async function uploadDatasetImage(
  datasetId: string,
  file: File,
): Promise<DatasetImage> {
  const formData = new FormData();
  formData.append("file", file);

  const response = await axios.post<{ image: DatasetImage }>(
    `${base}/${encodeURIComponent(datasetId)}/images/upload`,
    formData,
    { headers: { "Content-Type": "multipart/form-data" } },
  );

  return response.data.image;
}

/**
 * Load the stored copy of an image as an object URL.
 *
 * The caller owns the returned URL and must revoke it when the image is no
 * longer displayed.
 */
export async function loadDatasetImageUrl(
  datasetId: string,
  imageId: string,
): Promise<string> {
  const response = await axios.get<Blob>(
    `${base}/${encodeURIComponent(datasetId)}/images/${encodeURIComponent(imageId)}/content`,
    { responseType: "blob" },
  );

  return URL.createObjectURL(response.data);
}

export async function deleteDatasetImage(
  datasetId: string,
  imageId: string,
): Promise<Dataset> {
  const response = await axios.delete<{ dataset: Dataset }>(
    `${base}/${encodeURIComponent(datasetId)}/images/${encodeURIComponent(imageId)}`,
  );

  return response.data.dataset;
}

// ---- annotations ----------------------------------------------------------

export type AnnotationBoxInput = {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
};

export async function createAnnotation(
  datasetId: string,
  imageId: string,
  input: AnnotationBoxInput & {
    label_id: string;
    source?: string;
    corrected?: boolean;
  },
): Promise<DatasetAnnotation> {
  const response = await axios.post<{ annotation: DatasetAnnotation }>(
    `${base}/${encodeURIComponent(datasetId)}/images/${encodeURIComponent(imageId)}/annotations`,
    input,
  );

  return response.data.annotation;
}

export async function updateAnnotation(
  datasetId: string,
  imageId: string,
  annotationId: string,
  input: Partial<AnnotationBoxInput> & {
    label_id?: string;
    corrected?: boolean;
  },
): Promise<DatasetAnnotation> {
  const response = await axios.patch<{ annotation: DatasetAnnotation }>(
    `${base}/${encodeURIComponent(datasetId)}/images/${encodeURIComponent(imageId)}/annotations/${encodeURIComponent(annotationId)}`,
    input,
  );

  return response.data.annotation;
}

export async function deleteAnnotation(
  datasetId: string,
  imageId: string,
  annotationId: string,
): Promise<Dataset> {
  const response = await axios.delete<{ dataset: Dataset }>(
    `${base}/${encodeURIComponent(datasetId)}/images/${encodeURIComponent(imageId)}/annotations/${encodeURIComponent(annotationId)}`,
  );

  return response.data.dataset;
}

// ---- unconfirmed candidates ----------------------------------------------

export async function requestDetectionCandidates(
  datasetId: string,
  imageId: string,
  labels?: string[],
): Promise<DatasetCandidateResult> {
  const response = await axios.post<DatasetCandidateResult>(
    `${base}/${encodeURIComponent(datasetId)}/images/${encodeURIComponent(imageId)}/candidates/detect`,
    labels && labels.length > 0 ? { labels } : {},
  );

  return response.data;
}

export async function requestSegmentationCandidates(
  datasetId: string,
  imageId: string,
  prompts: {
    positive_points: DatasetPromptPoint[];
    negative_points: DatasetPromptPoint[];
    box?: DatasetPromptBox | null;
  },
): Promise<DatasetCandidateResult> {
  const response = await axios.post<DatasetCandidateResult>(
    `${base}/${encodeURIComponent(datasetId)}/images/${encodeURIComponent(imageId)}/candidates/segment`,
    prompts,
  );

  return response.data;
}

// ---- sequences ------------------------------------------------------------

export async function createSequence(
  datasetId: string,
  input: {
    name: string;
    image_ids: string[];
    camera?: string;
    source_event_id?: string;
    start_time?: number;
    end_time?: number;
  },
): Promise<DatasetSequence> {
  const response = await axios.post<{ sequence: DatasetSequence }>(
    `${base}/${encodeURIComponent(datasetId)}/sequences`,
    input,
  );

  return response.data.sequence;
}

export async function getSequence(
  datasetId: string,
  sequenceId: string,
): Promise<DatasetSequenceDetail> {
  const response = await axios.get<DatasetSequenceDetail>(
    `${base}/${encodeURIComponent(datasetId)}/sequences/${encodeURIComponent(sequenceId)}`,
  );

  return response.data;
}

export async function deleteSequence(
  datasetId: string,
  sequenceId: string,
): Promise<Dataset> {
  const response = await axios.delete<{ dataset: Dataset }>(
    `${base}/${encodeURIComponent(datasetId)}/sequences/${encodeURIComponent(sequenceId)}`,
  );

  return response.data.dataset;
}

// ---- versions -------------------------------------------------------------

export async function createVersion(
  datasetId: string,
  name: string,
): Promise<DatasetVersionSummary> {
  const response = await axios.post<{ version: DatasetVersionSummary }>(
    `${base}/${encodeURIComponent(datasetId)}/versions`,
    { name },
  );

  return response.data.version;
}

export async function listVersions(
  datasetId: string,
): Promise<DatasetVersionSummary[]> {
  const response = await axios.get<{ versions: DatasetVersionSummary[] }>(
    `${base}/${encodeURIComponent(datasetId)}/versions`,
  );

  return response.data.versions;
}

export async function getVersion(
  datasetId: string,
  versionId: string,
): Promise<DatasetVersionDetail> {
  const response = await axios.get<DatasetVersionDetail>(
    `${base}/${encodeURIComponent(datasetId)}/versions/${encodeURIComponent(versionId)}`,
  );

  return response.data;
}

export async function getVersionSplit(
  datasetId: string,
  versionId: string,
  ratio: number,
): Promise<DatasetSplit> {
  const response = await axios.get<{ split: DatasetSplit }>(
    `${base}/${encodeURIComponent(datasetId)}/versions/${encodeURIComponent(versionId)}/split`,
    { params: { ratio } },
  );

  return response.data.split;
}

export async function deleteVersion(
  datasetId: string,
  versionId: string,
): Promise<void> {
  await axios.delete(
    `${base}/${encodeURIComponent(datasetId)}/versions/${encodeURIComponent(versionId)}`,
  );
}

// ---- exports --------------------------------------------------------------

export async function createExport(
  datasetId: string,
  versionId: string,
  format: DatasetExportFormat,
  splitRatio?: number,
): Promise<DatasetExport> {
  const response = await axios.post<{ export: DatasetExport }>(
    `${base}/${encodeURIComponent(datasetId)}/versions/${encodeURIComponent(versionId)}/exports`,
    {
      format,
      ...(splitRatio === undefined ? {} : { split_ratio: splitRatio }),
    },
  );

  return response.data.export;
}

export async function listExports(
  datasetId?: string,
): Promise<DatasetExport[]> {
  const response = await axios.get<{ exports: DatasetExport[] }>(
    `${base}/exports`,
    { params: datasetId ? { dataset_id: datasetId } : undefined },
  );

  return response.data.exports;
}

export async function deleteExport(exportId: string): Promise<void> {
  await axios.delete(`${base}/exports/${encodeURIComponent(exportId)}`);
}

/** Download the archive of a stored export. */
export async function downloadExport(exportId: string): Promise<Blob> {
  const response = await axios.get<Blob>(
    `${base}/exports/${encodeURIComponent(exportId)}/download`,
    { responseType: "blob" },
  );

  return response.data;
}
