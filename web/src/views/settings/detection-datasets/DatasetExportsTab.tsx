import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuDownload, LuTrash2 } from "react-icons/lu";
import { toast } from "sonner";
import { Alert, AlertDescription } from "@/components/ui/alert";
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
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  createExport,
  deleteExport,
  downloadExport,
  getDetectionDatasetErrorMessage,
} from "@/api/detectionDatasets";
import type {
  Dataset,
  DatasetExport,
  DatasetExportFormat,
  DatasetVersionSummary,
} from "@/types/detectionDatasets";

type DatasetExportsTabProps = {
  dataset: Dataset;
  versions: DatasetVersionSummary[];
  exports: DatasetExport[];
  onChanged: () => void;
};

const FORMATS: DatasetExportFormat[] = ["coco", "yolo", "voc"];

export default function DatasetExportsTab({
  dataset,
  versions,
  exports,
  onChanged,
}: DatasetExportsTabProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const [versionId, setVersionId] = useState(versions[0]?.version_id ?? "");
  const [format, setFormat] = useState<DatasetExportFormat>("coco");
  const [splitRatio, setSplitRatio] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Keep the selected version valid when the version list changes.
  useEffect(() => {
    if (versions.length === 0) {
      setVersionId("");
      return;
    }

    if (!versions.some((version) => version.version_id === versionId)) {
      setVersionId(versions[0].version_id);
    }
  }, [versionId, versions]);

  const handleCreate = async () => {
    if (!versionId) {
      return;
    }

    const ratio = splitRatio.trim().length > 0 ? Number(splitRatio) : undefined;

    if (ratio !== undefined && !Number.isFinite(ratio)) {
      setError(t("detectionDatasets.stats.ratioInvalid"));
      return;
    }

    setBusy(true);
    setError(null);

    try {
      await createExport(dataset.dataset_id, versionId, format, ratio);
      toast.success(t("detectionDatasets.exports.created"));
      onChanged();
    } catch (createError: unknown) {
      setError(getDetectionDatasetErrorMessage(createError));
    } finally {
      setBusy(false);
    }
  };

  const handleDownload = async (exportId: string) => {
    setError(null);

    try {
      const blob = await downloadExport(exportId);
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `dataset-export-${exportId}.zip`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (downloadError: unknown) {
      setError(getDetectionDatasetErrorMessage(downloadError));
    }
  };

  const handleDelete = async (exportId: string) => {
    setBusy(true);
    setError(null);

    try {
      await deleteExport(exportId);
      toast.success(t("detectionDatasets.exports.deleted"));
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
            {t("detectionDatasets.exports.create")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-wrap items-center gap-2">
          <Select value={versionId} onValueChange={setVersionId}>
            <SelectTrigger className="w-56">
              <SelectValue
                placeholder={t("detectionDatasets.exports.version")}
              />
            </SelectTrigger>
            <SelectContent>
              {versions.map((version) => (
                <SelectItem key={version.version_id} value={version.version_id}>
                  {version.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <Select
            value={format}
            onValueChange={(value) => setFormat(value as DatasetExportFormat)}
          >
            <SelectTrigger className="w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {FORMATS.map((entry) => (
                <SelectItem key={entry} value={entry}>
                  {entry.toUpperCase()}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <Input
            value={splitRatio}
            onChange={(event) => setSplitRatio(event.target.value)}
            placeholder={t("detectionDatasets.exports.splitRatio")}
            className="w-40"
            inputMode="decimal"
          />

          <Button
            type="button"
            disabled={busy || !versionId}
            onClick={() => {
              void handleCreate();
            }}
          >
            {t("detectionDatasets.exports.createButton")}
          </Button>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionDatasets.exports.title")}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {exports.length === 0 ? (
            <span className="text-sm text-muted-foreground">
              {t("detectionDatasets.exports.empty")}
            </span>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("detectionDatasets.exports.format")}</TableHead>
                  <TableHead>
                    {t("detectionDatasets.exports.createdAt")}
                  </TableHead>
                  <TableHead>{t("detectionDatasets.exports.size")}</TableHead>
                  <TableHead>{t("detectionDatasets.exports.images")}</TableHead>
                  <TableHead>
                    {t("detectionDatasets.exports.annotations")}
                  </TableHead>
                  <TableHead className="text-right">
                    {t("detectionDatasets.exports.actions")}
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {exports.map((entry) => (
                  <TableRow key={entry.export_id}>
                    <TableCell>{entry.format.toUpperCase()}</TableCell>
                    <TableCell>{entry.created_at}</TableCell>
                    <TableCell>{entry.size}</TableCell>
                    <TableCell>{entry.image_count}</TableCell>
                    <TableCell>{entry.annotation_count}</TableCell>
                    <TableCell>
                      <div className="flex justify-end gap-2">
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            void handleDownload(entry.export_id);
                          }}
                        >
                          <LuDownload />
                          {t("detectionDatasets.exports.download")}
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="text-destructive hover:text-destructive"
                          disabled={busy}
                          onClick={() => {
                            void handleDelete(entry.export_id);
                          }}
                        >
                          <LuTrash2 />
                          {t("button.delete", { ns: "common" })}
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
