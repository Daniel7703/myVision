/**
 * Client for the detection fine-tune job API.
 *
 * Jobs, telemetry and evaluations are administrator only, and publishing an
 * artifact goes through the model manager so the artifact is validated exactly
 * like an uploaded model.
 */

import axios from "axios";

import type { DetectionModelAsset } from "@/types/detectionModels";
import type {
  TrainingBaseModel,
  TrainingConfig,
  TrainingEvaluation,
  TrainingJob,
  TrainingParameterRanges,
  TrainingSubmitInput,
  TrainingTelemetryEvent,
} from "@/types/detectionTraining";

const base = "detection-training";

export async function getTrainingConfig(): Promise<{
  config: TrainingConfig;
  parameterRanges: TrainingParameterRanges;
}> {
  const response = await axios.get<{
    config: TrainingConfig;
    parameter_ranges: TrainingParameterRanges;
  }>(`${base}/config`);

  return {
    config: response.data.config,
    parameterRanges: response.data.parameter_ranges,
  };
}

export async function listBaseModels(): Promise<TrainingBaseModel[]> {
  const response = await axios.get<{ base_models: TrainingBaseModel[] }>(
    `${base}/base-models`,
  );

  return response.data.base_models;
}

export async function submitTrainingJob(
  input: TrainingSubmitInput,
): Promise<TrainingJob> {
  const response = await axios.post<{ job: TrainingJob }>(
    `${base}/jobs`,
    input,
  );

  return response.data.job;
}

export async function listTrainingJobs(): Promise<TrainingJob[]> {
  const response = await axios.get<{ jobs: TrainingJob[] }>(`${base}/jobs`);

  return response.data.jobs;
}

export async function getTrainingJob(jobId: string): Promise<TrainingJob> {
  const response = await axios.get<{ job: TrainingJob }>(
    `${base}/jobs/${encodeURIComponent(jobId)}`,
  );

  return response.data.job;
}

export async function getTrainingTelemetry(
  jobId: string,
): Promise<TrainingTelemetryEvent[]> {
  const response = await axios.get<{ events: TrainingTelemetryEvent[] }>(
    `${base}/jobs/${encodeURIComponent(jobId)}/telemetry`,
  );

  return response.data.events;
}

export async function cancelTrainingJob(jobId: string): Promise<TrainingJob> {
  const response = await axios.post<{ job: TrainingJob }>(
    `${base}/jobs/${encodeURIComponent(jobId)}/cancel`,
  );

  return response.data.job;
}

export async function retrainTrainingJob(jobId: string): Promise<TrainingJob> {
  const response = await axios.post<{ job: TrainingJob }>(
    `${base}/jobs/${encodeURIComponent(jobId)}/retrain`,
  );

  return response.data.job;
}

export async function deleteTrainingArtifact(
  jobId: string,
): Promise<TrainingJob> {
  const response = await axios.delete<{ job: TrainingJob }>(
    `${base}/jobs/${encodeURIComponent(jobId)}/artifact`,
  );

  return response.data.job;
}

export async function createTrainingEvaluation(
  jobId: string,
  thresholds: { confidence_threshold: number; iou_threshold: number },
): Promise<TrainingEvaluation> {
  const response = await axios.post<{ evaluation: TrainingEvaluation }>(
    `${base}/jobs/${encodeURIComponent(jobId)}/evaluations`,
    thresholds,
  );

  return response.data.evaluation;
}

export async function listTrainingEvaluations(
  jobId: string,
): Promise<TrainingEvaluation[]> {
  const response = await axios.get<{ evaluations: TrainingEvaluation[] }>(
    `${base}/jobs/${encodeURIComponent(jobId)}/evaluations`,
  );

  return response.data.evaluations;
}

export async function getTrainingEvaluation(
  jobId: string,
  reportId: string,
): Promise<TrainingEvaluation> {
  const response = await axios.get<{ evaluation: TrainingEvaluation }>(
    `${base}/jobs/${encodeURIComponent(jobId)}/evaluations/${encodeURIComponent(reportId)}`,
  );

  return response.data.evaluation;
}

/**
 * Publish the artifact of a finished job as a model asset.
 *
 * The request must reference an evaluation report of the same artifact. The
 * published asset is returned as a catalog entry, which is assigned to
 * cameras through the existing model management page.
 */
export async function publishTrainingArtifact(
  jobId: string,
  reportId: string,
): Promise<DetectionModelAsset> {
  const response = await axios.post<{ model: DetectionModelAsset }>(
    `models/training-artifacts/${encodeURIComponent(jobId)}/publish`,
    { report_id: reportId },
  );

  return response.data.model;
}
