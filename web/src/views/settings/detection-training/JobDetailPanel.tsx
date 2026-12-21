import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuCircleStop, LuPlay, LuRocket, LuTrash2 } from "react-icons/lu";
import { toast } from "sonner";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  cancelTrainingJob,
  createTrainingEvaluation,
  deleteTrainingArtifact,
  getTrainingTelemetry,
  listTrainingEvaluations,
  publishTrainingArtifact,
  retrainTrainingJob,
} from "@/api/detectionTraining";
import { getDetectionDatasetErrorMessage } from "@/api/detectionDatasets";
import { useWsMessageSubscribe } from "@/api/ws";
import type {
  TrainingEvaluation,
  TrainingJob,
  TrainingTelemetryEvent,
} from "@/types/detectionTraining";

type JobDetailPanelProps = {
  job: TrainingJob;
  onChanged: () => void;
};

const TELEMETRY_TOPIC = "detection_training_telemetry";

function readText(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function formatNumber(value: unknown): string {
  return typeof value === "number" && Number.isFinite(value)
    ? value.toFixed(4)
    : "-";
}

export default function JobDetailPanel({
  job,
  onChanged,
}: JobDetailPanelProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const [events, setEvents] = useState<TrainingTelemetryEvent[]>([]);
  const [evaluations, setEvaluations] = useState<TrainingEvaluation[]>([]);
  const [selectedReportId, setSelectedReportId] = useState("");
  const [confidence, setConfidence] = useState("0.5");
  const [iou, setIou] = useState("0.5");
  const [publishedModelId, setPublishedModelId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const terminal = job.state !== "queued" && job.state !== "running";

  const loadHistory = useCallback(() => {
    getTrainingTelemetry(job.job_id)
      .then((history) => setEvents(history))
      .catch((historyError: unknown) =>
        setError(getDetectionDatasetErrorMessage(historyError)),
      );
  }, [job.job_id]);

  const loadEvaluations = useCallback(() => {
    listTrainingEvaluations(job.job_id)
      .then((reports) => setEvaluations(reports))
      .catch((listError: unknown) =>
        setError(getDetectionDatasetErrorMessage(listError)),
      );
  }, [job.job_id]);

  useEffect(() => {
    setSelectedReportId("");
    setPublishedModelId(null);
    setError(null);
  }, [job.job_id]);

  useEffect(() => {
    loadHistory();
    loadEvaluations();
  }, [loadEvaluations, loadHistory, job.state, job.ended_at]);

  useWsMessageSubscribe((message) => {
    if (message.topic !== TELEMETRY_TOPIC) {
      return;
    }

    let payload: unknown = message.payload;

    if (typeof payload === "string") {
      try {
        payload = JSON.parse(payload);
      } catch {
        return;
      }
    }

    if (
      typeof payload !== "object" ||
      payload === null ||
      (payload as { job_id?: unknown }).job_id !== job.job_id
    ) {
      return;
    }

    const event = payload as TrainingTelemetryEvent;
    setEvents((current) => {
      if (current.some((entry) => entry.sequence === event.sequence)) {
        return current;
      }

      return [...current, event].sort((a, b) => a.sequence - b.sequence);
    });
  });

  const latest = events.length > 0 ? events[events.length - 1] : null;
  const progressValue = useMemo(() => {
    if (!latest) {
      return 0;
    }

    const total = latest.total_epochs ?? Number(job.params.epochs ?? 0);

    if (!total || total <= 0) {
      return 0;
    }

    return Math.min(100, Math.round((latest.epoch / total) * 100));
  }, [job.params.epochs, latest]);

  const run = async (action: () => Promise<unknown>, successKey: string) => {
    setBusy(true);
    setError(null);

    try {
      await action();
      toast.success(t(successKey));
      onChanged();
      return true;
    } catch (actionError: unknown) {
      setError(getDetectionDatasetErrorMessage(actionError));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const handleEvaluate = async () => {
    const confidenceValue = Number(confidence);
    const iouValue = Number(iou);

    if (
      !Number.isFinite(confidenceValue) ||
      confidenceValue < 0 ||
      confidenceValue > 1
    ) {
      setError(
        t("detectionTraining.job.thresholdInvalid", {
          name: t("detectionTraining.job.confidence"),
          value: confidence,
        }),
      );
      return;
    }

    if (!Number.isFinite(iouValue) || iouValue < 0 || iouValue > 1) {
      setError(
        t("detectionTraining.job.thresholdInvalid", {
          name: t("detectionTraining.job.iou"),
          value: iou,
        }),
      );
      return;
    }

    const created = await run(
      () =>
        createTrainingEvaluation(job.job_id, {
          confidence_threshold: confidenceValue,
          iou_threshold: iouValue,
        }),
      "detectionTraining.job.evaluated",
    );

    if (created) {
      loadEvaluations();
    }
  };

  const handlePublish = async () => {
    if (!selectedReportId) {
      setError(t("detectionTraining.job.reportRequired"));
      return;
    }

    setBusy(true);
    setError(null);

    try {
      const model = await publishTrainingArtifact(job.job_id, selectedReportId);
      setPublishedModelId(model.model_id);
      toast.success(t("detectionTraining.job.published"));
      onChanged();
    } catch (publishError: unknown) {
      setError(getDetectionDatasetErrorMessage(publishError));
    } finally {
      setBusy(false);
    }
  };

  const baseModelName =
    readText(job.base_model.name) ?? readText(job.base_model.id);

  return (
    <div className="flex flex-col gap-4">
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionTraining.job.title", { id: job.job_id.slice(0, 8) })}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2 text-sm">
          <div className="flex flex-wrap gap-2">
            <Badge variant="outline">
              {t(`detectionTraining.job.state.${job.state}`)}
            </Badge>
            {job.blocked ? (
              <Badge variant="destructive">
                {t("detectionTraining.job.blocked")}
              </Badge>
            ) : null}
            <Badge variant="secondary">{job.device}</Badge>
          </div>
          <span>
            {t("detectionTraining.job.dataset", {
              dataset: job.dataset_id.slice(0, 8),
              version: job.version_name || job.version_id.slice(0, 8),
            })}
          </span>
          <span>
            {t("detectionTraining.job.baseModel", {
              name: baseModelName ?? t("detectionTraining.job.unknown"),
            })}
          </span>
          <span>
            {t("detectionTraining.job.params", {
              epochs: String(job.params.epochs ?? "-"),
              batch: String(job.params.batch_size ?? "-"),
              size: String(job.params.input_size ?? "-"),
              rate: String(job.params.learning_rate ?? "-"),
            })}
          </span>
          {job.end_reason ? (
            <span>
              {t("detectionTraining.job.endReason", { reason: job.end_reason })}
            </span>
          ) : null}
          {job.queue_reason ? (
            <span>
              {t("detectionTraining.job.queueReason", {
                reason: job.queue_reason,
              })}
            </span>
          ) : null}
          {job.cancelled_at ? (
            <span>
              {t("detectionTraining.job.cancelled", {
                at: job.cancelled_at,
                by: job.cancelled_by ?? t("detectionTraining.job.unknown"),
              })}
            </span>
          ) : null}

          <div className="flex flex-wrap gap-2">
            {!terminal ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="text-destructive hover:text-destructive"
                disabled={busy}
                onClick={() => {
                  void run(
                    () => cancelTrainingJob(job.job_id),
                    "detectionTraining.job.cancelledToast",
                  );
                }}
              >
                <LuCircleStop />
                {t("detectionTraining.job.cancel")}
              </Button>
            ) : (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => {
                  void run(
                    () => retrainTrainingJob(job.job_id),
                    "detectionTraining.job.retrained",
                  );
                }}
              >
                <LuPlay />
                {t("detectionTraining.job.retrain")}
              </Button>
            )}
          </div>
        </CardContent>
      </Card>

      {job.preflight.length > 0 ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              {t("detectionTraining.job.preflightTitle")}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-1 text-sm">
            {job.preflight.map((check) => (
              <div key={check.name} className="flex flex-wrap gap-2">
                <Badge variant={check.ok ? "outline" : "destructive"}>
                  {check.name}
                </Badge>
                <span>{check.message}</span>
              </div>
            ))}
          </CardContent>
        </Card>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionTraining.job.telemetryTitle")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2 text-sm">
          <Progress value={progressValue} />
          {latest ? (
            <span>
              {t("detectionTraining.job.progress", {
                epoch: latest.epoch,
                total: latest.total_epochs ?? Number(job.params.epochs ?? 0),
                loss: formatNumber(latest.loss),
              })}
            </span>
          ) : (
            <span className="text-muted-foreground">
              {t("detectionTraining.job.noTelemetry")}
            </span>
          )}
          {latest
            ? Object.entries(latest.metrics).map(([key, value]) => (
                <span key={key} className="text-xs text-muted-foreground">
                  {key}: {formatNumber(value)}
                </span>
              ))
            : null}
          <span className="text-xs text-muted-foreground">
            {t("detectionTraining.job.eventCount", { count: events.length })}
          </span>
        </CardContent>
      </Card>

      {job.artifact ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              {t("detectionTraining.job.artifactTitle")}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-2 text-sm">
            <span>
              {t("detectionTraining.job.artifactFormat", {
                format: job.artifact.format,
                file: job.artifact.model_file,
              })}
            </span>
            <span className="break-all">
              {t("detectionTraining.job.artifactDigest", {
                digest: job.artifact.digest,
              })}
            </span>
            <span>
              {t("detectionTraining.job.artifactSize", {
                size: job.artifact.total_size,
                exported: job.artifact.exported_at,
              })}
            </span>
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="text-destructive hover:text-destructive"
                disabled={busy}
                onClick={() => {
                  void run(
                    () => deleteTrainingArtifact(job.job_id),
                    "detectionTraining.job.artifactDeleted",
                  );
                }}
              >
                <LuTrash2 />
                {t("detectionTraining.job.deleteArtifact")}
              </Button>
            </div>
          </CardContent>
        </Card>
      ) : null}

      {job.artifact_deleted_at ? (
        <Alert>
          <AlertDescription>
            {t("detectionTraining.job.artifactDeletedAt", {
              at: job.artifact_deleted_at,
            })}
          </AlertDescription>
        </Alert>
      ) : null}

      {job.state === "completed" && job.artifact ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              {t("detectionTraining.job.evaluationTitle")}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <Input
                value={confidence}
                onChange={(event) => setConfidence(event.target.value)}
                className="w-32"
                inputMode="decimal"
                aria-label={t("detectionTraining.job.confidence")}
              />
              <Input
                value={iou}
                onChange={(event) => setIou(event.target.value)}
                className="w-32"
                inputMode="decimal"
                aria-label={t("detectionTraining.job.iou")}
              />
              <Button
                type="button"
                size="sm"
                disabled={busy}
                onClick={() => {
                  void handleEvaluate();
                }}
              >
                {t("detectionTraining.job.runEvaluation")}
              </Button>
            </div>

            {evaluations.length === 0 ? (
              <span className="text-muted-foreground">
                {t("detectionTraining.job.noEvaluations")}
              </span>
            ) : null}

            <Select
              value={selectedReportId}
              onValueChange={setSelectedReportId}
            >
              <SelectTrigger className="w-96">
                <SelectValue
                  placeholder={t("detectionTraining.job.selectReport")}
                />
              </SelectTrigger>
              <SelectContent>
                {evaluations.map((evaluation) => (
                  <SelectItem
                    key={evaluation.report_id}
                    value={evaluation.report_id}
                  >
                    {evaluation.created_at},{" "}
                    {formatNumber(evaluation.report.overall?.micro?.f1)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            {evaluations
              .filter((evaluation) => evaluation.report_id === selectedReportId)
              .map((evaluation) => (
                <div key={evaluation.report_id} className="flex flex-col gap-1">
                  <span>
                    {t("detectionTraining.job.reportMetrics", {
                      precision: formatNumber(
                        evaluation.report.overall?.micro?.precision,
                      ),
                      recall: formatNumber(
                        evaluation.report.overall?.micro?.recall,
                      ),
                      f1: formatNumber(evaluation.report.overall?.micro?.f1),
                      map50: formatNumber(evaluation.report.map?.map_50),
                      map5095: formatNumber(evaluation.report.map?.map_50_95),
                    })}
                  </span>
                  <span className="break-all text-xs text-muted-foreground">
                    {t("detectionTraining.job.reportDigest", {
                      digest: evaluation.artifact_digest,
                    })}
                  </span>
                </div>
              ))}

            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                size="sm"
                disabled={busy || !selectedReportId}
                onClick={() => {
                  void handlePublish();
                }}
              >
                <LuRocket />
                {t("detectionTraining.job.publish")}
              </Button>
              {publishedModelId ? (
                <span className="text-xs text-muted-foreground">
                  {t("detectionTraining.job.publishedHint", {
                    model: publishedModelId,
                  })}
                </span>
              ) : null}
            </div>
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}
