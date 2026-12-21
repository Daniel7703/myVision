import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { badgeVariants } from "@/components/ui/badge";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import type {
  ModelOptimizationProbe,
  ModelOptimizationSource,
  ModelOptimizationState,
  ModelOptimizationVerification,
} from "@/types/stats";
import type { ModelOptimizationSummary } from "./utils";

type ModelOptimizationCellProps = {
  optimization: ModelOptimizationSummary;
};

type OptimizationDetailProps = {
  label: string;
  value?: string;
};

function stateLabel(t: TFunction, state: ModelOptimizationState) {
  switch (state) {
    case "optimizing":
      return t("detectionModels.manage.optimization.state_optimizing");
    case "failed":
      return t("detectionModels.manage.optimization.state_failed");
    case "optimized":
      return t("detectionModels.manage.optimization.state_optimized");
    case "not_optimized":
      return t("detectionModels.manage.optimization.state_not_optimized");
    default:
      return t("detectionModels.manage.optimization.state_unknown");
  }
}

function stateHint(t: TFunction, state: ModelOptimizationState) {
  switch (state) {
    case "optimizing":
      return t("detectionModels.manage.optimization.state_optimizing_hint");
    case "failed":
      return t("detectionModels.manage.optimization.state_failed_hint");
    case "optimized":
      return t("detectionModels.manage.optimization.state_optimized_hint");
    case "not_optimized":
      return t("detectionModels.manage.optimization.state_not_optimized_hint");
    default:
      return t("detectionModels.manage.optimization.state_unknown_hint");
  }
}

function stateClassName(state: ModelOptimizationState) {
  switch (state) {
    case "optimized":
      return "border-success/40 text-success";
    case "optimizing":
      return "border-amber-500/40 text-amber-500";
    case "failed":
      return "border-destructive/40 text-destructive";
    case "not_optimized":
      return "border-muted-foreground/40 text-muted-foreground";
    default:
      // nothing has reported a status, so the state is shown as its own state
      return "border-dashed border-muted-foreground/40 text-muted-foreground";
  }
}

function sourceLabel(
  t: TFunction,
  source: ModelOptimizationSource | null,
): string | undefined {
  switch (source) {
    case "auto_export":
      return t("detectionModels.manage.optimization.source_auto_export");
    case "cache":
      return t("detectionModels.manage.optimization.source_cache");
    default:
      return undefined;
  }
}

function probeStatus(
  t: TFunction,
  probe: ModelOptimizationProbe,
  selectedKey: string | null,
) {
  if (selectedKey && probe.key === selectedKey) {
    return t("detectionModels.manage.optimization.probe_selected");
  }

  if (probe.available) {
    return t("detectionModels.manage.optimization.probe_available");
  }

  return (
    probe.reason?.trim() ||
    t("detectionModels.manage.optimization.probe_skipped")
  );
}

function verificationLabel(
  t: TFunction,
  verification: ModelOptimizationVerification,
) {
  if (!verification.completed) {
    return t("detectionModels.manage.optimization.verification_incomplete");
  }

  return verification.passed
    ? t("detectionModels.manage.optimization.verification_passed")
    : t("detectionModels.manage.optimization.verification_failed");
}

function OptimizationDetail({ label, value }: OptimizationDetailProps) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-xs font-medium">{label}</span>
      {value ? (
        <span className="break-words text-xs text-muted-foreground">
          {value}
        </span>
      ) : null}
    </div>
  );
}

/**
 * The hardware optimization status of one catalog row.
 *
 * The cell keeps the state, backend, format, source, and reason visible, and
 * the popover adds the probe diagnostics for every candidate backend.
 */
export default function ModelOptimizationCell({
  optimization,
}: ModelOptimizationCellProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const state = optimization.state;
  const backend = optimization.backend_label || optimization.backend || "";
  const artifactFormat = optimization.artifact_format || "";
  const source = sourceLabel(t, optimization.source);
  const reason = (optimization.reason || "").trim();
  const verification = optimization.verification ?? null;
  const probes = optimization.probes ?? [];

  return (
    <div className="flex max-w-56 flex-col items-start gap-1">
      <Popover>
        <PopoverTrigger asChild>
          <button
            type="button"
            className={cn(
              badgeVariants({ variant: "outline" }),
              stateClassName(state),
            )}
          >
            {stateLabel(t, state)}
          </button>
        </PopoverTrigger>
        <PopoverContent
          align="start"
          className="max-h-80 w-72 max-w-[calc(100vw-2rem)] overflow-y-auto"
        >
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <span className="text-sm font-medium">
                {stateLabel(t, state)}
              </span>
              <span className="text-xs text-muted-foreground">
                {stateHint(t, state)}
              </span>
            </div>
            {backend ? (
              <OptimizationDetail
                label={t(
                  "detectionModels.manage.optimization.selected_backend",
                )}
                value={backend}
              />
            ) : null}
            {artifactFormat ? (
              <OptimizationDetail
                label={t("detectionModels.manage.optimization.artifact_format")}
                value={artifactFormat}
              />
            ) : null}
            {source ? (
              <OptimizationDetail
                label={t("detectionModels.manage.optimization.source")}
                value={source}
              />
            ) : null}
            {reason ? (
              <OptimizationDetail
                label={t("detectionModels.manage.optimization.reason")}
                value={reason}
              />
            ) : null}
            {verification ? (
              <OptimizationDetail
                label={verificationLabel(t, verification)}
                value={(verification.reason || "").trim()}
              />
            ) : null}
            <div className="flex flex-col gap-1">
              <span className="text-xs font-medium">
                {t("detectionModels.manage.optimization.candidates")}
              </span>
              {probes.length === 0 ? (
                <span className="text-xs text-muted-foreground">
                  {t("detectionModels.manage.optimization.no_probes")}
                </span>
              ) : (
                probes.map((probe, index) => (
                  <div
                    key={`${probe.key}:${index}`}
                    className="flex flex-col gap-0.5"
                  >
                    <span className="break-all text-xs">
                      {probe.label || probe.key}
                    </span>
                    <span className="break-words text-xs text-muted-foreground">
                      {probeStatus(t, probe, optimization.backend)}
                    </span>
                  </div>
                ))
              )}
            </div>
          </div>
        </PopoverContent>
      </Popover>
      {backend ? <span className="break-all text-xs">{backend}</span> : null}
      {artifactFormat ? (
        <span className="break-all text-xs text-muted-foreground">
          {artifactFormat}
        </span>
      ) : null}
      {source ? (
        <span className="text-xs text-muted-foreground">{source}</span>
      ) : null}
      {reason ? (
        <span className="break-words text-xs text-muted-foreground">
          {reason}
        </span>
      ) : null}
    </div>
  );
}
