import { useCallback } from "react";
import { useTranslation } from "react-i18next";
import { LuArrowLeft } from "react-icons/lu";
import useSWR from "swr";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { getDetectionDatasetErrorMessage } from "@/api/detectionDatasets";
import DatasetExportsTab from "./DatasetExportsTab";
import DatasetImagesTab from "./DatasetImagesTab";
import DatasetLabelsTab from "./DatasetLabelsTab";
import DatasetSequencesTab from "./DatasetSequencesTab";
import DatasetStatsTab from "./DatasetStatsTab";
import DatasetVersionsTab from "./DatasetVersionsTab";
import type {
  Dataset,
  DatasetExport,
  DatasetStats,
  DatasetVersionSummary,
} from "@/types/detectionDatasets";
import type { FrigateConfig } from "@/types/frigateConfig";

type DatasetDetailProps = {
  datasetId: string;
  onBack: () => void;
};

export default function DatasetDetail({
  datasetId,
  onBack,
}: DatasetDetailProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const {
    data: datasetResponse,
    error: datasetError,
    isLoading,
    mutate: mutateDataset,
  } = useSWR<{ dataset: Dataset }>(`detection-datasets/${datasetId}`);
  const { data: statsResponse, mutate: mutateStats } = useSWR<{
    stats: DatasetStats;
  }>(`detection-datasets/${datasetId}/stats`);
  const { data: versionsResponse, mutate: mutateVersions } = useSWR<{
    versions: DatasetVersionSummary[];
  }>(`detection-datasets/${datasetId}/versions`);
  const { data: exportsResponse, mutate: mutateExports } = useSWR<{
    exports: DatasetExport[];
  }>(["detection-datasets/exports", { dataset_id: datasetId }]);
  const { data: config } = useSWR<FrigateConfig>("config");

  const refresh = useCallback(() => {
    void mutateDataset();
    void mutateStats();
    void mutateVersions();
    void mutateExports();
  }, [mutateDataset, mutateExports, mutateStats, mutateVersions]);

  if (isLoading) {
    return <ActivityIndicator />;
  }

  if (datasetError || !datasetResponse) {
    return (
      <Alert variant="destructive">
        <AlertTitle>{t("detectionDatasets.detail.loadFailed")}</AlertTitle>
        <AlertDescription>
          {getDetectionDatasetErrorMessage(datasetError)}
        </AlertDescription>
      </Alert>
    );
  }

  const dataset = datasetResponse.dataset;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" variant="outline" onClick={onBack}>
          <LuArrowLeft />
          {t("detectionDatasets.detail.back")}
        </Button>
        <div className="flex flex-col">
          <span className="text-lg font-medium">{dataset.name}</span>
          <span className="text-sm text-muted-foreground">
            {dataset.description}
          </span>
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionDatasets.detail.summaryTitle")}
          </CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-muted-foreground">
          {t("detectionDatasets.detail.summary", {
            labels: dataset.labels.length,
            images: dataset.images.length,
            sequences: dataset.sequences.length,
          })}
        </CardContent>
      </Card>

      <Tabs defaultValue="images">
        <TabsList>
          <TabsTrigger value="images">
            {t("detectionDatasets.detail.tabs.images")}
          </TabsTrigger>
          <TabsTrigger value="labels">
            {t("detectionDatasets.detail.tabs.labels")}
          </TabsTrigger>
          <TabsTrigger value="sequences">
            {t("detectionDatasets.detail.tabs.sequences")}
          </TabsTrigger>
          <TabsTrigger value="versions">
            {t("detectionDatasets.detail.tabs.versions")}
          </TabsTrigger>
          <TabsTrigger value="stats">
            {t("detectionDatasets.detail.tabs.stats")}
          </TabsTrigger>
          <TabsTrigger value="exports">
            {t("detectionDatasets.detail.tabs.exports")}
          </TabsTrigger>
        </TabsList>

        <TabsContent value="images">
          <DatasetImagesTab
            dataset={dataset}
            config={config}
            onChanged={refresh}
          />
        </TabsContent>
        <TabsContent value="labels">
          <DatasetLabelsTab dataset={dataset} onChanged={refresh} />
        </TabsContent>
        <TabsContent value="sequences">
          <DatasetSequencesTab dataset={dataset} onChanged={refresh} />
        </TabsContent>
        <TabsContent value="versions">
          <DatasetVersionsTab
            dataset={dataset}
            versions={versionsResponse?.versions ?? []}
            onChanged={refresh}
          />
        </TabsContent>
        <TabsContent value="stats">
          <DatasetStatsTab
            dataset={dataset}
            stats={statsResponse?.stats}
            versions={versionsResponse?.versions ?? []}
          />
        </TabsContent>
        <TabsContent value="exports">
          <DatasetExportsTab
            dataset={dataset}
            versions={versionsResponse?.versions ?? []}
            exports={exportsResponse?.exports ?? []}
            onChanged={refresh}
          />
        </TabsContent>
      </Tabs>
    </div>
  );
}
