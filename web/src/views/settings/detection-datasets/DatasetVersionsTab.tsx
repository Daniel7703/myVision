import { useState } from "react";
import { useTranslation } from "react-i18next";
import { LuEye, LuPlus, LuTrash2 } from "react-icons/lu";
import { toast } from "sonner";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  createVersion,
  deleteVersion,
  getDetectionDatasetErrorMessage,
  getVersion,
} from "@/api/detectionDatasets";
import type {
  Dataset,
  DatasetVersionDetail,
  DatasetVersionSummary,
} from "@/types/detectionDatasets";

type DatasetVersionsTabProps = {
  dataset: Dataset;
  versions: DatasetVersionSummary[];
  onChanged: () => void;
};

export default function DatasetVersionsTab({
  dataset,
  versions,
  onChanged,
}: DatasetVersionsTabProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const [name, setName] = useState("");
  const [detail, setDetail] = useState<DatasetVersionDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleCreate = async () => {
    setBusy(true);
    setError(null);

    try {
      await createVersion(dataset.dataset_id, name.trim());
      setName("");
      toast.success(t("detectionDatasets.versions.created"));
      onChanged();
    } catch (createError: unknown) {
      setError(getDetectionDatasetErrorMessage(createError));
    } finally {
      setBusy(false);
    }
  };

  const handleView = async (versionId: string) => {
    setBusy(true);
    setError(null);

    try {
      setDetail(await getVersion(dataset.dataset_id, versionId));
    } catch (viewError: unknown) {
      setError(getDetectionDatasetErrorMessage(viewError));
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (versionId: string) => {
    setBusy(true);
    setError(null);

    try {
      await deleteVersion(dataset.dataset_id, versionId);
      if (detail?.version.version_id === versionId) {
        setDetail(null);
      }
      toast.success(t("detectionDatasets.versions.deleted"));
      onChanged();
    } catch (deleteError: unknown) {
      setError(getDetectionDatasetErrorMessage(deleteError));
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
            {t("detectionDatasets.versions.create")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-wrap gap-2">
          <Input
            value={name}
            placeholder={t("detectionDatasets.versions.namePlaceholder")}
            onChange={(event) => setName(event.target.value)}
            className="w-64"
          />
          <Button
            type="button"
            disabled={busy || name.trim().length === 0}
            onClick={() => {
              void handleCreate();
            }}
          >
            <LuPlus />
            {t("detectionDatasets.versions.createButton")}
          </Button>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionDatasets.versions.title")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          {versions.length === 0 ? (
            <span className="text-sm text-muted-foreground">
              {t("detectionDatasets.versions.empty")}
            </span>
          ) : null}
          {versions.map((version) => (
            <div
              key={version.version_id}
              className="flex flex-wrap items-center justify-between gap-2 rounded border p-2"
            >
              <div className="flex flex-col">
                <span className="text-sm font-medium">{version.name}</span>
                <span className="text-xs text-muted-foreground">
                  {t("detectionDatasets.versions.summary", {
                    images: version.image_count,
                    annotations: version.annotation_count,
                    created: version.created_at,
                  })}
                </span>
              </div>
              <div className="flex gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => {
                    void handleView(version.version_id);
                  }}
                >
                  <LuEye />
                  {t("detectionDatasets.versions.view")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="text-destructive hover:text-destructive"
                  disabled={busy}
                  onClick={() => {
                    void handleDelete(version.version_id);
                  }}
                >
                  <LuTrash2 />
                  {t("button.delete", { ns: "common" })}
                </Button>
              </div>
            </div>
          ))}
        </CardContent>
      </Card>

      {detail ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              {t("detectionDatasets.versions.detailTitle", {
                name: detail.version.name,
              })}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <div className="flex flex-wrap gap-2 text-sm">
              <Badge variant="outline">
                {t("detectionDatasets.versions.imageCount", {
                  count: detail.stats.image_count,
                })}
              </Badge>
              <Badge variant="outline">
                {t("detectionDatasets.versions.annotationCount", {
                  count: detail.stats.annotation_count,
                })}
              </Badge>
              {detail.stats.labels.map((label) => (
                <Badge key={label.label_id} variant="secondary">
                  {label.name}: {label.annotation_count}
                </Badge>
              ))}
            </div>

            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("detectionDatasets.versions.image")}</TableHead>
                  <TableHead>
                    {t("detectionDatasets.versions.source")}
                  </TableHead>
                  <TableHead>
                    {t("detectionDatasets.versions.method")}
                  </TableHead>
                  <TableHead>
                    {t("detectionDatasets.versions.annotations")}
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {detail.images.map((image) => (
                  <TableRow key={image.image_id}>
                    <TableCell>{image.image_id.slice(0, 8)}</TableCell>
                    <TableCell>
                      {image.source.type === "unknown"
                        ? t("detectionDatasets.versions.unknown")
                        : image.source.type}
                      {image.source.camera ? `, ${image.source.camera}` : ""}
                      {image.source.event_id
                        ? `, ${image.source.event_id.slice(0, 8)}`
                        : ""}
                      {image.source.upload_name
                        ? `, ${image.source.upload_name}`
                        : ""}
                    </TableCell>
                    <TableCell>
                      {image.annotation_method === "unknown"
                        ? t("detectionDatasets.versions.unknown")
                        : image.annotation_method}
                    </TableCell>
                    <TableCell>{image.annotation_count}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}
