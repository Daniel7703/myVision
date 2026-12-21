import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuEye, LuPlus, LuTrash2 } from "react-icons/lu";
import { toast } from "sonner";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import {
  createSequence,
  deleteSequence,
  getDetectionDatasetErrorMessage,
  getSequence,
} from "@/api/detectionDatasets";
import type { Dataset, DatasetSequenceDetail } from "@/types/detectionDatasets";

type DatasetSequencesTabProps = {
  dataset: Dataset;
  onChanged: () => void;
};

export default function DatasetSequencesTab({
  dataset,
  onChanged,
}: DatasetSequencesTabProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const [name, setName] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [detail, setDetail] = useState<DatasetSequenceDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectedImages = useMemo(
    () =>
      selected
        .map((imageId) =>
          dataset.images.find((image) => image.image_id === imageId),
        )
        .filter((image): image is NonNullable<typeof image> => !!image),
    [dataset.images, selected],
  );

  const toggleImage = (imageId: string) => {
    setSelected((current) =>
      current.includes(imageId)
        ? current.filter((entry) => entry !== imageId)
        : [...current, imageId],
    );
  };

  const handleCreate = async () => {
    if (selectedImages.length === 0) {
      return;
    }

    const timestamps = selectedImages
      .map((image) => image.source.timestamp)
      .filter((value): value is number => typeof value === "number");
    const cameras = selectedImages
      .map((image) => image.source.camera)
      .filter((value): value is string => !!value);
    const events = selectedImages
      .map((image) => image.source.event_id)
      .filter((value): value is string => !!value);

    setBusy(true);
    setError(null);

    try {
      await createSequence(dataset.dataset_id, {
        name: name.trim(),
        image_ids: selectedImages.map((image) => image.image_id),
        ...(cameras.length > 0 ? { camera: cameras[0] } : {}),
        ...(events.length > 0 ? { source_event_id: events[0] } : {}),
        ...(timestamps.length > 0
          ? {
              start_time: Math.min(...timestamps),
              end_time: Math.max(...timestamps),
            }
          : {}),
      });
      setName("");
      setSelected([]);
      toast.success(t("detectionDatasets.sequences.created"));
      onChanged();
    } catch (createError: unknown) {
      setError(
        getDetectionDatasetErrorMessage(createError) ||
          t("detectionDatasets.sequences.failed"),
      );
    } finally {
      setBusy(false);
    }
  };

  const handleView = async (sequenceId: string) => {
    setBusy(true);
    setError(null);

    try {
      setDetail(await getSequence(dataset.dataset_id, sequenceId));
    } catch (viewError: unknown) {
      setError(getDetectionDatasetErrorMessage(viewError));
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (sequenceId: string) => {
    setBusy(true);
    setError(null);

    try {
      await deleteSequence(dataset.dataset_id, sequenceId);
      if (detail?.sequence.sequence_id === sequenceId) {
        setDetail(null);
      }
      toast.success(t("detectionDatasets.sequences.deleted"));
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
            {t("detectionDatasets.sequences.create")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <Input
            value={name}
            placeholder={t("detectionDatasets.sequences.namePlaceholder")}
            onChange={(event) => setName(event.target.value)}
            className="w-64"
          />
          {dataset.images.length === 0 ? (
            <span className="text-sm text-muted-foreground">
              {t("detectionDatasets.sequences.noImages")}
            </span>
          ) : (
            <div className="flex max-h-64 flex-col gap-1 overflow-y-auto">
              {dataset.images.map((image) => (
                <label
                  key={image.image_id}
                  className="flex items-center gap-2 text-sm"
                >
                  <Checkbox
                    checked={selected.includes(image.image_id)}
                    onCheckedChange={() => toggleImage(image.image_id)}
                  />
                  <span>
                    {t("detectionDatasets.sequences.imageEntry", {
                      id: image.image_id.slice(0, 8),
                      annotations: image.annotations.length,
                    })}
                  </span>
                </label>
              ))}
            </div>
          )}
          <Button
            type="button"
            className="w-fit"
            disabled={busy || name.trim().length === 0 || selected.length === 0}
            onClick={() => {
              void handleCreate();
            }}
          >
            <LuPlus />
            {t("detectionDatasets.sequences.createButton")}
          </Button>
          {selectedImages[0]?.source.camera ? (
            <span className="text-xs text-muted-foreground">
              {t("detectionDatasets.sequences.cameraHint", {
                camera: selectedImages[0].source.camera,
              })}
            </span>
          ) : null}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionDatasets.sequences.title")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          {dataset.sequences.length === 0 ? (
            <span className="text-sm text-muted-foreground">
              {t("detectionDatasets.sequences.empty")}
            </span>
          ) : null}
          {dataset.sequences.map((sequence) => (
            <div
              key={sequence.sequence_id}
              className="flex flex-wrap items-center justify-between gap-2 rounded border p-2"
            >
              <div className="flex flex-col">
                <span className="text-sm font-medium">{sequence.name}</span>
                <span className="text-xs text-muted-foreground">
                  {t("detectionDatasets.sequences.members", {
                    count: sequence.image_ids.length,
                  })}
                  {sequence.camera ? `, ${sequence.camera}` : ""}
                  {sequence.source_event_id
                    ? `, ${t("detectionDatasets.sequences.event", {
                        id: sequence.source_event_id,
                      })}`
                    : ""}
                </span>
              </div>
              <div className="flex gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => {
                    void handleView(sequence.sequence_id);
                  }}
                >
                  <LuEye />
                  {t("detectionDatasets.sequences.view")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="text-destructive hover:text-destructive"
                  disabled={busy}
                  onClick={() => {
                    void handleDelete(sequence.sequence_id);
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
              {t("detectionDatasets.sequences.detailTitle", {
                name: detail.sequence.name,
              })}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-2">
            {detail.images.map((image, index) => (
              <div
                key={image.image_id}
                className="flex flex-wrap items-center gap-2 rounded border p-2 text-sm"
              >
                <Badge variant="outline">{index + 1}</Badge>
                <span>{image.image_id.slice(0, 8)}</span>
                <span className="text-xs text-muted-foreground">
                  {t("detectionDatasets.sequences.memberInfo", {
                    annotations: image.annotation_count,
                    width: image.width,
                    height: image.height,
                  })}
                </span>
                <span className="text-xs text-muted-foreground">
                  {image.source.type === "unknown"
                    ? t("detectionDatasets.sequences.unknownSource")
                    : image.source.type}
                </span>
              </div>
            ))}
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}
