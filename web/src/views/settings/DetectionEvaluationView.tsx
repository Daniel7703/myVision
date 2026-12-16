import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuDownload, LuPlay } from "react-icons/lu";

import {
  getDetectionEvaluationError,
  runDetectionEvaluation,
} from "@/api/detectionEvaluation";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { Button } from "@/components/ui/button";
import Heading from "@/components/ui/heading";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import { Switch } from "@/components/ui/switch";
import type {
  DetectionEvaluationError,
  DetectionEvaluationFormat,
  DetectionEvaluationResponse,
} from "@/types/detectionEvaluation";

function formatMetric(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

function downloadTextFile(
  filename: string,
  content: string,
  contentType: string,
) {
  const blob = new Blob([content], { type: contentType });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function FileField({
  id,
  label,
  accept,
  fileName,
  onChange,
}: {
  id: string;
  label: string;
  accept: string;
  fileName?: string;
  onChange: (file: File | null) => void;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <input
        id={id}
        type="file"
        accept={accept}
        className="cursor-pointer text-sm text-muted-foreground file:mr-3 file:cursor-pointer file:rounded-md file:border file:border-input file:bg-secondary file:px-3 file:py-1.5 file:text-sm file:font-medium file:text-secondary-foreground"
        onChange={(event) => onChange(event.target.files?.[0] ?? null)}
      />
      {fileName ? (
        <span className="text-xs text-muted-foreground">{fileName}</span>
      ) : null}
    </div>
  );
}

export default function DetectionEvaluationView() {
  const { t } = useTranslation(["views/settings", "common"]);
  const [format, setFormat] = useState<DetectionEvaluationFormat>("yolo");
  const [imagesZip, setImagesZip] = useState<File | null>(null);
  const [labelsZip, setLabelsZip] = useState<File | null>(null);
  const [classesFile, setClassesFile] = useState<File | null>(null);
  const [annotationsFile, setAnnotationsFile] = useState<File | null>(null);
  const [predictionsFile, setPredictionsFile] = useState<File | null>(null);
  const [confidenceThreshold, setConfidenceThreshold] = useState("0.5");
  const [iouThreshold, setIouThreshold] = useState("0.5");
  const [generateOverlays, setGenerateOverlays] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<DetectionEvaluationError | null>(null);
  const [result, setResult] = useState<DetectionEvaluationResponse | null>(
    null,
  );

  useEffect(() => {
    document.title = t("documentTitle.detectionEvaluation");
  }, [t]);

  const canRun =
    !loading &&
    imagesZip !== null &&
    predictionsFile !== null &&
    (format === "yolo"
      ? labelsZip !== null && classesFile !== null
      : annotationsFile !== null);

  async function handleRun(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canRun || !imagesZip || !predictionsFile) {
      return;
    }

    setLoading(true);
    setError(null);
    setResult(null);
    try {
      const response = await runDetectionEvaluation({
        format,
        imagesZip,
        labelsZip: labelsZip ?? undefined,
        classesFile: classesFile ?? undefined,
        annotationsFile: annotationsFile ?? undefined,
        predictionsFile,
        confidenceThreshold: Number(confidenceThreshold),
        iouThreshold: Number(iouThreshold),
        generateOverlays,
      });
      setResult(response);
    } catch (requestError) {
      setError(getDetectionEvaluationError(requestError));
    } finally {
      setLoading(false);
    }
  }

  const report = result?.report;
  const apByLabel = new Map(
    report?.map.per_class.map((item) => [item.label, item]) ?? [],
  );

  return (
    <div className="flex size-full flex-col gap-4 overflow-y-auto p-4 lg:p-6">
      <div className="flex flex-col gap-1">
        <Heading as="h3">{t("detectionEvaluation.title")}</Heading>
        <p className="text-sm text-muted-foreground">
          {t("detectionEvaluation.description")}
        </p>
      </div>

      <form
        onSubmit={handleRun}
        className="flex flex-col gap-4 rounded-lg border border-secondary p-4"
      >
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="detection-evaluation-format">
            {t("detectionEvaluation.format")}
          </Label>
          <select
            id="detection-evaluation-format"
            className="h-9 rounded-md border border-input bg-background px-3 text-sm"
            value={format}
            onChange={(event) =>
              setFormat(event.target.value as DetectionEvaluationFormat)
            }
          >
            <option value="yolo">{t("detectionEvaluation.formatYolo")}</option>
            <option value="coco">{t("detectionEvaluation.formatCoco")}</option>
          </select>
          <p className="text-xs text-muted-foreground">
            {format === "yolo"
              ? t("detectionEvaluation.formatHintYolo")
              : t("detectionEvaluation.formatHintCoco")}
          </p>
        </div>

        <div className="grid gap-3 md:grid-cols-2">
          <FileField
            id="detection-evaluation-images"
            label={t("detectionEvaluation.imagesArchive")}
            accept=".zip,application/zip"
            fileName={imagesZip?.name}
            onChange={setImagesZip}
          />
          {format === "yolo" ? (
            <>
              <FileField
                id="detection-evaluation-labels"
                label={t("detectionEvaluation.labelsArchive")}
                accept=".zip,application/zip"
                fileName={labelsZip?.name}
                onChange={setLabelsZip}
              />
              <FileField
                id="detection-evaluation-classes"
                label={t("detectionEvaluation.classesFile")}
                accept=".txt,text/plain"
                fileName={classesFile?.name}
                onChange={setClassesFile}
              />
            </>
          ) : (
            <FileField
              id="detection-evaluation-annotations"
              label={t("detectionEvaluation.annotationsFile")}
              accept=".json,application/json"
              fileName={annotationsFile?.name}
              onChange={setAnnotationsFile}
            />
          )}
          <FileField
            id="detection-evaluation-predictions"
            label={t("detectionEvaluation.predictionsFile")}
            accept=".json,application/json"
            fileName={predictionsFile?.name}
            onChange={setPredictionsFile}
          />
        </div>
        <p className="text-xs text-muted-foreground">
          {t("detectionEvaluation.predictionsHint")}
        </p>

        <div className="grid gap-3 md:grid-cols-2">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="detection-evaluation-confidence">
              {t("detectionEvaluation.confidenceThreshold")}
            </Label>
            <input
              id="detection-evaluation-confidence"
              type="number"
              min={0}
              max={1}
              step={0.05}
              value={confidenceThreshold}
              className="h-9 rounded-md border border-input bg-background px-3 text-sm"
              onChange={(event) => setConfidenceThreshold(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="detection-evaluation-iou">
              {t("detectionEvaluation.iouThreshold")}
            </Label>
            <input
              id="detection-evaluation-iou"
              type="number"
              min={0}
              max={1}
              step={0.05}
              value={iouThreshold}
              className="h-9 rounded-md border border-input bg-background px-3 text-sm"
              onChange={(event) => setIouThreshold(event.target.value)}
            />
          </div>
        </div>

        <div className="flex items-center justify-between gap-4">
          <div className="flex flex-col gap-0.5">
            <Label htmlFor="detection-evaluation-overlays">
              {t("detectionEvaluation.generateOverlays")}
            </Label>
            <p className="text-xs text-muted-foreground">
              {t("detectionEvaluation.generateOverlaysHint")}
            </p>
          </div>
          <Switch
            id="detection-evaluation-overlays"
            checked={generateOverlays}
            onCheckedChange={setGenerateOverlays}
          />
        </div>

        {error ? (
          <div
            role="alert"
            className="flex flex-col gap-1 rounded-md border border-destructive/50 bg-destructive/10 p-3 text-sm"
          >
            <p className="font-medium text-destructive">
              {error.message ?? t("detectionEvaluation.errorTitle")}
            </p>
            {error.issues.length > 0 ? (
              <ul className="list-disc space-y-1 pl-5 text-destructive">
                {error.issues.map((issue) => (
                  <li key={issue}>{issue}</li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}

        <div className="flex items-center gap-2">
          <Button type="submit" disabled={!canRun}>
            {loading ? (
              <ActivityIndicator className="mr-2 size-4" />
            ) : (
              <LuPlay className="mr-2 size-4" />
            )}
            {loading
              ? t("detectionEvaluation.running")
              : t("detectionEvaluation.run")}
          </Button>
        </div>
      </form>

      {result && report ? (
        <div className="flex flex-col gap-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Heading as="h4">{t("detectionEvaluation.resultsTitle")}</Heading>
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() =>
                  downloadTextFile(
                    "report.json",
                    JSON.stringify(report, null, 2),
                    "application/json",
                  )
                }
              >
                <LuDownload className="mr-2 size-4" />
                {t("detectionEvaluation.downloadJson")}
              </Button>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() =>
                  downloadTextFile(
                    "report.md",
                    result.markdown,
                    "text/markdown",
                  )
                }
              >
                <LuDownload className="mr-2 size-4" />
                {t("detectionEvaluation.downloadMarkdown")}
              </Button>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {[
              {
                label: t("detectionEvaluation.groundTruths"),
                value: report.counts.ground_truths.toString(),
              },
              {
                label: t("detectionEvaluation.predictionsEvaluated"),
                value: `${report.counts.predictions_evaluated} / ${report.counts.predictions_total}`,
              },
              {
                label: t("detectionEvaluation.confusions"),
                value: report.counts.confusions.toString(),
              },
              {
                label: t("detectionEvaluation.map5095"),
                value: formatMetric(report.map.map_50_95),
              },
            ].map((item) => (
              <div
                key={item.label}
                className="rounded-md border border-secondary p-3"
              >
                <p className="text-xs text-muted-foreground">{item.label}</p>
                <p className="text-lg font-semibold">{item.value}</p>
              </div>
            ))}
          </div>

          <div className="grid gap-3 md:grid-cols-2">
            {(["micro", "macro"] as const).map((kind) => (
              <div
                key={kind}
                className="rounded-md border border-secondary p-3"
              >
                <p className="mb-2 text-sm font-medium">
                  {kind === "micro"
                    ? t("detectionEvaluation.micro")
                    : t("detectionEvaluation.macro")}
                </p>
                <div className="grid grid-cols-3 gap-2 text-sm">
                  <div>
                    <p className="text-xs text-muted-foreground">
                      {t("detectionEvaluation.precision")}
                    </p>
                    <p>{formatMetric(report.overall[kind].precision)}</p>
                  </div>
                  <div>
                    <p className="text-xs text-muted-foreground">
                      {t("detectionEvaluation.recall")}
                    </p>
                    <p>{formatMetric(report.overall[kind].recall)}</p>
                  </div>
                  <div>
                    <p className="text-xs text-muted-foreground">
                      {t("detectionEvaluation.f1")}
                    </p>
                    <p>{formatMetric(report.overall[kind].f1)}</p>
                  </div>
                </div>
              </div>
            ))}
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            {[
              {
                label: t("detectionEvaluation.map50"),
                value: report.map.map_50,
              },
              {
                label: t("detectionEvaluation.map75"),
                value: report.map.map_75,
              },
              {
                label: t("detectionEvaluation.map5095"),
                value: report.map.map_50_95,
              },
            ].map((item) => (
              <div
                key={item.label}
                className="rounded-md border border-secondary p-3"
              >
                <p className="text-xs text-muted-foreground">{item.label}</p>
                <p className="text-lg font-semibold">
                  {formatMetric(item.value)}
                </p>
              </div>
            ))}
          </div>

          <Separator />

          <div>
            <Heading as="h4" className="mb-2">
              {t("detectionEvaluation.perClass")}
            </Heading>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-secondary text-xs text-muted-foreground">
                  <tr>
                    <th className="p-2">{t("detectionEvaluation.label")}</th>
                    <th className="p-2">{t("detectionEvaluation.tp")}</th>
                    <th className="p-2">{t("detectionEvaluation.fp")}</th>
                    <th className="p-2">{t("detectionEvaluation.fn")}</th>
                    <th className="p-2">
                      {t("detectionEvaluation.precision")}
                    </th>
                    <th className="p-2">{t("detectionEvaluation.recall")}</th>
                    <th className="p-2">{t("detectionEvaluation.f1")}</th>
                    <th className="p-2">{t("detectionEvaluation.ap50")}</th>
                    <th className="p-2">{t("detectionEvaluation.ap5095")}</th>
                  </tr>
                </thead>
                <tbody>
                  {report.per_class.map((item) => {
                    const averagePrecision = apByLabel.get(item.label);
                    return (
                      <tr
                        key={item.label}
                        className="border-b border-secondary/50"
                      >
                        <td className="p-2 font-medium">{item.label}</td>
                        <td className="p-2">{item.true_positives}</td>
                        <td className="p-2">{item.false_positives}</td>
                        <td className="p-2">{item.false_negatives}</td>
                        <td className="p-2">{formatMetric(item.precision)}</td>
                        <td className="p-2">{formatMetric(item.recall)}</td>
                        <td className="p-2">{formatMetric(item.f1)}</td>
                        <td className="p-2">
                          {averagePrecision
                            ? formatMetric(averagePrecision.ap_50)
                            : "-"}
                        </td>
                        <td className="p-2">
                          {averagePrecision
                            ? formatMetric(averagePrecision.ap_50_95)
                            : "-"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          <div>
            <Heading as="h4" className="mb-2">
              {t("detectionEvaluation.sizeBuckets")}
            </Heading>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-secondary text-xs text-muted-foreground">
                  <tr>
                    <th className="p-2">{t("detectionEvaluation.bucket")}</th>
                    <th className="p-2">
                      {t("detectionEvaluation.groundTruths")}
                    </th>
                    <th className="p-2">{t("detectionEvaluation.tp")}</th>
                    <th className="p-2">{t("detectionEvaluation.fn")}</th>
                    <th className="p-2">{t("detectionEvaluation.fp")}</th>
                    <th className="p-2">{t("detectionEvaluation.recall")}</th>
                  </tr>
                </thead>
                <tbody>
                  {(["small", "medium", "large"] as const).map((name) => {
                    const bucket = report.size_buckets[name];
                    return (
                      <tr key={name} className="border-b border-secondary/50">
                        <td className="p-2 font-medium">
                          {t(`detectionEvaluation.${name}`)}
                        </td>
                        <td className="p-2">{bucket.ground_truths}</td>
                        <td className="p-2">{bucket.true_positives}</td>
                        <td className="p-2">{bucket.false_negatives}</td>
                        <td className="p-2">{bucket.false_positives}</td>
                        <td className="p-2">{formatMetric(bucket.recall)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          <div>
            <Heading as="h4" className="mb-2">
              {t("detectionEvaluation.confusionMatrix")}
            </Heading>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-secondary text-xs text-muted-foreground">
                  <tr>
                    <th className="p-2" />
                    {report.confusion_matrix.column_labels.map((label) => (
                      <th key={label} className="p-2">
                        {label}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {report.confusion_matrix.row_labels.map(
                    (rowLabel, rowIndex) => (
                      <tr
                        key={rowLabel}
                        className="border-b border-secondary/50"
                      >
                        <td className="p-2 font-medium">{rowLabel}</td>
                        {report.confusion_matrix.matrix[rowIndex].map(
                          (value, columnIndex) => (
                            <td
                              key={`${rowLabel}-${report.confusion_matrix.column_labels[columnIndex]}`}
                              className="p-2"
                            >
                              {value}
                            </td>
                          ),
                        )}
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
            </div>
          </div>

          {result.overlays.length > 0 ? (
            <div>
              <Heading as="h4" className="mb-2">
                {t("detectionEvaluation.overlays")}
              </Heading>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {result.overlays.map((overlay) => (
                  <figure
                    key={overlay.path}
                    className="overflow-hidden rounded-md border border-secondary"
                  >
                    <img
                      src={`data:${overlay.content_type};base64,${overlay.data_base64}`}
                      alt={overlay.path}
                      className="w-full object-contain"
                    />
                    <figcaption className="truncate p-2 text-xs text-muted-foreground">
                      {overlay.path}
                    </figcaption>
                  </figure>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
