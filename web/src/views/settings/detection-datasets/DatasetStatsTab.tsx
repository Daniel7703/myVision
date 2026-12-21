import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, AlertDescription } from "@/components/ui/alert";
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
import {
  getDatasetSplit,
  getDetectionDatasetErrorMessage,
  getVersionSplit,
} from "@/api/detectionDatasets";
import type {
  Dataset,
  DatasetSplit,
  DatasetStats,
  DatasetVersionSummary,
} from "@/types/detectionDatasets";

type DatasetStatsTabProps = {
  dataset: Dataset;
  stats?: DatasetStats;
  versions: DatasetVersionSummary[];
};

const CURRENT_SCOPE = "current";

export default function DatasetStatsTab({
  dataset,
  stats,
  versions,
}: DatasetStatsTabProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const [scope, setScope] = useState(CURRENT_SCOPE);
  const [ratio, setRatio] = useState("0.8");
  const [split, setSplit] = useState<DatasetSplit | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSplit = async () => {
    const value = Number(ratio);

    if (!Number.isFinite(value)) {
      setError(t("detectionDatasets.stats.ratioInvalid"));
      return;
    }

    setBusy(true);
    setError(null);

    try {
      setSplit(
        scope === CURRENT_SCOPE
          ? await getDatasetSplit(dataset.dataset_id, value)
          : await getVersionSplit(dataset.dataset_id, scope, value),
      );
    } catch (splitError: unknown) {
      setError(getDetectionDatasetErrorMessage(splitError));
    } finally {
      setBusy(false);
    }
  };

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
            {t("detectionDatasets.stats.title")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          {stats ? (
            <>
              <div className="flex flex-wrap gap-2">
                <Badge variant="outline">
                  {t("detectionDatasets.stats.images", {
                    count: stats.image_count,
                  })}
                </Badge>
                <Badge variant="outline">
                  {t("detectionDatasets.stats.annotatedImages", {
                    count: stats.annotated_image_count,
                  })}
                </Badge>
                <Badge variant="outline">
                  {t("detectionDatasets.stats.annotations", {
                    count: stats.annotation_count,
                  })}
                </Badge>
                <Badge variant="outline">
                  {t("detectionDatasets.stats.sequences", {
                    count: stats.sequence_count,
                  })}
                </Badge>
              </div>

              <div className="flex flex-col gap-1">
                <span className="text-sm font-medium">
                  {t("detectionDatasets.stats.labels")}
                </span>
                {stats.labels.map((label) => (
                  <span key={label.label_id} className="text-sm">
                    {label.name}: {label.annotation_count}
                  </span>
                ))}
              </div>

              <div className="flex flex-col gap-1">
                <span className="text-sm font-medium">
                  {t("detectionDatasets.stats.sizeDistribution")}
                </span>
                <span className="text-sm">
                  {t("detectionDatasets.stats.small", {
                    count: stats.size_distribution.small,
                  })}
                  {", "}
                  {t("detectionDatasets.stats.medium", {
                    count: stats.size_distribution.medium,
                  })}
                  {", "}
                  {t("detectionDatasets.stats.large", {
                    count: stats.size_distribution.large,
                  })}
                </span>
              </div>
            </>
          ) : (
            <span className="text-sm text-muted-foreground">
              {t("detectionDatasets.stats.unavailable")}
            </span>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionDatasets.stats.splitTitle")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <Select value={scope} onValueChange={setScope}>
              <SelectTrigger className="w-64">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={CURRENT_SCOPE}>
                  {t("detectionDatasets.stats.scopeCurrent")}
                </SelectItem>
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
            <Input
              value={ratio}
              onChange={(event) => setRatio(event.target.value)}
              className="w-32"
              inputMode="decimal"
            />
            <Button
              type="button"
              disabled={busy}
              onClick={() => {
                void handleSplit();
              }}
            >
              {t("detectionDatasets.stats.compute")}
            </Button>
          </div>

          {split ? (
            <div className="flex flex-col gap-1 text-sm">
              <span>
                {t("detectionDatasets.stats.train", {
                  count: split.train.length,
                })}
              </span>
              <span>
                {t("detectionDatasets.stats.val", { count: split.val.length })}
              </span>
            </div>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
