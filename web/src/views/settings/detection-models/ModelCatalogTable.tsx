import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import {
  LuPlay,
  LuPlus,
  LuRefreshCw,
  LuSquare,
  LuTrash2,
} from "react-icons/lu";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import type { DetectionModelAsset } from "@/types/detectionModels";
import type { FrigateConfig } from "@/types/frigateConfig";
import { resolveCameraName } from "@/hooks/use-camera-friendly-name";
import { DEFAULT_SCENE, getSceneLabel } from "@/utils/modelUtil";
import ModelGovernanceCell from "./ModelGovernanceCell";
import ModelOptimizationCell from "./ModelOptimizationCell";
import {
  formatBytes,
  formatSpeed,
  modelFileLabel,
  type DetectionModelCatalogRow,
} from "./utils";

type ModelCatalogTableProps = {
  config: FrigateConfig;
  rows: DetectionModelCatalogRow[];
  isAdmin: boolean;
  validatingId?: string;
  lifecycleBusyScene?: string;
  onImport: () => void;
  onOpenAdvanced: () => void;
  onAdd: (asset: DetectionModelAsset) => void;
  onDelete: (asset: DetectionModelAsset) => void;
  onValidate: (asset: DetectionModelAsset) => void;
  onSetDefault: (scene: string) => void;
  onStart: (scene: string) => void;
  onStop: (scene: string) => void;
};

function statusLabel(t: TFunction, state: DetectionModelCatalogRow["state"]) {
  return t(`detectionModels.manage.status.${state}`, {
    ns: "views/settings",
  });
}

function statusHint(t: TFunction, state: DetectionModelCatalogRow["state"]) {
  if (state === "unknown") {
    return t("detectionModels.manage.status.hint", { ns: "views/settings" });
  }

  return t(`detectionModels.manage.status.${state}Hint`, {
    ns: "views/settings",
  });
}

function statusClassName(state: DetectionModelCatalogRow["state"]) {
  switch (state) {
    case "running":
      return "border-success/40 text-success";
    case "starting":
    case "stopping":
      return "border-amber-500/40 text-amber-500";
    case "error":
      return "border-destructive/40 text-destructive";
    case "stopped":
      return "border-muted-foreground/40 text-muted-foreground";
    default:
      return undefined;
  }
}

function sourceLabel(t: TFunction, source: DetectionModelCatalogRow["source"]) {
  switch (source) {
    case "plus":
      return t("detectionModels.manage.source.plus", {
        ns: "views/settings",
      });
    case "upload":
      return t("detectionModels.manage.source.upload", {
        ns: "views/settings",
      });
    case "url":
      return t("detectionModels.manage.source.url", {
        ns: "views/settings",
      });
    case "imported":
      return t("detectionModels.manage.source.imported", {
        ns: "views/settings",
      });
    case "trained":
      return t("detectionModels.manage.source.trained", {
        ns: "views/settings",
      });
    default:
      return t("detectionModels.manage.source.config", {
        ns: "views/settings",
      });
  }
}

export default function ModelCatalogTable({
  config,
  rows,
  isAdmin,
  validatingId,
  lifecycleBusyScene,
  onImport,
  onOpenAdvanced,
  onAdd,
  onDelete,
  onValidate,
  onSetDefault,
  onStart,
  onStop,
}: ModelCatalogTableProps) {
  const { t } = useTranslation(["views/settings", "common"]);

  if (rows.length === 0) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("detectionModels.manage.catalog.emptyTitle")}
          </CardTitle>
          <CardDescription>
            {t("detectionModels.manage.catalog.emptyDescription")}
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-wrap gap-2">
          {isAdmin ? (
            <Button type="button" onClick={onImport} className="gap-2">
              <LuPlus className="size-4" />
              {t("detectionModels.manage.importModel")}
            </Button>
          ) : null}
          <Button type="button" variant="outline" onClick={onOpenAdvanced}>
            {t("detectionModels.manage.openAdvanced")}
          </Button>
        </CardContent>
      </Card>
    );
  }

  return (
    <div className="rounded-lg border bg-card">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>{t("detectionModels.manage.catalog.scene")}</TableHead>
            <TableHead>{t("detectionModels.manage.catalog.file")}</TableHead>
            <TableHead>
              {t("detectionModels.manage.catalog.hardware")}
            </TableHead>
            <TableHead>{t("detectionModels.manage.catalog.cameras")}</TableHead>
            <TableHead>{t("detectionModels.manage.catalog.source")}</TableHead>
            <TableHead>{t("detectionModels.manage.catalog.status")}</TableHead>
            <TableHead>
              {t("detectionModels.manage.optimization.title")}
            </TableHead>
            <TableHead>
              {t("detectionModels.manage.governance.title")}
            </TableHead>
            <TableHead>{t("detectionModels.manage.catalog.speed")}</TableHead>
            <TableHead className="text-right">
              {t("detectionModels.manage.catalog.actions")}
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => {
            const fileLabel = modelFileLabel(row.model, row.asset);
            const asset = row.asset;
            const size = formatBytes(row.asset?.total_size ?? row.asset?.size);
            const speed = formatSpeed(row.inferenceSpeed);
            const isDefault = row.configured && row.scene === DEFAULT_SCENE;
            const cameras = row.cameras.map((camera) =>
              resolveCameraName(config, camera),
            );

            return (
              <TableRow key={row.key}>
                <TableCell className="align-top">
                  <div className="flex flex-col gap-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">
                        {row.configured
                          ? getSceneLabel(t, row.scene)
                          : t("detectionModels.manage.catalog.notConfigured")}
                      </span>
                      {isDefault ? (
                        <Badge variant="secondary">
                          {t("detectionModels.scenes.default")}
                        </Badge>
                      ) : null}
                    </div>
                    {row.model?.plus?.name ? (
                      <span className="text-xs text-muted-foreground">
                        {row.model.plus.name}
                      </span>
                    ) : null}
                    {!row.configured && asset ? (
                      <span className="max-w-48 truncate text-xs text-muted-foreground">
                        {asset.model_id}
                      </span>
                    ) : null}
                  </div>
                </TableCell>
                <TableCell className="align-top">
                  <div className="flex max-w-56 flex-col gap-1">
                    <span className="break-all">
                      {fileLabel || t("detectionModels.manage.unknown")}
                    </span>
                    <div className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
                      {row.asset?.format ? (
                        <span>{row.asset.format.toUpperCase()}</span>
                      ) : null}
                      {size ? <span>{size}</span> : null}
                      {row.asset ? (
                        <Badge variant="outline" className="text-xs">
                          {row.asset.license &&
                          row.asset.license !== "unspecified"
                            ? row.asset.license
                            : t(
                                "detectionModels.manage.catalog.licenseUndeclared",
                              )}
                        </Badge>
                      ) : null}
                    </div>
                  </div>
                </TableCell>
                <TableCell className="align-top">
                  <span className="break-all text-sm">
                    {row.devices.length > 0
                      ? row.devices.join(", ")
                      : t("detectionModels.manage.catalog.noHardware")}
                  </span>
                </TableCell>
                <TableCell className="align-top">
                  {cameras.length > 0 ? (
                    <span className="text-sm">{cameras.join(", ")}</span>
                  ) : (
                    <span className="text-sm text-muted-foreground">
                      {t("detectionModels.manage.catalog.noCameras")}
                    </span>
                  )}
                </TableCell>
                <TableCell className="align-top">
                  <div className="flex max-w-56 flex-col gap-1">
                    <Badge variant="outline">
                      {sourceLabel(t, row.source)}
                    </Badge>
                    {row.source === "trained" && asset ? (
                      <div className="flex flex-col gap-0.5 text-xs text-muted-foreground">
                        <span>
                          {t(
                            "detectionModels.manage.catalog.trainedBaseModel",
                            {
                              name:
                                asset.training?.base_model ??
                                t("detectionModels.manage.unknown"),
                            },
                          )}
                        </span>
                        <span>
                          {t("detectionModels.manage.catalog.trainedDataset", {
                            version:
                              asset.training?.dataset_version ??
                              t("detectionModels.manage.unknown"),
                          })}
                        </span>
                        <span className="break-all">
                          {t("detectionModels.manage.catalog.trainedJob", {
                            job:
                              asset.training?.job_id ??
                              t("detectionModels.manage.unknown"),
                          })}
                        </span>
                      </div>
                    ) : null}
                  </div>
                </TableCell>
                <TableCell className="align-top">
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Badge
                        variant="outline"
                        className={
                          row.configured
                            ? statusClassName(row.state)
                            : undefined
                        }
                      >
                        {!row.configured
                          ? t("detectionModels.manage.status.notConfigured")
                          : statusLabel(t, row.state)}
                      </Badge>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-64">
                      {!row.configured
                        ? t("detectionModels.manage.status.notConfiguredHint")
                        : statusHint(t, row.state)}
                    </TooltipContent>
                  </Tooltip>
                </TableCell>
                <TableCell className="align-top">
                  <ModelOptimizationCell optimization={row.optimization} />
                </TableCell>
                <TableCell className="align-top">
                  <ModelGovernanceCell
                    config={config}
                    governance={row.governance}
                    state={row.state}
                  />
                </TableCell>
                <TableCell className="align-top">
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <span className="text-sm">
                        {row.configured && row.state !== "running"
                          ? t("detectionModels.manage.status.speedUnavailable")
                          : (speed ?? t("detectionModels.manage.unknown"))}
                      </span>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-64">
                      {t("detectionModels.manage.speedHint")}
                    </TooltipContent>
                  </Tooltip>
                </TableCell>
                <TableCell className="align-top">
                  <div className="flex flex-wrap justify-end gap-2">
                    {row.configured && isAdmin ? (
                      row.state === "running" || row.state === "stopping" ? (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="text-destructive hover:text-destructive"
                          onClick={() => onStop(row.scene)}
                          disabled={
                            row.state === "stopping" ||
                            lifecycleBusyScene === row.scene
                          }
                        >
                          {row.state === "stopping" ? (
                            <LuRefreshCw className="animate-spin" />
                          ) : (
                            <LuSquare />
                          )}
                          {row.state === "stopping"
                            ? t("detectionModels.manage.stopping")
                            : t("detectionModels.manage.stop")}
                        </Button>
                      ) : (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          onClick={() => onStart(row.scene)}
                          disabled={
                            row.state === "starting" ||
                            row.state === "unknown" ||
                            lifecycleBusyScene === row.scene
                          }
                        >
                          {row.state === "starting" ? (
                            <LuRefreshCw className="animate-spin" />
                          ) : (
                            <LuPlay />
                          )}
                          {row.state === "starting"
                            ? t("detectionModels.manage.starting")
                            : t("detectionModels.manage.start")}
                        </Button>
                      )
                    ) : null}
                    {row.configured && !isDefault && isAdmin ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        onClick={() => onSetDefault(row.scene)}
                      >
                        {t("detectionModels.manage.default.setDefault")}
                      </Button>
                    ) : null}
                    {!row.configured && asset && isAdmin ? (
                      <Button
                        type="button"
                        size="sm"
                        onClick={() => onAdd(asset)}
                      >
                        {t("detectionModels.manage.catalog.addToConfig")}
                      </Button>
                    ) : null}
                    {asset && isAdmin ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        onClick={() => onValidate(asset)}
                        disabled={validatingId === asset.model_id}
                        aria-label={t(
                          "detectionModels.manage.catalog.validateModel",
                          { model: asset.original_filename ?? asset.model_id },
                        )}
                      >
                        <LuRefreshCw
                          className={
                            validatingId === asset.model_id
                              ? "animate-spin"
                              : undefined
                          }
                        />
                        {t("detectionModels.manage.catalog.validate")}
                      </Button>
                    ) : null}
                    {asset && row.source !== "plus" && isAdmin ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        className="text-destructive hover:text-destructive"
                        onClick={() => onDelete(asset)}
                        aria-label={t(
                          "detectionModels.manage.catalog.deleteModel",
                          { model: asset.original_filename ?? asset.model_id },
                        )}
                      >
                        <LuTrash2 />
                        {t("button.delete", { ns: "common" })}
                      </Button>
                    ) : null}
                  </div>
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </div>
  );
}
