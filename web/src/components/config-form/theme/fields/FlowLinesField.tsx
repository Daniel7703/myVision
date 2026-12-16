import type { FieldPathList, FieldProps } from "@rjsf/utils";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuPlus, LuTrash2 } from "react-icons/lu";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { EntitySwitches } from "@/components/config-form/theme/widgets/EntitySwitches";
import {
  buildObjectLabelOptions,
  getObjectLabelDisplayName,
  normalizeLabelList,
} from "@/components/config-form/theme/widgets/objectLabelOptions";
import { PolygonCanvas } from "@/components/settings/PolygonCanvas";
import { useResizeObserver } from "@/hooks/resize-observer";
import type { ConfigFormContext } from "@/types/configForm";
import type { Polygon } from "@/types/canvas";
import { interpolatePoints } from "@/utils/canvasUtil";

type FlowLine = {
  name: string;
  enabled: boolean;
  coordinates: number[][];
  labels: string[];
  forward: string;
  reverse: string;
  anchor: "bottom_center" | "center";
  hysteresis: number;
  cooldown: number;
  min_consecutive_frames: number;
  max_absent_seconds: number;
};

const COLORS = [
  [34, 197, 94],
  [59, 130, 246],
  [234, 179, 8],
  [168, 85, 247],
  [236, 72, 153],
];

function defaultLine(index: number): FlowLine {
  return {
    name: `line_${index + 1}`,
    enabled: true,
    coordinates: [
      [0.25, 0.5],
      [0.75, 0.5],
    ],
    labels: ["person"],
    forward: "in",
    reverse: "out",
    anchor: "bottom_center",
    hysteresis: 0.02,
    cooldown: 2,
    min_consecutive_frames: 2,
    max_absent_seconds: 2,
  };
}

function nextLineName(lines: FlowLine[]): string {
  let index = lines.length + 1;
  let name = `line_${index}`;
  while (lines.some((line) => line.name === name)) {
    index += 1;
    name = `line_${index}`;
  }
  return name;
}

export function FlowLinesField(props: FieldProps) {
  const { formData, onChange, idSchema, disabled, readonly } = props;
  const formContext = props.registry?.formContext as
    ConfigFormContext | undefined;
  const { t } = useTranslation(["views/settings"]);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [{ width: containerWidth }] = useResizeObserver(containerRef);
  // The observer attaches to refs resolved during render, and the ref is null
  // on the first pass. One post-mount render lets the effect observe the node.
  const [, setRefReady] = useState(false);
  useEffect(() => setRefReady(true), []);
  const [activeIndex, setActiveIndex] = useState(0);
  const fieldPath = useMemo(
    () =>
      (props as { fieldPathId?: { path?: FieldPathList } }).fieldPathId?.path ??
      [],
    [props],
  );

  const lines = useMemo(
    () => (formData as FlowLine[] | undefined) ?? [],
    [formData],
  );
  const camera = formContext?.cameraName ?? "";
  const detect = formContext?.fullCameraConfig?.detect;
  const locked = disabled || readonly;

  const clampedIndex = Math.min(activeIndex, Math.max(lines.length - 1, 0));
  const activeLine = lines[clampedIndex];
  const activeLabels = useMemo(
    () => normalizeLabelList(activeLine?.labels),
    [activeLine],
  );
  const labelOptions = useMemo(
    () =>
      buildObjectLabelOptions({
        fullConfig: formContext?.fullConfig,
        cameraConfig: formContext?.fullCameraConfig,
        extraLabels: lines.flatMap((line) => normalizeLabelList(line.labels)),
      }),
    [formContext?.fullConfig, formContext?.fullCameraConfig, lines],
  );

  const aspectRatio = useMemo(() => {
    if (!detect?.width || !detect?.height) {
      return 16 / 9;
    }
    return detect.width / detect.height;
  }, [detect?.width, detect?.height]);

  const canvasWidth = Math.max(240, Math.round(containerWidth));
  const canvasHeight = Math.max(1, Math.round(canvasWidth / aspectRatio));

  const updateLine = useCallback(
    (index: number, patch: Partial<FlowLine>) => {
      const next = lines.map((line, i) =>
        i === index ? { ...line, ...patch } : line,
      );
      onChange(next, fieldPath);
    },
    [lines, onChange, fieldPath],
  );

  const polygons = useMemo<Polygon[]>(
    () =>
      lines.map((line, index) => {
        const points = interpolatePoints(
          line.coordinates ?? [],
          1,
          1,
          canvasWidth,
          canvasHeight,
        );

        return {
          typeIndex: index,
          camera,
          name: line.name || `line_${index + 1}`,
          type: "zone",
          objects: normalizeLabelList(line.labels),
          points,
          pointsOrder: points.map((_, pointIndex) => pointIndex),
          distances: [],
          isFinished: (line.coordinates ?? []).length === 2,
          color: COLORS[index % COLORS.length],
          enabled: line.enabled,
        };
      }),
    [lines, camera, canvasWidth, canvasHeight],
  );

  const setPolygons = useCallback(
    (value: React.SetStateAction<Polygon[]>) => {
      const next = typeof value === "function" ? value(polygons) : value;
      const active = next[clampedIndex];

      if (!active || !canvasWidth || !canvasHeight) {
        return;
      }

      updateLine(clampedIndex, {
        coordinates: interpolatePoints(
          active.points,
          canvasWidth,
          canvasHeight,
          1,
          1,
        ),
      });
    },
    [polygons, clampedIndex, canvasWidth, canvasHeight, updateLine],
  );

  const addLine = () => {
    const line = defaultLine(lines.length);
    line.name = nextLineName(lines);
    const next = [...lines, line];
    onChange(next, fieldPath);
    setActiveIndex(next.length - 1);
  };

  const removeLine = (index: number) => {
    const next = lines.filter((_, i) => i !== index);
    onChange(next, fieldPath);
    setActiveIndex(Math.max(0, Math.min(index, next.length - 1)));
  };

  return (
    <div className="flex flex-col gap-3" id={idSchema?.$id}>
      <div className="flex items-center justify-between gap-2">
        <div>
          <div className="text-sm font-medium">
            {t("configForm.flowCounting.lines")}
          </div>
          <p className="text-xs text-muted-foreground">
            {t("configForm.flowCounting.linesHelp")}
          </p>
        </div>
        {!locked && (
          <Button type="button" size="sm" variant="outline" onClick={addLine}>
            <LuPlus className="mr-1 size-4" />
            {t("configForm.flowCounting.addLine")}
          </Button>
        )}
      </div>

      {lines.length === 0 ? (
        <Card>
          <CardContent className="p-4 text-sm text-muted-foreground">
            {t("configForm.flowCounting.empty")}
          </CardContent>
        </Card>
      ) : (
        <>
          <div className="flex flex-wrap gap-2">
            {lines.map((line, index) => (
              <Button
                key={`${line.name}-${index}`}
                type="button"
                size="sm"
                variant={index === clampedIndex ? "default" : "outline"}
                onClick={() => setActiveIndex(index)}
              >
                <span
                  className="mr-2 size-2 rounded-full"
                  style={{
                    backgroundColor: `rgb(${COLORS[index % COLORS.length].join(",")})`,
                  }}
                />
                {line.name || `line_${index + 1}`}
              </Button>
            ))}
          </div>

          {activeLine && (
            <div className="grid gap-3 md:grid-cols-2">
              <div className="flex flex-col gap-3">
                <div className="grid gap-1.5">
                  <Label htmlFor={`${idSchema?.$id}-name`}>
                    {t("configForm.flowCounting.name")}
                  </Label>
                  <Input
                    id={`${idSchema?.$id}-name`}
                    value={activeLine.name}
                    disabled={locked}
                    onChange={(e) =>
                      updateLine(clampedIndex, { name: e.target.value })
                    }
                  />
                </div>

                <div className="flex items-center justify-between gap-3">
                  <Label htmlFor={`${idSchema?.$id}-enabled`}>
                    {t("configForm.flowCounting.enabled")}
                  </Label>
                  <Switch
                    id={`${idSchema?.$id}-enabled`}
                    checked={activeLine.enabled}
                    disabled={locked}
                    onCheckedChange={(checked) =>
                      updateLine(clampedIndex, { enabled: checked })
                    }
                  />
                </div>

                <div className="grid gap-1.5" data-testid="flow-line-labels">
                  <Label htmlFor={`${idSchema?.$id}-labels`}>
                    {t("configForm.flowCounting.labels")}
                  </Label>
                  <EntitySwitches
                    id={`${idSchema?.$id}-labels`}
                    entities={labelOptions}
                    selected={activeLabels}
                    onChange={(labels) => updateLine(clampedIndex, { labels })}
                    getDisplayLabel={getObjectLabelDisplayName}
                    summary={t("configForm.objectLabels.summary", {
                      count: activeLabels.length,
                    })}
                    emptyMessage={t("configForm.objectLabels.empty")}
                    searchPlaceholder={t("configForm.searchPlaceholder")}
                    listClassName="relative max-h-none overflow-visible md:max-h-64 md:overflow-y-auto md:overscroll-contain md:scrollbar-container"
                    enableSearch
                    disabled={locked}
                  />
                  <p className="text-xs text-muted-foreground">
                    {t("configForm.flowCounting.labelsHelp")}
                  </p>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div className="grid gap-1.5">
                    <Label htmlFor={`${idSchema?.$id}-forward`}>
                      {t("configForm.flowCounting.forward")}
                    </Label>
                    <Input
                      id={`${idSchema?.$id}-forward`}
                      value={activeLine.forward}
                      disabled={locked}
                      onChange={(e) =>
                        updateLine(clampedIndex, { forward: e.target.value })
                      }
                    />
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor={`${idSchema?.$id}-reverse`}>
                      {t("configForm.flowCounting.reverse")}
                    </Label>
                    <Input
                      id={`${idSchema?.$id}-reverse`}
                      value={activeLine.reverse}
                      disabled={locked}
                      onChange={(e) =>
                        updateLine(clampedIndex, { reverse: e.target.value })
                      }
                    />
                  </div>
                </div>

                <div className="grid gap-1.5">
                  <Label htmlFor={`${idSchema?.$id}-anchor`}>
                    {t("configForm.flowCounting.anchor")}
                  </Label>
                  <Select
                    value={activeLine.anchor ?? "bottom_center"}
                    disabled={locked}
                    onValueChange={(value) =>
                      updateLine(clampedIndex, {
                        anchor: value as FlowLine["anchor"],
                      })
                    }
                  >
                    <SelectTrigger id={`${idSchema?.$id}-anchor`}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="bottom_center">
                        {t("configForm.flowCounting.anchorBottomCenter")}
                      </SelectItem>
                      <SelectItem value="center">
                        {t("configForm.flowCounting.anchorCenter")}
                      </SelectItem>
                    </SelectContent>
                  </Select>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div className="grid gap-1.5">
                    <Label htmlFor={`${idSchema?.$id}-hysteresis`}>
                      {t("configForm.flowCounting.hysteresis")}
                    </Label>
                    <Input
                      id={`${idSchema?.$id}-hysteresis`}
                      type="number"
                      min={0}
                      max={0.5}
                      step={0.01}
                      value={activeLine.hysteresis}
                      disabled={locked}
                      onChange={(e) =>
                        updateLine(clampedIndex, {
                          hysteresis: Math.min(
                            0.5,
                            Math.max(0, Number(e.target.value)),
                          ),
                        })
                      }
                    />
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor={`${idSchema?.$id}-cooldown`}>
                      {t("configForm.flowCounting.cooldown")}
                    </Label>
                    <Input
                      id={`${idSchema?.$id}-cooldown`}
                      type="number"
                      min={0}
                      step={0.5}
                      value={activeLine.cooldown}
                      disabled={locked}
                      onChange={(e) =>
                        updateLine(clampedIndex, {
                          cooldown: Math.max(0, Number(e.target.value)),
                        })
                      }
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div className="grid gap-1.5">
                    <Label htmlFor={`${idSchema?.$id}-min-consecutive-frames`}>
                      {t("configForm.flowCounting.minConsecutiveFrames")}
                    </Label>
                    <Input
                      id={`${idSchema?.$id}-min-consecutive-frames`}
                      type="number"
                      min={1}
                      step={1}
                      value={activeLine.min_consecutive_frames ?? 2}
                      disabled={locked}
                      onChange={(e) =>
                        updateLine(clampedIndex, {
                          min_consecutive_frames: Math.max(
                            1,
                            Math.round(Number(e.target.value) || 1),
                          ),
                        })
                      }
                    />
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor={`${idSchema?.$id}-max-absent-seconds`}>
                      {t("configForm.flowCounting.maxAbsentSeconds")}
                    </Label>
                    <Input
                      id={`${idSchema?.$id}-max-absent-seconds`}
                      type="number"
                      min={0}
                      step={0.1}
                      value={activeLine.max_absent_seconds ?? 2}
                      disabled={locked}
                      onChange={(e) =>
                        updateLine(clampedIndex, {
                          max_absent_seconds: Math.max(
                            0,
                            Number(e.target.value) || 0,
                          ),
                        })
                      }
                    />
                  </div>
                </div>

                {!locked && (
                  <Button
                    type="button"
                    size="sm"
                    variant="destructive"
                    className="self-start"
                    onClick={() => removeLine(clampedIndex)}
                  >
                    <LuTrash2 className="mr-1 size-4" />
                    {t("configForm.flowCounting.removeLine")}
                  </Button>
                )}
              </div>

              <div className="flex flex-col gap-1.5">
                <div
                  ref={containerRef}
                  className="w-full overflow-hidden rounded-lg border border-secondary-foreground bg-background_alt"
                  data-testid="flow-lines-canvas"
                >
                  {camera && (
                    <PolygonCanvas
                      containerRef={containerRef}
                      camera={camera}
                      width={canvasWidth}
                      height={canvasHeight}
                      polygons={polygons}
                      setPolygons={setPolygons}
                      activePolygonIndex={clampedIndex}
                      hoveredPolygonIndex={null}
                      selectedZoneMask={undefined}
                      snapPoints={false}
                      lineMode
                      directionLabels={{
                        forward: activeLine.forward,
                        reverse: activeLine.reverse,
                      }}
                    />
                  )}
                </div>
                <p className="text-xs text-muted-foreground">
                  {t("configForm.flowCounting.canvasHint")}
                </p>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
