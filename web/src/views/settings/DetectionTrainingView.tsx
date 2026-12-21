import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuSend } from "react-icons/lu";
import useSWR from "swr";
import { toast } from "sonner";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { getDetectionDatasetErrorMessage } from "@/api/detectionDatasets";
import { submitTrainingJob } from "@/api/detectionTraining";
import { useIsAdmin } from "@/hooks/use-is-admin";
import JobDetailPanel from "./detection-training/JobDetailPanel";
import type {
  DatasetSummary,
  DatasetVersionSummary,
} from "@/types/detectionDatasets";
import type {
  TrainingBaseModel,
  TrainingConfig,
  TrainingJob,
  TrainingParameterRanges,
} from "@/types/detectionTraining";

export default function DetectionTrainingView() {
  const { t } = useTranslation(["views/settings", "common"]);
  const isAdmin = useIsAdmin();

  const [datasetId, setDatasetId] = useState("");
  const [versionId, setVersionId] = useState("");
  const [baseModel, setBaseModel] = useState("");
  const [epochs, setEpochs] = useState("10");
  const [batchSize, setBatchSize] = useState("8");
  const [inputSize, setInputSize] = useState("640");
  const [learningRate, setLearningRate] = useState("0.001");
  const [device, setDevice] = useState("cpu");
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const { data: jobsResponse, mutate: mutateJobs } = useSWR<{
    jobs: TrainingJob[];
  }>(isAdmin ? "detection-training/jobs" : null, { refreshInterval: 5000 });
  const { data: configResponse } = useSWR<{
    config: TrainingConfig;
    parameter_ranges: TrainingParameterRanges;
  }>(isAdmin ? "detection-training/config" : null);
  const { data: baseModelsResponse } = useSWR<{
    base_models: TrainingBaseModel[];
  }>(isAdmin ? "detection-training/base-models" : null);
  const { data: datasetsResponse } = useSWR<{ datasets: DatasetSummary[] }>(
    isAdmin ? "detection-datasets" : null,
  );
  const { data: versionsResponse } = useSWR<{
    versions: DatasetVersionSummary[];
  }>(isAdmin && datasetId ? `detection-datasets/${datasetId}/versions` : null);

  const versions = useMemo(
    () => versionsResponse?.versions ?? [],
    [versionsResponse],
  );

  useEffect(() => {
    if (!versions.some((version) => version.version_id === versionId)) {
      setVersionId(versions[0]?.version_id ?? "");
    }
  }, [versionId, versions]);

  const devices = useMemo(() => {
    const configured = configResponse?.config.devices ?? [];

    return Array.from(new Set(["cpu", ...configured]));
  }, [configResponse]);

  const selectedJob = useMemo(
    () =>
      (jobsResponse?.jobs ?? []).find((job) => job.job_id === selectedJobId) ??
      null,
    [jobsResponse, selectedJobId],
  );

  if (!isAdmin) {
    return (
      <Alert>
        <AlertTitle>{t("detectionTraining.adminOnlyTitle")}</AlertTitle>
        <AlertDescription>
          {t("detectionTraining.adminOnlyDescription")}
        </AlertDescription>
      </Alert>
    );
  }

  const validateParams = () => {
    const ranges = configResponse?.parameter_ranges;
    const entries: [string, string][] = [
      ["epochs", epochs],
      ["batch_size", batchSize],
      ["input_size", inputSize],
      ["learning_rate", learningRate],
    ];

    for (const [name, raw] of entries) {
      const range = ranges?.[name];
      const value = Number(raw);

      if (!range) {
        continue;
      }

      if (!Number.isFinite(value) || value < range.min || value > range.max) {
        return t("detectionTraining.submit.rangeError", {
          name: t(`detectionTraining.submit.param.${name}`),
          min: range.min,
          max: range.max,
          value: raw,
        });
      }

      if (range.stride && value % range.stride !== 0) {
        return t("detectionTraining.submit.strideError", {
          name: t(`detectionTraining.submit.param.${name}`),
          stride: range.stride,
          value: raw,
        });
      }
    }

    return null;
  };

  const handleSubmit = async () => {
    const validationError = validateParams();

    if (validationError) {
      setError(validationError);
      return;
    }

    setBusy(true);
    setError(null);

    try {
      const job = await submitTrainingJob({
        dataset_id: datasetId,
        version_id: versionId,
        base_model: baseModel,
        params: {
          epochs: Number(epochs),
          batch_size: Number(batchSize),
          input_size: Number(inputSize),
          learning_rate: Number(learningRate),
          device,
        },
      });
      toast.success(t("detectionTraining.submit.submitted"));
      setSelectedJobId(job.job_id);
      void mutateJobs();
    } catch (submitError: unknown) {
      setError(getDetectionDatasetErrorMessage(submitError));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <span className="text-lg font-medium">
          {t("detectionTraining.title")}
        </span>
        <span className="text-sm text-muted-foreground">
          {t("detectionTraining.description")}
        </span>
      </div>

      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}

      {configResponse ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              {t("detectionTraining.limitsTitle")}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2">
            <Badge variant="outline">
              {t("detectionTraining.maxConcurrentJobs", {
                value: configResponse.config.max_concurrent_jobs ?? "-",
              })}
            </Badge>
            <Badge variant="outline">
              {t("detectionTraining.maxWallClock", {
                value: configResponse.config.max_wall_clock_seconds ?? "-",
              })}
            </Badge>
            <Badge variant="outline">
              {t("detectionTraining.workspaceMaxBytes", {
                value: configResponse.config.workspace_max_bytes ?? "-",
              })}
            </Badge>
            <Badge variant="outline">
              {t("detectionTraining.artifactMaxBytes", {
                value: configResponse.config.artifact_max_bytes ?? "-",
              })}
            </Badge>
          </CardContent>
        </Card>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionTraining.submit.title")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <Select value={datasetId} onValueChange={setDatasetId}>
              <SelectTrigger className="w-64">
                <SelectValue
                  placeholder={t("detectionTraining.submit.dataset")}
                />
              </SelectTrigger>
              <SelectContent>
                {(datasetsResponse?.datasets ?? []).map((dataset) => (
                  <SelectItem
                    key={dataset.dataset_id}
                    value={dataset.dataset_id}
                  >
                    {dataset.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            <Select value={versionId} onValueChange={setVersionId}>
              <SelectTrigger className="w-64">
                <SelectValue
                  placeholder={t("detectionTraining.submit.version")}
                />
              </SelectTrigger>
              <SelectContent>
                {versions.map((version) => (
                  <SelectItem
                    key={version.version_id}
                    value={version.version_id}
                  >
                    {version.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            <Select value={baseModel} onValueChange={setBaseModel}>
              <SelectTrigger className="w-64">
                <SelectValue
                  placeholder={t("detectionTraining.submit.baseModel")}
                />
              </SelectTrigger>
              <SelectContent>
                {(baseModelsResponse?.base_models ?? []).map((model) => (
                  <SelectItem key={model.id} value={model.id}>
                    {model.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <label className="flex flex-col text-xs text-muted-foreground">
              {t("detectionTraining.submit.param.epochs")}
              <Input
                value={epochs}
                onChange={(event) => setEpochs(event.target.value)}
                className="w-32"
                inputMode="numeric"
              />
            </label>
            <label className="flex flex-col text-xs text-muted-foreground">
              {t("detectionTraining.submit.param.batch_size")}
              <Input
                value={batchSize}
                onChange={(event) => setBatchSize(event.target.value)}
                className="w-32"
                inputMode="numeric"
              />
            </label>
            <label className="flex flex-col text-xs text-muted-foreground">
              {t("detectionTraining.submit.param.input_size")}
              <Input
                value={inputSize}
                onChange={(event) => setInputSize(event.target.value)}
                className="w-32"
                inputMode="numeric"
              />
            </label>
            <label className="flex flex-col text-xs text-muted-foreground">
              {t("detectionTraining.submit.param.learning_rate")}
              <Input
                value={learningRate}
                onChange={(event) => setLearningRate(event.target.value)}
                className="w-32"
                inputMode="decimal"
              />
            </label>
            <label className="flex flex-col text-xs text-muted-foreground">
              {t("detectionTraining.submit.param.device")}
              <Select value={device} onValueChange={setDevice}>
                <SelectTrigger className="w-40">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {devices.map((entry) => (
                    <SelectItem key={entry} value={entry}>
                      {entry}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>
          </div>

          <Button
            type="button"
            className="w-fit"
            disabled={busy || !datasetId || !versionId || !baseModel}
            onClick={() => {
              void handleSubmit();
            }}
          >
            <LuSend />
            {t("detectionTraining.submit.submit")}
          </Button>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionTraining.jobsTitle")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          {(jobsResponse?.jobs.length ?? 0) === 0 ? (
            <span className="text-sm text-muted-foreground">
              {t("detectionTraining.noJobs")}
            </span>
          ) : null}
          {(jobsResponse?.jobs ?? []).map((job) => (
            <div
              key={job.job_id}
              className="flex flex-wrap items-center justify-between gap-2 rounded border p-2"
            >
              <div className="flex flex-col">
                <span className="text-sm font-medium">
                  {job.version_name || job.version_id.slice(0, 8)}
                </span>
                <span className="text-xs text-muted-foreground">
                  {job.submitted_at}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <Badge variant="outline">
                  {t(`detectionTraining.job.state.${job.state}`)}
                </Badge>
                <Button
                  type="button"
                  size="sm"
                  variant={job.job_id === selectedJobId ? "default" : "outline"}
                  onClick={() => setSelectedJobId(job.job_id)}
                >
                  {t("detectionTraining.openJob")}
                </Button>
              </div>
            </div>
          ))}
        </CardContent>
      </Card>

      {selectedJob ? (
        <JobDetailPanel job={selectedJob} onChanged={() => void mutateJobs()} />
      ) : null}
    </div>
  );
}
