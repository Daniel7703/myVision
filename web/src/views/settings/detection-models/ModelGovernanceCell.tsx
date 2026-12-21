import { useTranslation } from "react-i18next";
import { badgeVariants } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import { resolveCameraName } from "@/hooks/use-camera-friendly-name";
import type { FrigateConfig } from "@/types/frigateConfig";
import type { DetectorRuntimeState } from "@/types/stats";
import type { ModelGovernanceState, ModelGovernanceSummary } from "./utils";

type ModelGovernanceCellProps = {
  config: FrigateConfig;
  governance: ModelGovernanceSummary;
  state: DetectorRuntimeState;
};

function stateClassName(state: ModelGovernanceState) {
  switch (state) {
    case "enabled":
      return "border-success/40 text-success";
    case "mixed":
      return "border-amber-500/40 text-amber-500";
    case "disabled":
      return "border-muted-foreground/40 text-muted-foreground";
    default:
      return "border-dashed border-muted-foreground/40 text-muted-foreground";
  }
}

/**
 * The detection governance state of one catalog row.
 *
 * Every value the stats payload marks unavailable is shown as the explicit
 * unknown state, never as zero and never as the value from before a stop.
 */
export default function ModelGovernanceCell({
  config,
  governance,
  state,
}: ModelGovernanceCellProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const unknown = t("detectionModels.manage.unknown");
  // only a state that is known to be not running explains cleared values, an
  // unknown state has not reported anything yet
  const cleared = state !== "running" && state !== "unknown";

  let stateText: string;
  switch (governance.state) {
    case "enabled":
      stateText = t("detectionModels.manage.governance.state_enabled");
      break;
    case "disabled":
      stateText = t("detectionModels.manage.governance.state_disabled");
      break;
    case "mixed":
      stateText = t("detectionModels.manage.governance.state_mixed");
      break;
    default:
      // nothing has reported governance for this model, so the state is shown
      // as its own state
      stateText = unknown;
      break;
  }

  const cameraDetails = governance.cameras.map((camera) => ({
    camera: camera.camera,
    detail: t("detectionModels.manage.governance.cameraDetail", {
      tier:
        camera.tier === null
          ? unknown
          : t(`detectionModels.governance.tiers.${camera.tier}`, {
              ns: "views/settings",
              defaultValue: camera.tier,
            }),
      cap:
        camera.maxFps === null
          ? unknown
          : t("detectionModels.manage.governance.fpsValue", {
              fps: camera.maxFps,
            }),
      dropped:
        camera.droppedFrames === null ? unknown : String(camera.droppedFrames),
    }),
  }));

  const detectorDetails = governance.detectors.map((detector) => ({
    name: detector.name,
    detail: t("detectionModels.manage.governance.latencyDetail", {
      p50:
        detector.p50 === null
          ? unknown
          : t("detectionModels.manage.governance.msValue", {
              value: detector.p50.toFixed(1),
            }),
      p95:
        detector.p95 === null
          ? unknown
          : t("detectionModels.manage.governance.msValue", {
              value: detector.p95.toFixed(1),
            }),
      p99:
        detector.p99 === null
          ? unknown
          : t("detectionModels.manage.governance.msValue", {
              value: detector.p99.toFixed(1),
            }),
    }),
  }));

  return (
    <div className="flex max-w-64 flex-col items-start gap-1">
      <span
        className={cn(
          badgeVariants({ variant: "outline" }),
          stateClassName(governance.state),
        )}
      >
        {stateText}
      </span>
      {cleared ? (
        <span className="text-xs text-muted-foreground">
          {t("detectionModels.manage.governance.clearedNote")}
        </span>
      ) : null}
      {cameraDetails.length === 0 ? (
        <span className="text-xs text-muted-foreground">
          {t("detectionModels.manage.governance.nothingReported")}
        </span>
      ) : (
        cameraDetails.map((camera) => (
          <div key={camera.camera} className="flex flex-col gap-0.5">
            <span className="break-all text-xs">
              {resolveCameraName(config, camera.camera)}
            </span>
            <span className="break-words text-xs text-muted-foreground">
              {camera.detail}
            </span>
          </div>
        ))
      )}
      {detectorDetails.map((detector) => (
        <div key={detector.name} className="flex flex-col gap-0.5">
          <span className="break-all text-xs">{detector.name}</span>
          <span className="break-words text-xs text-muted-foreground">
            {detector.detail}
          </span>
        </div>
      ))}
    </div>
  );
}
