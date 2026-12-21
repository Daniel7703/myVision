import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuCrosshair, LuEraser, LuScan, LuTrash2 } from "react-icons/lu";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  createAnnotation,
  deleteAnnotation,
  getDetectionDatasetErrorMessage,
  loadDatasetImageUrl,
  requestDetectionCandidates,
  requestSegmentationCandidates,
  updateAnnotation,
} from "@/api/detectionDatasets";
import type {
  Dataset,
  DatasetAnnotation,
  DatasetImage,
} from "@/types/detectionDatasets";

type Box = [number, number, number, number];

type Draft = {
  id: string;
  box: Box;
  label: string;
  confidence?: number;
  source: string;
  adjusted: boolean;
};

type Handle = "nw" | "ne" | "sw" | "se";

type Drag =
  | { kind: "new"; startX: number; startY: number }
  | {
      kind: "move";
      target: "annotation" | "draft";
      id: string;
      startX: number;
      startY: number;
      origin: Box;
    }
  | {
      kind: "resize";
      target: "annotation" | "draft";
      id: string;
      handle: Handle;
      origin: Box;
    };

type PointMode = "none" | "positive" | "negative";

type AnnotationEditorProps = {
  dataset: Dataset;
  image: DatasetImage;
  onChanged: () => void;
};

const HANDLES: Handle[] = ["nw", "ne", "sw", "se"];

function clamp(value: number, min: number, max: number) {
  return Math.min(Math.max(value, min), max);
}

function normalizeBox(a: [number, number], b: [number, number]): Box {
  return [
    Math.min(a[0], b[0]),
    Math.min(a[1], b[1]),
    Math.max(a[0], b[0]),
    Math.max(a[1], b[1]),
  ];
}

function boxArea(box: Box) {
  return Math.max(0, box[2] - box[0]) * Math.max(0, box[3] - box[1]);
}

function roundBox(box: Box): Box {
  return box.map((value) => Math.round(value * 100) / 100) as Box;
}

export default function AnnotationEditor({
  dataset,
  image,
  onChanged,
}: AnnotationEditorProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const svgRef = useRef<SVGSVGElement | null>(null);

  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const [labelId, setLabelId] = useState<string>("");
  const [selectedAnnotationId, setSelectedAnnotationId] = useState<
    string | null
  >(null);
  const [selectedDraftId, setSelectedDraftId] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [preview, setPreview] = useState<Box | null>(null);
  const [pointMode, setPointMode] = useState<PointMode>("none");
  const [positivePoints, setPositivePoints] = useState<[number, number][]>([]);
  const [negativePoints, setNegativePoints] = useState<[number, number][]>([]);
  const [promptBox, setPromptBox] = useState<Box | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  const labelNames = useMemo(() => {
    const names = new Map<string, string>();

    for (const label of dataset.labels) {
      names.set(label.label_id, label.name);
    }

    return names;
  }, [dataset.labels]);

  // Load the stored copy of the image and release it when it is replaced.
  useEffect(() => {
    let cancelled = false;
    let url: string | null = null;
    setImageUrl(null);
    setError(null);

    loadDatasetImageUrl(dataset.dataset_id, image.image_id)
      .then((loaded) => {
        if (cancelled) {
          URL.revokeObjectURL(loaded);
          return;
        }

        url = loaded;
        setImageUrl(loaded);
      })
      .catch((loadError: unknown) => {
        if (!cancelled) {
          setError(getDetectionDatasetErrorMessage(loadError));
        }
      });

    return () => {
      cancelled = true;

      if (url) {
        URL.revokeObjectURL(url);
      }
    };
  }, [dataset.dataset_id, image.image_id]);

  // Candidates and prompts belong to one image only.
  useEffect(() => {
    setDrafts([]);
    setSelectedAnnotationId(null);
    setSelectedDraftId(null);
    setPositivePoints([]);
    setNegativePoints([]);
    setPromptBox(null);
    setPointMode("none");
    setDrag(null);
    setPreview(null);
    setInfo(null);
  }, [image.image_id]);

  const toImagePoint = useCallback(
    (event: React.MouseEvent<SVGElement>): [number, number] | null => {
      const svg = svgRef.current;

      if (!svg) {
        return null;
      }

      const rect = svg.getBoundingClientRect();

      if (rect.width === 0 || rect.height === 0) {
        return null;
      }

      return [
        clamp(
          ((event.clientX - rect.left) / rect.width) * image.width,
          0,
          image.width,
        ),
        clamp(
          ((event.clientY - rect.top) / rect.height) * image.height,
          0,
          image.height,
        ),
      ];
    },
    [image.height, image.width],
  );

  const annotationBox = useCallback(
    (annotation: DatasetAnnotation): Box => {
      if (
        drag &&
        drag.kind !== "new" &&
        drag.target === "annotation" &&
        drag.id === annotation.annotation_id &&
        preview
      ) {
        return preview;
      }

      return [annotation.x1, annotation.y1, annotation.x2, annotation.y2];
    },
    [drag, preview],
  );

  const draftBox = useCallback(
    (draft: Draft): Box => {
      if (
        drag &&
        drag.kind !== "new" &&
        drag.target === "draft" &&
        drag.id === draft.id &&
        preview
      ) {
        return preview;
      }

      return draft.box;
    },
    [drag, preview],
  );

  const resolveLabelId = useCallback(
    (suggested?: string) => {
      if (labelId) {
        return labelId;
      }

      if (suggested) {
        const match = dataset.labels.find((label) => label.name === suggested);

        if (match) {
          return match.label_id;
        }
      }

      return null;
    },
    [dataset.labels, labelId],
  );

  const handleMouseDown = (event: React.MouseEvent<SVGSVGElement>) => {
    if (busy) {
      return;
    }

    const point = toImagePoint(event);

    if (!point) {
      return;
    }

    if (pointMode !== "none") {
      if (pointMode === "positive") {
        setPositivePoints((current) => [...current, point]);
      } else {
        setNegativePoints((current) => [...current, point]);
      }

      return;
    }

    setDrag({ kind: "new", startX: point[0], startY: point[1] });
    setPreview([point[0], point[1], point[0], point[1]]);
  };

  const handleMouseMove = (event: React.MouseEvent<SVGSVGElement>) => {
    if (!drag) {
      return;
    }

    const point = toImagePoint(event);

    if (!point) {
      return;
    }

    if (drag.kind === "new") {
      setPreview(normalizeBox([drag.startX, drag.startY], point));
      return;
    }

    const [x1, y1, x2, y2] = drag.origin;

    if (drag.kind === "move") {
      const width = x2 - x1;
      const height = y2 - y1;
      const left = clamp(point[0] - drag.startX, 0, image.width - width);
      const top = clamp(point[1] - drag.startY, 0, image.height - height);
      setPreview([left, top, left + width, top + height]);
      return;
    }

    const next: Box = [x1, y1, x2, y2];

    if (drag.handle === "nw" || drag.handle === "sw") {
      next[0] = clamp(point[0], 0, x2);
    } else {
      next[2] = clamp(point[0], x1, image.width);
    }

    if (drag.handle === "nw" || drag.handle === "ne") {
      next[1] = clamp(point[1], 0, y2);
    } else {
      next[3] = clamp(point[1], y1, image.height);
    }

    setPreview(normalizeBox([next[0], next[1]], [next[2], next[3]]));
  };

  const commitDrag = async () => {
    const finished = drag;
    const box = preview;
    setDrag(null);
    setPreview(null);

    if (!finished || !box) {
      return;
    }

    if (finished.kind === "new") {
      if (boxArea(box) <= 0) {
        return;
      }

      const resolved = resolveLabelId();

      if (!resolved) {
        setError(t("detectionDatasets.annotation.noLabelSelected"));
        return;
      }

      setBusy(true);
      setError(null);

      try {
        await createAnnotation(dataset.dataset_id, image.image_id, {
          label_id: resolved,
          x1: box[0],
          y1: box[1],
          x2: box[2],
          y2: box[3],
          source: "manual",
        });
        setInfo(t("detectionDatasets.annotation.created"));
        onChanged();
      } catch (createError: unknown) {
        setError(getDetectionDatasetErrorMessage(createError));
      } finally {
        setBusy(false);
      }

      return;
    }

    const rounded = roundBox(box);

    if (finished.target === "draft") {
      setDrafts((current) =>
        current.map((draft) =>
          draft.id === finished.id
            ? { ...draft, box: rounded, adjusted: true }
            : draft,
        ),
      );
      return;
    }

    const annotation = image.annotations.find(
      (entry) => entry.annotation_id === finished.id,
    );

    if (!annotation) {
      return;
    }

    setBusy(true);
    setError(null);

    try {
      await updateAnnotation(dataset.dataset_id, image.image_id, finished.id, {
        x1: rounded[0],
        y1: rounded[1],
        x2: rounded[2],
        y2: rounded[3],
        corrected: annotation.source === "manual" ? undefined : true,
      });
      setInfo(t("detectionDatasets.annotation.updated"));
      onChanged();
    } catch (updateError: unknown) {
      setError(getDetectionDatasetErrorMessage(updateError));
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (annotationId: string) => {
    setBusy(true);
    setError(null);

    try {
      await deleteAnnotation(dataset.dataset_id, image.image_id, annotationId);
      setSelectedAnnotationId(null);
      setInfo(t("detectionDatasets.annotation.deleted"));
      onChanged();
    } catch (deleteError: unknown) {
      setError(getDetectionDatasetErrorMessage(deleteError));
    } finally {
      setBusy(false);
    }
  };

  const applyCandidateResult = (
    result: Awaited<ReturnType<typeof requestDetectionCandidates>>,
    source: string,
  ) => {
    if (result.status !== "ok") {
      // A failed or unavailable request is never reported as "nothing found".
      setError(
        result.message ||
          t(`detectionDatasets.annotation.candidateStatus.${result.status}`),
      );
      return;
    }

    if (result.candidates.length === 0) {
      setInfo(t("detectionDatasets.annotation.detectNone"));
      return;
    }

    setDrafts((current) => [
      ...current,
      ...result.candidates.map((candidate, index) => ({
        id: `${source}-${Date.now()}-${index}`,
        box: [
          candidate.box[0],
          candidate.box[1],
          candidate.box[2],
          candidate.box[3],
        ] as Box,
        label: candidate.label,
        confidence: candidate.confidence,
        source,
        adjusted: false,
      })),
    ]);
    setInfo(t("detectionDatasets.annotation.candidatesReturned"));
  };

  const handleDetect = async () => {
    setBusy(true);
    setError(null);
    setInfo(null);

    try {
      const result = await requestDetectionCandidates(
        dataset.dataset_id,
        image.image_id,
      );
      applyCandidateResult(result, "auto_detect");
    } catch (detectError: unknown) {
      setError(getDetectionDatasetErrorMessage(detectError));
    } finally {
      setBusy(false);
    }
  };

  const handleSegment = async () => {
    setBusy(true);
    setError(null);
    setInfo(null);

    try {
      const result = await requestSegmentationCandidates(
        dataset.dataset_id,
        image.image_id,
        {
          positive_points: positivePoints.map(([x, y]) => ({ x, y })),
          negative_points: negativePoints.map(([x, y]) => ({ x, y })),
          box: promptBox
            ? {
                x1: promptBox[0],
                y1: promptBox[1],
                x2: promptBox[2],
                y2: promptBox[3],
              }
            : null,
        },
      );
      applyCandidateResult(result, "segmentation");
    } catch (segmentError: unknown) {
      setError(getDetectionDatasetErrorMessage(segmentError));
    } finally {
      setBusy(false);
    }
  };

  const handleConfirmDraft = async (draft: Draft) => {
    const resolved = resolveLabelId(draft.label);

    if (!resolved) {
      setError(t("detectionDatasets.annotation.noLabelSelected"));
      return;
    }

    setBusy(true);
    setError(null);

    try {
      await createAnnotation(dataset.dataset_id, image.image_id, {
        label_id: resolved,
        x1: draft.box[0],
        y1: draft.box[1],
        x2: draft.box[2],
        y2: draft.box[3],
        source: draft.source,
        corrected: draft.adjusted,
      });
      setDrafts((current) => current.filter((entry) => entry.id !== draft.id));
      setSelectedDraftId(null);
      setInfo(t("detectionDatasets.annotation.created"));
      onChanged();
    } catch (confirmError: unknown) {
      setError(getDetectionDatasetErrorMessage(confirmError));
    } finally {
      setBusy(false);
    }
  };

  const selectedBox = useMemo<Box | null>(() => {
    if (selectedDraftId) {
      const draft = drafts.find((entry) => entry.id === selectedDraftId);

      if (draft) {
        return draftBox(draft);
      }
    }

    if (selectedAnnotationId) {
      const annotation = image.annotations.find(
        (entry) => entry.annotation_id === selectedAnnotationId,
      );

      if (annotation) {
        return annotationBox(annotation);
      }
    }

    return null;
  }, [
    annotationBox,
    draftBox,
    drafts,
    image.annotations,
    selectedAnnotationId,
    selectedDraftId,
  ]);

  const sourceLabel = (source: string) => {
    switch (source) {
      case "manual":
        return t("detectionDatasets.annotation.source.manual");
      case "auto_detect":
        return t("detectionDatasets.annotation.source.auto_detect");
      case "segmentation":
        return t("detectionDatasets.annotation.source.segmentation");
      default:
        return t("detectionDatasets.annotation.source.unknown");
    }
  };

  return (
    <div className="flex flex-col gap-4 lg:flex-row">
      <div className="flex-1">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <span className="text-sm font-medium">
            {t("detectionDatasets.annotation.label")}
          </span>
          <Select value={labelId} onValueChange={setLabelId}>
            <SelectTrigger className="w-56">
              <SelectValue
                placeholder={t("detectionDatasets.annotation.labelPlaceholder")}
              />
            </SelectTrigger>
            <SelectContent>
              {dataset.labels.map((label) => (
                <SelectItem key={label.label_id} value={label.label_id}>
                  {label.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <span className="text-xs text-muted-foreground">
            {t("detectionDatasets.annotation.drawHint")}
          </span>
        </div>

        {error ? (
          <Alert variant="destructive" className="mb-2">
            <AlertTitle>
              {t("detectionDatasets.annotation.errorTitle")}
            </AlertTitle>
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        ) : null}

        {info ? (
          <Alert className="mb-2">
            <AlertDescription>{info}</AlertDescription>
          </Alert>
        ) : null}

        <div className="relative inline-block select-none">
          {imageUrl ? (
            <img
              src={imageUrl}
              alt={t("detectionDatasets.annotation.imageAlt")}
              className="max-w-full rounded border"
            />
          ) : (
            <div className="flex h-64 w-96 items-center justify-center rounded border text-sm text-muted-foreground">
              {t("detectionDatasets.annotation.loadingImage")}
            </div>
          )}
          <svg
            ref={svgRef}
            className="absolute inset-0 h-full w-full cursor-crosshair"
            viewBox={`0 0 ${image.width} ${image.height}`}
            preserveAspectRatio="none"
            onMouseDown={handleMouseDown}
            onMouseMove={handleMouseMove}
            onMouseUp={() => {
              void commitDrag();
            }}
            onMouseLeave={() => {
              void commitDrag();
            }}
          >
            {image.annotations.map((annotation) => {
              const box = annotationBox(annotation);
              const selected =
                annotation.annotation_id === selectedAnnotationId;

              return (
                <g key={annotation.annotation_id}>
                  <rect
                    x={box[0]}
                    y={box[1]}
                    width={Math.max(1, box[2] - box[0])}
                    height={Math.max(1, box[3] - box[1])}
                    fill="none"
                    stroke={selected ? "#f59e0b" : "#22c55e"}
                    strokeWidth={selected ? 4 : 2}
                    onMouseDown={(event) => {
                      event.stopPropagation();
                      const point = toImagePoint(event);

                      if (!point) {
                        return;
                      }

                      setSelectedAnnotationId(annotation.annotation_id);
                      setSelectedDraftId(null);
                      setDrag({
                        kind: "move",
                        target: "annotation",
                        id: annotation.annotation_id,
                        startX: point[0] - box[0],
                        startY: point[1] - box[1],
                        origin: [
                          annotation.x1,
                          annotation.y1,
                          annotation.x2,
                          annotation.y2,
                        ],
                      });
                    }}
                  />
                  {selected
                    ? HANDLES.map((handle) => {
                        const x =
                          handle === "nw" || handle === "sw" ? box[0] : box[2];
                        const y =
                          handle === "nw" || handle === "ne" ? box[1] : box[3];
                        const size = Math.max(6, image.width / 100);

                        return (
                          <rect
                            key={handle}
                            x={x - size / 2}
                            y={y - size / 2}
                            width={size}
                            height={size}
                            fill="#f59e0b"
                            onMouseDown={(event) => {
                              event.stopPropagation();
                              setDrag({
                                kind: "resize",
                                target: "annotation",
                                id: annotation.annotation_id,
                                handle,
                                origin: [
                                  annotation.x1,
                                  annotation.y1,
                                  annotation.x2,
                                  annotation.y2,
                                ],
                              });
                            }}
                          />
                        );
                      })
                    : null}
                </g>
              );
            })}

            {drafts.map((draft) => {
              const box = draftBox(draft);
              const selected = draft.id === selectedDraftId;

              return (
                <rect
                  key={draft.id}
                  x={box[0]}
                  y={box[1]}
                  width={Math.max(1, box[2] - box[0])}
                  height={Math.max(1, box[3] - box[1])}
                  fill="none"
                  stroke={selected ? "#f59e0b" : "#38bdf8"}
                  strokeWidth={selected ? 4 : 2}
                  strokeDasharray="8 6"
                  onMouseDown={(event) => {
                    event.stopPropagation();
                    const point = toImagePoint(event);

                    if (!point) {
                      return;
                    }

                    setSelectedDraftId(draft.id);
                    setSelectedAnnotationId(null);
                    setDrag({
                      kind: "move",
                      target: "draft",
                      id: draft.id,
                      startX: point[0] - box[0],
                      startY: point[1] - box[1],
                      origin: draft.box,
                    });
                  }}
                />
              );
            })}

            {drag?.kind === "new" && preview ? (
              <rect
                x={preview[0]}
                y={preview[1]}
                width={Math.max(1, preview[2] - preview[0])}
                height={Math.max(1, preview[3] - preview[1])}
                fill="none"
                stroke="#a855f7"
                strokeWidth={2}
                strokeDasharray="4 4"
              />
            ) : null}

            {promptBox ? (
              <rect
                x={promptBox[0]}
                y={promptBox[1]}
                width={Math.max(1, promptBox[2] - promptBox[0])}
                height={Math.max(1, promptBox[3] - promptBox[1])}
                fill="none"
                stroke="#ec4899"
                strokeWidth={2}
                strokeDasharray="2 6"
              />
            ) : null}

            {positivePoints.map(([x, y], index) => (
              <circle
                key={`positive-${index}`}
                cx={x}
                cy={y}
                r={Math.max(4, image.width / 150)}
                fill="#22c55e"
                stroke="#ffffff"
              />
            ))}
            {negativePoints.map(([x, y], index) => (
              <circle
                key={`negative-${index}`}
                cx={x}
                cy={y}
                r={Math.max(4, image.width / 150)}
                fill="#ef4444"
                stroke="#ffffff"
              />
            ))}
          </svg>
        </div>
      </div>

      <div className="flex w-full flex-col gap-4 lg:w-96">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              {t("detectionDatasets.annotation.annotations")}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-2">
            {image.annotations.length === 0 ? (
              <span className="text-sm text-muted-foreground">
                {t("detectionDatasets.annotation.noAnnotations")}
              </span>
            ) : null}
            {image.annotations.map((annotation) => (
              <div
                key={annotation.annotation_id}
                className="flex items-center justify-between gap-2 rounded border p-2"
                onClick={() => {
                  setSelectedAnnotationId(annotation.annotation_id);
                  setSelectedDraftId(null);
                }}
              >
                <div className="flex flex-col">
                  <span className="text-sm font-medium">
                    {labelNames.get(annotation.label_id) ??
                      t("detectionDatasets.annotation.unknownLabel")}
                  </span>
                  <span className="text-xs text-muted-foreground">
                    {sourceLabel(annotation.source)}
                    {annotation.corrected
                      ? `, ${t("detectionDatasets.annotation.corrected")}`
                      : ""}
                  </span>
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="text-destructive hover:text-destructive"
                  disabled={busy}
                  onClick={(event) => {
                    event.stopPropagation();
                    void handleDelete(annotation.annotation_id);
                  }}
                >
                  <LuTrash2 />
                  {t("button.delete", { ns: "common" })}
                </Button>
              </div>
            ))}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              {t("detectionDatasets.annotation.candidates")}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => {
                  void handleDetect();
                }}
              >
                <LuScan />
                {t("detectionDatasets.annotation.detect")}
              </Button>
              <Button
                type="button"
                size="sm"
                variant={pointMode === "positive" ? "default" : "outline"}
                onClick={() =>
                  setPointMode((mode) =>
                    mode === "positive" ? "none" : "positive",
                  )
                }
              >
                <LuCrosshair />
                {t("detectionDatasets.annotation.positivePoint")}
              </Button>
              <Button
                type="button"
                size="sm"
                variant={pointMode === "negative" ? "default" : "outline"}
                onClick={() =>
                  setPointMode((mode) =>
                    mode === "negative" ? "none" : "negative",
                  )
                }
              >
                <LuCrosshair />
                {t("detectionDatasets.annotation.negativePoint")}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={!selectedBox}
                onClick={() => setPromptBox(selectedBox)}
              >
                {t("detectionDatasets.annotation.useSelectedBox")}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={
                  !promptBox &&
                  positivePoints.length === 0 &&
                  negativePoints.length === 0
                }
                onClick={() => {
                  setPromptBox(null);
                  setPositivePoints([]);
                  setNegativePoints([]);
                }}
              >
                <LuEraser />
                {t("detectionDatasets.annotation.clearPrompts")}
              </Button>
              <Button
                type="button"
                size="sm"
                disabled={
                  busy ||
                  (positivePoints.length === 0 &&
                    negativePoints.length === 0 &&
                    !promptBox)
                }
                onClick={() => {
                  void handleSegment();
                }}
              >
                {t("detectionDatasets.annotation.requestSegmentation")}
              </Button>
            </div>

            {drafts.length === 0 ? (
              <span className="text-sm text-muted-foreground">
                {t("detectionDatasets.annotation.noCandidates")}
              </span>
            ) : null}

            {drafts.map((draft) => (
              <div
                key={draft.id}
                className="flex flex-col gap-2 rounded border border-dashed p-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-medium">{draft.label}</span>
                  <Badge variant="outline">
                    {t("detectionDatasets.annotation.unconfirmed")}
                  </Badge>
                </div>
                <span className="text-xs text-muted-foreground">
                  {sourceLabel(draft.source)}
                  {draft.confidence === undefined
                    ? ""
                    : `, ${t("detectionDatasets.annotation.confidence", {
                        value: Math.round(draft.confidence * 100),
                      })}`}
                  {draft.adjusted
                    ? `, ${t("detectionDatasets.annotation.corrected")}`
                    : ""}
                </span>
                <div className="flex flex-wrap gap-2">
                  <Button
                    type="button"
                    size="sm"
                    disabled={busy}
                    onClick={() => {
                      void handleConfirmDraft(draft);
                    }}
                  >
                    {t("detectionDatasets.annotation.confirm")}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setSelectedDraftId(draft.id);
                      setSelectedAnnotationId(null);
                      setInfo(t("detectionDatasets.annotation.adjustHint"));
                    }}
                  >
                    {t("detectionDatasets.annotation.adjust")}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    onClick={() =>
                      setDrafts((current) =>
                        current.filter((entry) => entry.id !== draft.id),
                      )
                    }
                  >
                    {t("detectionDatasets.annotation.discard")}
                  </Button>
                </div>
              </div>
            ))}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
