import { useState } from "react";
import { useTranslation } from "react-i18next";
import { LuFolderPlus, LuTrash2 } from "react-icons/lu";
import useSWR from "swr";
import { toast } from "sonner";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  createDataset,
  deleteDataset,
  getDetectionDatasetErrorMessage,
} from "@/api/detectionDatasets";
import { useIsAdmin } from "@/hooks/use-is-admin";
import DatasetDetail from "./detection-datasets/DatasetDetail";
import type {
  DatasetSummary,
  DetectionFinetuneConfig,
} from "@/types/detectionDatasets";

export default function DetectionDatasetsView() {
  const { t } = useTranslation(["views/settings", "common"]);
  const isAdmin = useIsAdmin();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [selectedDatasetId, setSelectedDatasetId] = useState<string | null>(
    null,
  );
  const [pendingDeleteId, setPendingDeleteId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const {
    data: listResponse,
    isLoading,
    mutate: mutateList,
  } = useSWR<{ datasets: DatasetSummary[] }>("detection-datasets");
  const { data: configResponse } = useSWR<{ config: DetectionFinetuneConfig }>(
    "detection-datasets/config",
  );

  if (!isAdmin) {
    return (
      <Alert>
        <AlertTitle>{t("detectionDatasets.adminOnlyTitle")}</AlertTitle>
        <AlertDescription>
          {t("detectionDatasets.adminOnlyDescription")}
        </AlertDescription>
      </Alert>
    );
  }

  if (selectedDatasetId) {
    return (
      <DatasetDetail
        datasetId={selectedDatasetId}
        onBack={() => setSelectedDatasetId(null)}
      />
    );
  }

  const handleCreate = async () => {
    setBusy(true);
    setError(null);

    try {
      await createDataset(name.trim(), description.trim());
      setName("");
      setDescription("");
      toast.success(t("detectionDatasets.created"));
      void mutateList();
    } catch (createError: unknown) {
      setError(getDetectionDatasetErrorMessage(createError));
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (datasetId: string) => {
    setBusy(true);
    setError(null);

    try {
      await deleteDataset(datasetId);
      toast.success(t("detectionDatasets.deleted"));
      void mutateList();
    } catch (deleteError: unknown) {
      setError(getDetectionDatasetErrorMessage(deleteError));
    } finally {
      setBusy(false);
      setPendingDeleteId(null);
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <span className="text-lg font-medium">
          {t("detectionDatasets.title")}
        </span>
        <span className="text-sm text-muted-foreground">
          {t("detectionDatasets.description")}
        </span>
      </div>

      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionDatasets.create")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          <Input
            value={name}
            placeholder={t("detectionDatasets.namePlaceholder")}
            onChange={(event) => setName(event.target.value)}
            className="w-72"
          />
          <Textarea
            value={description}
            placeholder={t("detectionDatasets.descriptionPlaceholder")}
            onChange={(event) => setDescription(event.target.value)}
            className="w-72"
          />
          <Button
            type="button"
            className="w-fit"
            disabled={busy || name.trim().length === 0}
            onClick={() => {
              void handleCreate();
            }}
          >
            <LuFolderPlus />
            {t("detectionDatasets.createButton")}
          </Button>
        </CardContent>
      </Card>

      {configResponse ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              {t("detectionDatasets.limitsTitle")}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2">
            <Badge variant="outline">
              {t("detectionDatasets.datasetMaxBytes", {
                value: configResponse.config.dataset_max_bytes,
              })}
            </Badge>
            <Badge variant="outline">
              {t("detectionDatasets.fileMaxBytes", {
                value: configResponse.config.dataset_max_file_bytes,
              })}
            </Badge>
            <Badge variant="outline">
              {t("detectionDatasets.exportMaxBytes", {
                value: configResponse.config.export_max_bytes,
              })}
            </Badge>
          </CardContent>
        </Card>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionDatasets.listTitle")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          {isLoading ? <ActivityIndicator /> : null}
          {!isLoading && (listResponse?.datasets.length ?? 0) === 0 ? (
            <span className="text-sm text-muted-foreground">
              {t("detectionDatasets.empty")}
            </span>
          ) : null}
          {(listResponse?.datasets ?? []).map((dataset) => (
            <div
              key={dataset.dataset_id}
              className="flex flex-wrap items-center justify-between gap-2 rounded border p-2"
            >
              <div className="flex flex-col">
                <span className="text-sm font-medium">{dataset.name}</span>
                <span className="text-xs text-muted-foreground">
                  {t("detectionDatasets.counts", {
                    labels: dataset.label_count,
                    images: dataset.image_count,
                    annotations: dataset.annotation_count,
                    sequences: dataset.sequence_count,
                  })}
                </span>
              </div>
              <div className="flex gap-2">
                <Button
                  type="button"
                  size="sm"
                  onClick={() => setSelectedDatasetId(dataset.dataset_id)}
                >
                  {t("detectionDatasets.open")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="text-destructive hover:text-destructive"
                  disabled={busy}
                  onClick={() => setPendingDeleteId(dataset.dataset_id)}
                >
                  <LuTrash2 />
                  {t("button.delete", { ns: "common" })}
                </Button>
              </div>
            </div>
          ))}
        </CardContent>
      </Card>

      <AlertDialog
        open={pendingDeleteId !== null}
        onOpenChange={(open) => {
          if (!open) {
            setPendingDeleteId(null);
          }
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t("detectionDatasets.deleteTitle")}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t("detectionDatasets.deleteDescription")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>
              {t("button.cancel", { ns: "common" })}
            </AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                if (pendingDeleteId) {
                  void handleDelete(pendingDeleteId);
                }
              }}
            >
              {t("button.delete", { ns: "common" })}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
