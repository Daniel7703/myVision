import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import axios from "axios";
import { toast } from "sonner";
import Heading from "@/components/ui/heading";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
} from "@/components/ui/select";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import RestartDialog from "@/components/overlay/dialog/RestartDialog";
import { useRestart } from "@/api/ws";

type FramePrivacyParam = {
  name: string;
  minimum: number;
  maximum: number;
  default: number;
  integer: boolean;
  description: string;
};

type FramePrivacyKind = {
  name: string;
  description: string;
  available: boolean;
  requires_extra_runtime: boolean;
  params: FramePrivacyParam[];
};

type FramePrivacyComponent = {
  component: string;
  state: string;
  transformed: boolean;
  reason: string | null;
  scope: string | null;
  on_demand: boolean;
  transformed_frames: number;
  reused_frames: number;
  skipped_frames: number;
  transform_fps: number;
};

type FramePrivacySurface = {
  selected: boolean;
  active: boolean;
  state: string;
  transformed: boolean;
  components: FramePrivacyComponent[];
};

type FramePrivacySettings = {
  enabled: boolean;
  kind: string;
  params: Record<string, number>;
  surfaces: Record<string, boolean>;
  extend_to_recording: boolean;
  extend_to_detection: boolean;
  max_fps: number;
  regions: {
    mode: string;
    categories: string[];
    padding: number;
    no_region_fallback: string;
  };
  sources: Record<string, string>;
};

type FramePrivacyCamera = {
  settings: FramePrivacySettings;
  saved?: FramePrivacySettings | null;
  restart_required?: boolean;
  available_categories?: string[];
  unavailable_categories?: string[];
  surfaces: Record<string, FramePrivacySurface>;
  extensions: Record<string, FramePrivacySurface>;
};

type FramePrivacyUntransformablePath = {
  path: string;
  reason: string;
};

type FramePrivacyStatus = {
  cameras: Record<string, FramePrivacyCamera>;
  kinds: FramePrivacyKind[];
  untransformable_paths: FramePrivacyUntransformablePath[];
  generated_at: number;
};

type FramePrivacyDraft = {
  enabled: boolean;
  kind: string;
  params: Record<string, number>;
  surfaces: Record<string, boolean>;
  extend_to_recording: boolean;
  extend_to_detection: boolean;
  max_fps: number;
  regionMode: string;
  regionCategories: string;
  regionPadding: number;
  noRegionFallback: string;
};

const GLOBAL_SCOPE = "__global__";

const SURFACE_KEYS = ["preview", "export", "share", "vision_model_input"];
const EXTENSION_KEYS = ["recording", "detection_input"];
const REGION_MODES = ["full_frame", "detections"];
const NO_REGION_FALLBACKS = ["full_frame", "untransformed"];

function draftFromSettings(settings: FramePrivacySettings): FramePrivacyDraft {
  return {
    enabled: settings.enabled,
    kind: settings.kind,
    params: { ...settings.params },
    surfaces: { ...settings.surfaces },
    extend_to_recording: settings.extend_to_recording,
    extend_to_detection: settings.extend_to_detection,
    max_fps: settings.max_fps,
    regionMode: settings.regions.mode,
    regionCategories: settings.regions.categories.join(", "),
    regionPadding: settings.regions.padding,
    noRegionFallback: settings.regions.no_region_fallback,
  };
}

function parseCategories(value: string): string[] {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

function sectionFromDraft(draft: FramePrivacyDraft) {
  return {
    enabled: draft.enabled,
    kind: draft.kind,
    params: draft.params,
    surfaces: draft.surfaces,
    extend_to_recording: draft.extend_to_recording,
    extend_to_detection: draft.extend_to_detection,
    max_fps: draft.max_fps,
    regions: {
      mode: draft.regionMode,
      categories: parseCategories(draft.regionCategories),
      padding: draft.regionPadding,
      no_region_fallback: draft.noRegionFallback,
    },
  };
}

// Reason sentences the backend sends with a component or an untransformable
// path, mapped to their translation keys. A reason that is not listed here
// (a runtime reason such as an exception text or a budget message) is shown
// as the backend wrote it.
const REASON_KEYS: Record<string, string> = {
  "the restream is served by go2rtc and does not pass through in-process frame processing":
    "framePrivacy.reason.go2rtcRestream",
  "a share delivers a link to the recording player, which is served from recordings and does not pass through in-process frame processing":
    "framePrivacy.reason.sharedLink",
  "the birdseye frame is composed in the output process from the raw camera frames and never passes the transform stage":
    "framePrivacy.reason.birdseyeLatestFrame",
  "the low frame rate preview recorder writes its own still frames and encodes the preview clips from them, so they never pass the transform stage":
    "framePrivacy.reason.previewRecorder",
  "the event thumbnail is made from the frame cached for the tracked object and stored with the event, so it never passes the transform stage":
    "framePrivacy.reason.eventThumbnail",
  "the review thumbnail is written to disk by the review maintainer and served from stored media, so it never passes the transform stage":
    "framePrivacy.reason.reviewThumbnail",
  "the snapshot is extracted from a stored recording file, so the endpoint never passes the transform stage":
    "framePrivacy.reason.recordingsSnapshot",
  "the image handed to the model could not be decoded":
    "framePrivacy.reason.modelImageDecodeFailed",
  "the transformed image could not be encoded":
    "framePrivacy.reason.modelImageEncodeFailed",
  "this frame has no region and the fallback is untransformed":
    "framePrivacy.reason.noRegionUntransformed",
  "transform returned an invalid frame": "framePrivacy.reason.invalidFrame",
  "ValueError: transform returned a region with an unexpected shape":
    "framePrivacy.reason.regionShapeUnexpected",
  "the depth map transform needs a depth model runtime that this deployment does not provide":
    "framePrivacy.reason.depthMapRuntimeMissing",
  "the export failed before a product was written":
    "framePrivacy.reason.exportFailedBeforeProduct",
  "the image product could not be decoded":
    "framePrivacy.reason.imageProductDecodeFailed",
  "the transformed image could not be written":
    "framePrivacy.reason.imageProductWriteFailed",
  "the thumbnail transform failed":
    "framePrivacy.reason.thumbnailTransformFailed",
  "an ffmpeg product has no per frame detections and the no region fallback is untransformed":
    "framePrivacy.reason.ffmpegNoDetections",
};

export default function FramePrivacyView() {
  const { t } = useTranslation(["views/settings", "common"]);
  const { data, isLoading, mutate } = useSWR<FramePrivacyStatus>(
    "frame_privacy",
    { refreshInterval: 10000 },
  );

  const [scope, setScope] = useState<string>(GLOBAL_SCOPE);
  const [draft, setDraft] = useState<FramePrivacyDraft | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [restartDialogOpen, setRestartDialogOpen] = useState(false);
  const { send: sendRestart } = useRestart();
  const appliedBaselineRef = useRef<string | null>(null);

  const cameraNames = useMemo(
    () => Object.keys(data?.cameras ?? {}).sort(),
    [data],
  );

  const current = scope === GLOBAL_SCOPE ? undefined : data?.cameras[scope];

  // The running settings only change on a restart, so a camera whose saved
  // settings are not applied yet is edited from what was saved. The draft is
  // only rebuilt when that baseline changes, so a background refresh never
  // discards an edit in progress.
  const baseline =
    current?.restart_required && current.saved
      ? current.saved
      : current?.settings;
  const baselineKey = baseline ? JSON.stringify(baseline) : null;

  useEffect(() => {
    const key = `${scope}:${baselineKey}`;

    if (appliedBaselineRef.current === key) {
      return;
    }

    appliedBaselineRef.current = key;
    setDraft(baseline ? draftFromSettings(baseline) : null);
  }, [scope, baseline, baselineKey]);

  const selectedKind = useMemo(
    () => data?.kinds.find((kind) => kind.name === draft?.kind),
    [data, draft?.kind],
  );

  const draftCategories = useMemo(
    () => parseCategories(draft?.regionCategories ?? ""),
    [draft?.regionCategories],
  );

  // A label only becomes a region on a camera that tracks it, because the
  // detector drops every other label. A label this camera does not track is
  // reported here instead of silently falling back on every frame.
  const unavailableCategories = useMemo(() => {
    const tracked = current?.available_categories ?? [];
    return draftCategories.filter((label) => !tracked.includes(label));
  }, [current?.available_categories, draftCategories]);

  const save = useCallback(async () => {
    if (!draft) {
      return;
    }

    setIsSaving(true);

    try {
      const section = sectionFromDraft(draft);
      const configData =
        scope === GLOBAL_SCOPE
          ? { frame_privacy: section }
          : { cameras: { [scope]: { frame_privacy: section } } };

      await axios.put("config/set", {
        requires_restart: 1,
        config_data: configData,
      });

      // The transform only follows a restart, so what the running
      // configuration applies stays as it was until the saved settings are
      // applied. Read the status back to tell whether a restart is pending.
      const updated = await mutate();
      const pending = Object.values(updated?.cameras ?? {}).some(
        (camera) => camera.restart_required,
      );

      if (pending) {
        toast.success(t("framePrivacy.toast.savedRestart"));
        setRestartDialogOpen(true);
      } else {
        toast.success(t("framePrivacy.toast.saved"));
      }
    } catch (error) {
      toast.error(
        t("framePrivacy.toast.failed", {
          error: error instanceof Error ? error.message : String(error),
        }),
      );
    } finally {
      setIsSaving(false);
    }
  }, [draft, mutate, scope, t]);

  const stateBadge = useCallback(
    (surface: FramePrivacySurface) => {
      const variant = surface.transformed
        ? "default"
        : surface.state === "off"
          ? "outline"
          : "destructive";

      return (
        <Badge variant={variant}>
          {t(`framePrivacy.state.${surface.state}`)}
        </Badge>
      );
    },
    [t],
  );

  const reasonText = useCallback(
    (reason: string) => {
      const key = REASON_KEYS[reason];
      return key ? t(key, { defaultValue: reason }) : reason;
    },
    [t],
  );

  if (isLoading || !data) {
    return (
      <div className="flex h-40 items-center justify-center">
        <ActivityIndicator />
      </div>
    );
  }

  return (
    <div className="flex w-full flex-col space-y-4">
      <Heading as="h2">{t("framePrivacy.title")}</Heading>
      <p className="text-sm text-muted-foreground">
        {t("framePrivacy.description")}
      </p>

      <Card>
        <CardContent className="space-y-4 p-4">
          <div className="flex flex-col gap-2">
            <Label>{t("framePrivacy.scope")}</Label>
            <Select value={scope} onValueChange={setScope}>
              <SelectTrigger className="w-64">
                {scope === GLOBAL_SCOPE ? t("framePrivacy.globalScope") : scope}
              </SelectTrigger>
              <SelectContent>
                <SelectGroup>
                  <SelectItem value={GLOBAL_SCOPE}>
                    {t("framePrivacy.globalScope")}
                  </SelectItem>
                  {cameraNames.map((name) => (
                    <SelectItem key={name} value={name}>
                      {name}
                    </SelectItem>
                  ))}
                </SelectGroup>
              </SelectContent>
            </Select>
          </div>

          {current?.restart_required ? (
            <div className="flex flex-wrap items-center gap-3">
              <Badge variant="outline">
                {t("configForm.restartRequiredField")}
              </Badge>
              <p className="text-sm text-muted-foreground">
                {t("framePrivacy.restartHint")}
              </p>
              <Button
                variant="outline"
                onClick={() => setRestartDialogOpen(true)}
              >
                {t("framePrivacy.restart")}
              </Button>
            </div>
          ) : null}

          {draft ? (
            <>
              <div className="flex items-center gap-3">
                <Switch
                  id="frame-privacy-enabled"
                  checked={draft.enabled}
                  onCheckedChange={(checked) =>
                    setDraft({ ...draft, enabled: checked })
                  }
                />
                <Label htmlFor="frame-privacy-enabled">
                  {t("framePrivacy.enabled")}
                </Label>
              </div>

              <div className="flex flex-col gap-2">
                <Label>{t("framePrivacy.kind")}</Label>
                <Select
                  value={draft.kind}
                  onValueChange={(next) =>
                    setDraft({ ...draft, kind: next, params: {} })
                  }
                >
                  <SelectTrigger className="w-64">
                    {t(`framePrivacy.kinds.${draft.kind}.label`, {
                      defaultValue: draft.kind,
                    })}
                  </SelectTrigger>
                  <SelectContent>
                    <SelectGroup>
                      {data.kinds.map((kind) => (
                        <SelectItem key={kind.name} value={kind.name}>
                          {t(`framePrivacy.kinds.${kind.name}.label`, {
                            defaultValue: kind.name,
                          })}
                        </SelectItem>
                      ))}
                    </SelectGroup>
                  </SelectContent>
                </Select>
                {selectedKind ? (
                  <p className="text-sm text-muted-foreground">
                    {t(`framePrivacy.kinds.${selectedKind.name}.description`, {
                      defaultValue: selectedKind.description,
                    })}
                  </p>
                ) : null}
              </div>

              {selectedKind?.params.map((param) => (
                <div key={param.name} className="flex flex-col gap-2">
                  <Label htmlFor={`frame-privacy-param-${param.name}`}>
                    {t(
                      `framePrivacy.kinds.${selectedKind.name}.params.${param.name}.label`,
                      { defaultValue: param.name },
                    )}{" "}
                    ({param.minimum} - {param.maximum})
                  </Label>
                  <Input
                    id={`frame-privacy-param-${param.name}`}
                    className="w-40"
                    type="number"
                    min={param.minimum}
                    max={param.maximum}
                    step={param.integer ? 1 : 0.1}
                    value={draft.params[param.name] ?? param.default}
                    onChange={(event) =>
                      setDraft({
                        ...draft,
                        params: {
                          ...draft.params,
                          [param.name]: Number(event.target.value),
                        },
                      })
                    }
                  />
                  <p className="text-sm text-muted-foreground">
                    {t(
                      `framePrivacy.kinds.${selectedKind.name}.params.${param.name}.description`,
                      { defaultValue: param.description },
                    )}
                  </p>
                </div>
              ))}

              <div className="flex flex-col gap-2">
                <Label>{t("framePrivacy.maxFps")}</Label>
                <Input
                  className="w-40"
                  type="number"
                  min={0.5}
                  max={60}
                  step={0.5}
                  value={draft.max_fps}
                  onChange={(event) =>
                    setDraft({ ...draft, max_fps: Number(event.target.value) })
                  }
                />
              </div>

              <div className="space-y-2">
                <Label>{t("framePrivacy.surfaces")}</Label>
                {SURFACE_KEYS.map((surface) => (
                  <div key={surface} className="flex items-center gap-3">
                    <Switch
                      id={`frame-privacy-surface-${surface}`}
                      checked={draft.surfaces[surface] ?? true}
                      onCheckedChange={(checked) =>
                        setDraft({
                          ...draft,
                          surfaces: { ...draft.surfaces, [surface]: checked },
                        })
                      }
                    />
                    <Label htmlFor={`frame-privacy-surface-${surface}`}>
                      {t(`framePrivacy.surface.${surface}`)}
                    </Label>
                  </div>
                ))}
              </div>

              <div className="space-y-2">
                <Label>{t("framePrivacy.extensions")}</Label>
                <p className="text-sm text-muted-foreground">
                  {t("framePrivacy.extensionsHint")}
                </p>
                <div className="flex items-center gap-3">
                  <Switch
                    id="frame-privacy-recording"
                    checked={draft.extend_to_recording}
                    onCheckedChange={(checked) =>
                      setDraft({ ...draft, extend_to_recording: checked })
                    }
                  />
                  <Label htmlFor="frame-privacy-recording">
                    {t("framePrivacy.extension.recording")}
                  </Label>
                </div>
                <div className="flex items-center gap-3">
                  <Switch
                    id="frame-privacy-detection"
                    checked={draft.extend_to_detection}
                    onCheckedChange={(checked) =>
                      setDraft({ ...draft, extend_to_detection: checked })
                    }
                  />
                  <Label htmlFor="frame-privacy-detection">
                    {t("framePrivacy.extension.detection_input")}
                  </Label>
                </div>
              </div>

              <div className="flex flex-col gap-2">
                <Label>{t("framePrivacy.regionMode")}</Label>
                <Select
                  value={draft.regionMode}
                  onValueChange={(next) =>
                    setDraft({ ...draft, regionMode: next })
                  }
                >
                  <SelectTrigger className="w-64">
                    {t(`framePrivacy.regions.${draft.regionMode}`, {
                      defaultValue: draft.regionMode,
                    })}
                  </SelectTrigger>
                  <SelectContent>
                    <SelectGroup>
                      {REGION_MODES.map((mode) => (
                        <SelectItem key={mode} value={mode}>
                          {t(`framePrivacy.regions.${mode}`, {
                            defaultValue: mode,
                          })}
                        </SelectItem>
                      ))}
                    </SelectGroup>
                  </SelectContent>
                </Select>
                <p className="text-sm text-muted-foreground">
                  {t("framePrivacy.regionHint")}
                </p>
              </div>

              {draft.regionMode === "detections" ? (
                <>
                  <div className="flex flex-col gap-2">
                    <Label>{t("framePrivacy.regionCategories")}</Label>
                    <Input
                      className="w-80"
                      value={draft.regionCategories}
                      onChange={(event) =>
                        setDraft({
                          ...draft,
                          regionCategories: event.target.value,
                        })
                      }
                    />
                    {scope !== GLOBAL_SCOPE ? (
                      <p className="text-sm text-muted-foreground">
                        {(current?.available_categories ?? []).length > 0
                          ? t("framePrivacy.regionCategoriesHint", {
                              categories: (
                                current?.available_categories ?? []
                              ).join(", "),
                            })
                          : t("framePrivacy.regionCategoriesNone")}
                      </p>
                    ) : null}
                    {unavailableCategories.length > 0 ? (
                      <p className="text-sm text-destructive">
                        {t("framePrivacy.regionCategoriesUnavailable", {
                          categories: unavailableCategories.join(", "),
                        })}
                      </p>
                    ) : null}
                  </div>
                  <div className="flex flex-col gap-2">
                    <Label>{t("framePrivacy.regionPadding")}</Label>
                    <Input
                      className="w-40"
                      type="number"
                      min={0}
                      max={1000}
                      step={1}
                      value={draft.regionPadding}
                      onChange={(event) =>
                        setDraft({
                          ...draft,
                          regionPadding: Number(event.target.value),
                        })
                      }
                    />
                  </div>
                  <div className="flex flex-col gap-2">
                    <Label>{t("framePrivacy.noRegionFallback")}</Label>
                    <Select
                      value={draft.noRegionFallback}
                      onValueChange={(next) =>
                        setDraft({ ...draft, noRegionFallback: next })
                      }
                    >
                      <SelectTrigger className="w-64">
                        {t(`framePrivacy.fallback.${draft.noRegionFallback}`, {
                          defaultValue: draft.noRegionFallback,
                        })}
                      </SelectTrigger>
                      <SelectContent>
                        <SelectGroup>
                          {NO_REGION_FALLBACKS.map((fallback) => (
                            <SelectItem key={fallback} value={fallback}>
                              {t(`framePrivacy.fallback.${fallback}`, {
                                defaultValue: fallback,
                              })}
                            </SelectItem>
                          ))}
                        </SelectGroup>
                      </SelectContent>
                    </Select>
                  </div>
                </>
              ) : null}

              <div>
                <Button
                  variant="select"
                  className="flex min-w-36 gap-2"
                  onClick={save}
                  disabled={isSaving}
                >
                  {isSaving ? (
                    <>
                      <ActivityIndicator className="h-4 w-4" />
                      {t("button.saving", { ns: "common" })}
                    </>
                  ) : (
                    t("button.save", { ns: "common" })
                  )}
                </Button>
              </div>
            </>
          ) : (
            <p className="text-sm text-muted-foreground">
              {t("framePrivacy.globalScopeHint")}
            </p>
          )}
        </CardContent>
      </Card>

      {cameraNames.map((name) => {
        const camera = data.cameras[name];

        return (
          <Card key={name}>
            <CardContent className="space-y-3 p-4">
              <div className="flex items-center gap-2">
                <Heading as="h3">{name}</Heading>
                {camera.restart_required ? (
                  <Badge variant="outline">
                    {t("configForm.restartRequiredField")}
                  </Badge>
                ) : null}
              </div>
              <p className="text-sm text-muted-foreground">
                {camera.settings.enabled
                  ? t("framePrivacy.cameraEnabled", {
                      kind: t(
                        `framePrivacy.kinds.${camera.settings.kind}.label`,
                        { defaultValue: camera.settings.kind },
                      ),
                      maxFps: camera.settings.max_fps,
                    })
                  : t("framePrivacy.cameraDisabled")}
              </p>
              {camera.settings.regions.mode === "detections" &&
              (camera.unavailable_categories ?? []).length > 0 ? (
                <p className="text-sm text-destructive">
                  {t("framePrivacy.cameraCategoriesUnavailable", {
                    categories: (camera.unavailable_categories ?? []).join(
                      ", ",
                    ),
                  })}
                </p>
              ) : null}

              {[...SURFACE_KEYS, ...EXTENSION_KEYS].map((key) => {
                const surface =
                  camera.surfaces[key] ?? camera.extensions[key] ?? undefined;

                if (!surface) {
                  return null;
                }

                return (
                  <div key={key} className="space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="font-medium">
                        {SURFACE_KEYS.includes(key)
                          ? t(`framePrivacy.surface.${key}`)
                          : t(`framePrivacy.extension.${key}`)}
                      </span>
                      {stateBadge(surface)}
                    </div>
                    {surface.components.map((component) => (
                      <div
                        key={component.component}
                        className="pl-4 text-sm text-muted-foreground"
                      >
                        <span>
                          {t(`framePrivacy.component.${component.component}`, {
                            defaultValue: component.component,
                          })}
                        </span>
                        {component.scope &&
                        component.state !== "untransformable" ? (
                          <span>
                            {" · "}
                            {t("framePrivacy.appliedScope", {
                              scope: t(
                                `framePrivacy.transformScope.${component.scope}`,
                                { defaultValue: component.scope },
                              ),
                            })}
                          </span>
                        ) : null}
                        {component.reason ? (
                          <span>: {reasonText(component.reason)}</span>
                        ) : null}
                        {component.state === "applied" ? (
                          <span>
                            {" "}
                            (
                            {t("framePrivacy.frames", {
                              transformed: component.transformed_frames,
                              reused: component.reused_frames,
                              skipped: component.skipped_frames,
                              fps: component.transform_fps,
                            })}
                            )
                          </span>
                        ) : null}
                      </div>
                    ))}
                  </div>
                );
              })}
            </CardContent>
          </Card>
        );
      })}

      <Card>
        <CardContent className="space-y-3 p-4">
          <Heading as="h3">
            {t("framePrivacy.untransformablePaths.title")}
          </Heading>
          <p className="text-sm text-muted-foreground">
            {t("framePrivacy.untransformablePaths.hint")}
          </p>
          {(data.untransformable_paths ?? []).map((entry) => (
            <div key={entry.path} className="space-y-1">
              <div className="flex items-center gap-2">
                <span className="font-medium">
                  {t(`framePrivacy.untransformablePath.${entry.path}`)}
                </span>
                <Badge variant="destructive">
                  {t("framePrivacy.state.untransformable")}
                </Badge>
              </div>
              <p className="pl-4 text-sm text-muted-foreground">
                {reasonText(entry.reason)}
              </p>
            </div>
          ))}
        </CardContent>
      </Card>

      <RestartDialog
        isOpen={restartDialogOpen}
        onClose={() => setRestartDialogOpen(false)}
        onRestart={() => sendRestart("restart")}
      />
    </div>
  );
}
