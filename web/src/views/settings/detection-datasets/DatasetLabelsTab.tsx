import { useState } from "react";
import { useTranslation } from "react-i18next";
import { LuPlus, LuTrash2 } from "react-icons/lu";
import { toast } from "sonner";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  createDatasetLabel,
  deleteDatasetLabel,
  getDetectionDatasetErrorMessage,
  renameDatasetLabel,
} from "@/api/detectionDatasets";
import type { Dataset } from "@/types/detectionDatasets";

type DatasetLabelsTabProps = {
  dataset: Dataset;
  onChanged: () => void;
};

export default function DatasetLabelsTab({
  dataset,
  onChanged,
}: DatasetLabelsTabProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const [newName, setNewName] = useState("");
  const [renameId, setRenameId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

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

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">
          {t("detectionDatasets.labels.title")}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error ? (
          <Alert variant="destructive">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        ) : null}

        <div className="flex flex-wrap gap-2">
          <Input
            value={newName}
            placeholder={t("detectionDatasets.labels.namePlaceholder")}
            onChange={(event) => setNewName(event.target.value)}
            className="w-64"
          />
          <Button
            type="button"
            disabled={busy || newName.trim().length === 0}
            onClick={() => {
              void run(async () => {
                await createDatasetLabel(dataset.dataset_id, newName.trim());
              }, "detectionDatasets.labels.created").then((ok) => {
                if (ok) {
                  setNewName("");
                }
              });
            }}
          >
            <LuPlus />
            {t("detectionDatasets.labels.add")}
          </Button>
        </div>

        {dataset.labels.length === 0 ? (
          <span className="text-sm text-muted-foreground">
            {t("detectionDatasets.labels.empty")}
          </span>
        ) : null}

        {dataset.labels.map((label) => (
          <div
            key={label.label_id}
            className="flex flex-wrap items-center gap-2 rounded border p-2"
          >
            {renameId === label.label_id ? (
              <Input
                value={renameValue}
                onChange={(event) => setRenameValue(event.target.value)}
                className="w-64"
              />
            ) : (
              <span className="text-sm font-medium">{label.name}</span>
            )}
            {renameId === label.label_id ? (
              <Button
                type="button"
                size="sm"
                disabled={busy || renameValue.trim().length === 0}
                onClick={() => {
                  void run(async () => {
                    await renameDatasetLabel(
                      dataset.dataset_id,
                      label.label_id,
                      renameValue.trim(),
                    );
                    setRenameId(null);
                  }, "detectionDatasets.labels.renamed");
                }}
              >
                {t("detectionDatasets.labels.save")}
              </Button>
            ) : (
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  setRenameId(label.label_id);
                  setRenameValue(label.name);
                }}
              >
                {t("detectionDatasets.labels.rename")}
              </Button>
            )}
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="text-destructive hover:text-destructive"
              disabled={busy}
              onClick={() => {
                void run(
                  () => deleteDatasetLabel(dataset.dataset_id, label.label_id),
                  "detectionDatasets.labels.deleted",
                );
              }}
            >
              <LuTrash2 />
              {t("button.delete", { ns: "common" })}
            </Button>
          </div>
        ))}
      </CardContent>
    </Card>
  );
}
