import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuImagePlus, LuPencil, LuTrash2, LuUpload } from "react-icons/lu";
import useSWR from "swr";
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
  addEventImage,
  addPausedFrameImage,
  deleteDatasetImage,
  getDetectionDatasetErrorMessage,
  uploadDatasetImage,
} from "@/api/detectionDatasets";
import AnnotationEditor from "./AnnotationEditor";
import type { Dataset } from "@/types/detectionDatasets";
import type { Event } from "@/types/event";
import type { FrigateConfig } from "@/types/frigateConfig";
import { EVENT_LIST_FIELDS } from "@/utils/apiFields";

type DatasetImagesTabProps = {
  dataset: Dataset;
  config?: FrigateConfig;
  onChanged: () => void;
};

export default function DatasetImagesTab({
  dataset,
  config,
  onChanged,
}: DatasetImagesTabProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const [camera, setCamera] = useState("");
  const [frameTime, setFrameTime] = useState("");
  const [eventId, setEventId] = useState("");
  const [selectedImageId, setSelectedImageId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const cameras = useMemo(() => Object.keys(config?.cameras ?? {}), [config]);
  const { data: events } = useSWR<Event[]>([
    "events",
    { limit: 25, has_snapshot: 1, fields: EVENT_LIST_FIELDS },
  ]);

  useEffect(() => {
    if (!camera && cameras.length > 0) {
      setCamera(cameras[0]);
    }
  }, [camera, cameras]);

  const selectedImage = useMemo(
    () =>
      dataset.images.find((image) => image.image_id === selectedImageId) ??
      null,
    [dataset.images, selectedImageId],
  );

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
    <div className="flex flex-col gap-4">
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionDatasets.images.addTitle")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <Select value={camera} onValueChange={setCamera}>
              <SelectTrigger className="w-56">
                <SelectValue
                  placeholder={t("detectionDatasets.images.camera")}
                />
              </SelectTrigger>
              <SelectContent>
                {cameras.map((name) => (
                  <SelectItem key={name} value={name}>
                    {name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Input
              value={frameTime}
              onChange={(event) => setFrameTime(event.target.value)}
              placeholder={t("detectionDatasets.images.frameTime")}
              className="w-48"
              inputMode="decimal"
            />
            <Button
              type="button"
              variant="outline"
              disabled={busy || !camera || frameTime.trim().length === 0}
              onClick={() => {
                const value = Number(frameTime);

                if (!Number.isFinite(value)) {
                  setError(t("detectionDatasets.images.frameTimeInvalid"));
                  return;
                }

                void run(
                  () => addPausedFrameImage(dataset.dataset_id, camera, value),
                  "detectionDatasets.images.added",
                );
              }}
            >
              <LuImagePlus />
              {t("detectionDatasets.images.addPausedFrame")}
            </Button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Select value={eventId} onValueChange={setEventId}>
              <SelectTrigger className="w-72">
                <SelectValue
                  placeholder={t("detectionDatasets.images.selectEvent")}
                />
              </SelectTrigger>
              <SelectContent>
                {(events ?? []).map((event) => (
                  <SelectItem key={event.id} value={event.id}>
                    {event.camera}, {event.label}, {event.id.slice(0, 8)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button
              type="button"
              variant="outline"
              disabled={busy || !eventId}
              onClick={() => {
                void run(
                  () => addEventImage(dataset.dataset_id, eventId),
                  "detectionDatasets.images.added",
                );
              }}
            >
              <LuImagePlus />
              {t("detectionDatasets.images.addEvent")}
            </Button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Input
              type="file"
              accept="image/*"
              disabled={busy}
              className="w-72"
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = "";

                if (!file) {
                  return;
                }

                void run(
                  () => uploadDatasetImage(dataset.dataset_id, file),
                  "detectionDatasets.images.added",
                );
              }}
            />
            <span className="flex items-center gap-1 text-xs text-muted-foreground">
              <LuUpload />
              {t("detectionDatasets.images.uploadHint")}
            </span>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionDatasets.images.listTitle")}
          </CardTitle>
        </CardHeader>
        <CardContent className="flex max-h-72 flex-col gap-2 overflow-y-auto">
          {dataset.images.length === 0 ? (
            <span className="text-sm text-muted-foreground">
              {t("detectionDatasets.images.empty")}
            </span>
          ) : null}
          {dataset.images.map((image) => (
            <div
              key={image.image_id}
              className="flex flex-wrap items-center justify-between gap-2 rounded border p-2"
            >
              <div className="flex flex-col">
                <span className="text-sm font-medium">
                  {image.image_id.slice(0, 8)}
                </span>
                <span className="text-xs text-muted-foreground">
                  {image.source.type === "unknown"
                    ? t("detectionDatasets.images.unknownSource")
                    : image.source.type}
                  {image.source.camera ? `, ${image.source.camera}` : ""}
                  {image.source.event_id
                    ? `, ${image.source.event_id.slice(0, 8)}`
                    : ""}
                  {image.source.upload_name
                    ? `, ${image.source.upload_name}`
                    : ""}
                  {`, ${t("detectionDatasets.images.size", {
                    width: image.width,
                    height: image.height,
                  })}`}
                  {`, ${t("detectionDatasets.images.annotationCount", {
                    count: image.annotations.length,
                  })}`}
                </span>
              </div>
              <div className="flex gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant={
                    image.image_id === selectedImageId ? "default" : "outline"
                  }
                  onClick={() => setSelectedImageId(image.image_id)}
                >
                  <LuPencil />
                  {t("detectionDatasets.images.annotate")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="text-destructive hover:text-destructive"
                  disabled={busy}
                  onClick={() => {
                    void run(async () => {
                      await deleteDatasetImage(
                        dataset.dataset_id,
                        image.image_id,
                      );

                      if (selectedImageId === image.image_id) {
                        setSelectedImageId(null);
                      }
                    }, "detectionDatasets.images.deleted");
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

      {selectedImage ? (
        <AnnotationEditor
          dataset={dataset}
          image={selectedImage}
          onChanged={onChanged}
        />
      ) : null}
    </div>
  );
}
