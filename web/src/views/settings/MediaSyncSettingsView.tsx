import Heading from "@/components/ui/heading";
import { Button, buttonVariants } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import axios from "axios";
import useSWR from "swr";
import { toast } from "sonner";
import { useJobStatus } from "@/api/ws";
import { Switch } from "@/components/ui/switch";
import { LuCheck, LuExternalLink, LuX } from "react-icons/lu";
import { cn } from "@/lib/utils";
import { formatUnixTimestampToDateTime } from "@/utils/dateUtil";
import {
  Job,
  MediaSyncEdgeNodeStatus,
  MediaSyncEdgeTotals,
  MediaSyncResults,
  MediaSyncStats,
} from "@/types/ws";
import { FrigateConfig } from "@/types/frigateConfig";
import { useDocDomain } from "@/hooks/use-doc-domain";
import { Link } from "react-router-dom";
import { getUnitSizeFromBytes } from "@/utils/storageUtil";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";

const TERMINAL_JOB_STATUSES = ["success", "failed", "cancelled"];

const PENDING_JOB_ID = "__pending_media_sync__";

const EDGE_STATUS_CLASSES: Record<MediaSyncEdgeNodeStatus, string> = {
  success: "text-green-500",
  failed: "text-destructive",
  offline: "text-yellow-500",
  timeout: "text-orange-500",
};

export default function MediaSyncSettingsView() {
  const { t } = useTranslation("views/settings");
  const { getLocaleDocUrl } = useDocDomain();
  const [selectedMediaTypes, setSelectedMediaTypes] = useState<string[]>([
    "all",
  ]);
  const [dryRun, setDryRun] = useState(true);
  const [force, setForce] = useState(false);
  const [verbose, setVerbose] = useState(false);
  const [resetMode, setResetMode] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [hiddenJobId, setHiddenJobId] = useState<string | null>(null);

  const MEDIA_TYPES = [
    { id: "event_snapshots", label: t("maintenance.sync.event_snapshots") },
    { id: "event_thumbnails", label: t("maintenance.sync.event_thumbnails") },
    { id: "review_thumbnails", label: t("maintenance.sync.review_thumbnails") },
    { id: "previews", label: t("maintenance.sync.previews") },
    { id: "exports", label: t("maintenance.sync.exports") },
    { id: "recordings", label: t("maintenance.sync.recordings") },
    { id: "events", label: t("maintenance.sync.events") },
    { id: "face_attempts", label: t("maintenance.sync.face_attempts") },
  ];

  const { data: config } = useSWR<FrigateConfig>("config");
  const isControlPlane = config?.deployment?.mode === "control-plane";

  // Subscribe to media sync status via WebSocket
  const { payload: wsJob } = useJobStatus<MediaSyncResults>("media_sync");

  // Control-plane mode has no WebSocket dispatcher, so poll the REST job
  // endpoints to surface running state and completed results.
  const [restJob, setRestJob] = useState<Job<MediaSyncResults> | null>(null);
  const restFetchGeneration = useRef(0);

  useEffect(() => {
    if (!isControlPlane) {
      return;
    }

    let cancelled = false;
    const generation = restFetchGeneration.current;

    const fetchCurrentJob = async () => {
      try {
        const response = await axios.get<{
          job: Job<MediaSyncResults> | null;
        }>("/media/sync/current");
        if (!cancelled && restFetchGeneration.current === generation) {
          setRestJob(response.data?.job ?? null);
        }
      } catch {
        // The status panel simply stays hidden if the current job is unavailable.
      }
    };

    void fetchCurrentJob();

    return () => {
      cancelled = true;
    };
  }, [isControlPlane]);

  useEffect(() => {
    if (!isControlPlane || !restJob?.id) {
      return;
    }

    if (TERMINAL_JOB_STATUSES.includes(restJob.status)) {
      return;
    }

    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let failures = 0;
    const jobId = restJob.id;

    const pollJob = async () => {
      try {
        const response = await axios.get<{
          job: Job<MediaSyncResults> | null;
        }>(`/media/sync/status/${encodeURIComponent(jobId)}`);
        if (cancelled) {
          return;
        }
        failures = 0;
        const job = response.data?.job;
        if (job) {
          setRestJob(job);
          if (TERMINAL_JOB_STATUSES.includes(job.status)) {
            return;
          }
        }
      } catch {
        if (cancelled) {
          return;
        }
        failures += 1;
        if (failures >= 10) {
          return;
        }
      }

      if (!cancelled) {
        timer = setTimeout(() => {
          void pollJob();
        }, 1500);
      }
    };

    timer = setTimeout(() => {
      void pollJob();
    }, 1000);

    return () => {
      cancelled = true;
      if (timer) {
        clearTimeout(timer);
      }
    };
  }, [isControlPlane, restJob]);

  const currentJob = wsJob ?? restJob;
  const mediaSyncResults = currentJob?.results;

  const isJobRunning = Boolean(
    currentJob &&
    (currentJob.status === "queued" || currentJob.status === "running"),
  );

  const isTerminalJob = Boolean(
    currentJob && TERMINAL_JOB_STATUSES.includes(currentJob.status),
  );
  const showStatus = isTerminalJob && currentJob?.id !== hiddenJobId;
  const statusKey =
    currentJob?.status === "success"
      ? "completed"
      : (currentJob?.status ?? "notRunning");

  const handleMediaTypeChange = useCallback((id: string, checked: boolean) => {
    setSelectedMediaTypes((prev) => {
      if (id === "all") {
        return checked ? ["all"] : [];
      }

      let next = prev.filter((t) => t !== "all");
      if (checked) {
        next.push(id);
      } else {
        next = next.filter((t) => t !== id);
      }
      return next.length === 0 ? ["all"] : next;
    });
  }, []);

  const handleResetModeChange = useCallback((checked: boolean) => {
    setResetMode(checked);

    if (checked) {
      setDryRun(false);
      setForce(false);
      setVerbose(false);
    }
  }, []);

  const submitSync = useCallback(
    async (reset: boolean) => {
      const previousJobId = currentJob?.id ?? PENDING_JOB_ID;
      setIsSubmitting(true);

      try {
        const response = await axios.post(
          "/media/sync",
          {
            reset,
            dry_run: reset ? false : dryRun,
            media_types: selectedMediaTypes,
            force: reset ? false : force,
            verbose: reset ? false : verbose,
          },
          {
            headers: {
              "Content-Type": "application/json",
            },
          },
        );

        if (response.status === 202) {
          setHiddenJobId(previousJobId);
          if (isControlPlane) {
            const returnedJob = (
              response.data as
                { job?: Partial<Job<MediaSyncResults>> } | undefined
            )?.job;
            if (returnedJob?.id) {
              restFetchGeneration.current += 1;
              setRestJob({
                id: returnedJob.id,
                job_type: returnedJob.job_type ?? "media_sync",
                status: returnedJob.status ?? "queued",
                reset,
                dry_run: reset ? false : dryRun,
              });
            }
          }
          toast.success(
            t(
              reset
                ? "maintenance.sync.resetStarted"
                : "maintenance.sync.started",
            ),
            {
              position: "top-center",
              closeButton: true,
            },
          );
        }
      } catch (error) {
        const alreadyRunning =
          axios.isAxiosError(error) && error.response?.status === 409;
        toast.error(
          t(
            alreadyRunning
              ? "maintenance.sync.alreadyRunning"
              : "maintenance.sync.error",
          ),
          {
            position: "top-center",
            closeButton: true,
          },
        );
      } finally {
        setIsSubmitting(false);
      }
    },
    [selectedMediaTypes, dryRun, force, verbose, currentJob, isControlPlane, t],
  );

  const handleStartSync = useCallback(() => {
    if (resetMode) {
      setConfirmOpen(true);
      return;
    }

    void submitSync(false);
  }, [resetMode, submitSync]);

  const handleConfirmReset = useCallback(() => {
    setConfirmOpen(false);
    void submitSync(true);
  }, [submitSync]);

  const isResetResult = Boolean(currentJob?.reset ?? mediaSyncResults?.reset);
  const edgeNodes = mediaSyncResults?.edge_nodes ?? [];
  const hasEdgeResults = Array.isArray(mediaSyncResults?.edge_nodes);
  const edgeOrphanTotal = edgeNodes
    .filter((node) => node.status === "success")
    .reduce(
      (total, node) =>
        total +
        Object.values(node.results ?? {}).reduce(
          (sum, stats) => sum + (stats.orphans_deleted ?? 0),
          0,
        ),
      0,
    );
  const selectedTypeLabels = MEDIA_TYPES.filter(
    (type) =>
      selectedMediaTypes.includes("all") ||
      selectedMediaTypes.includes(type.id),
  ).map((type) => type.label);

  const renderResultRows = (
    stats: MediaSyncStats | MediaSyncResults["totals"],
    reset: boolean,
  ) => {
    const aborted = "aborted" in stats ? stats.aborted : false;

    if (reset) {
      return (
        <>
          <div className="flex justify-between">
            <span className="text-muted-foreground">
              {t("maintenance.sync.resultsFields.filesDeleted")}
            </span>
            <span
              className={cn(
                "text-muted-foreground",
                stats.files_deleted > 0 && "text-success",
              )}
            >
              {stats.files_deleted}
            </span>
          </div>
          <div className="flex justify-between">
            <span className="text-muted-foreground">
              {t("maintenance.sync.resultsFields.recordsDeleted")}
            </span>
            <span
              className={cn(
                "text-muted-foreground",
                stats.records_deleted > 0 && "text-success",
              )}
            >
              {stats.records_deleted}
            </span>
          </div>
          <div className="flex justify-between">
            <span className="text-muted-foreground">
              {t("maintenance.sync.resultsFields.skipped")}
            </span>
            <span className="text-muted-foreground">{stats.skipped}</span>
          </div>
          <div className="flex justify-between">
            <span className="text-muted-foreground">
              {t("maintenance.sync.resultsFields.spaceReclaimed")}
            </span>
            <span>{getUnitSizeFromBytes(stats.bytes_reclaimed)}</span>
          </div>
        </>
      );
    }

    return (
      <>
        <div className="flex justify-between">
          <span className="text-muted-foreground">
            {t("maintenance.sync.resultsFields.filesChecked")}
          </span>
          <span>{stats.files_checked}</span>
        </div>
        <div className="flex justify-between">
          <span className="text-muted-foreground">
            {t("maintenance.sync.resultsFields.orphansFound")}
          </span>
          <span className={stats.orphans_found > 0 ? "text-yellow-500" : ""}>
            {stats.orphans_found}
          </span>
        </div>
        <div className="flex justify-between">
          <span className="text-muted-foreground">
            {t("maintenance.sync.resultsFields.orphansDeleted")}
          </span>
          <span
            className={cn(
              "text-muted-foreground",
              stats.orphans_deleted > 0 && "text-success",
              stats.orphans_deleted === 0 && aborted && "text-destructive",
            )}
          >
            {stats.orphans_deleted}
          </span>
        </div>
        <div className="flex justify-between">
          <span className="text-muted-foreground">
            {currentJob?.dry_run
              ? t("maintenance.sync.resultsFields.spaceToReclaim")
              : t("maintenance.sync.resultsFields.spaceReclaimed")}
          </span>
          <span>{getUnitSizeFromBytes(stats.bytes_reclaimed)}</span>
        </div>
      </>
    );
  };

  const renderEdgeSummaryRows = (
    totals: MediaSyncEdgeTotals,
    reset: boolean,
    orphanTotal: number,
  ) => {
    return (
      <>
        <div className="flex justify-between">
          <span className="text-muted-foreground">
            {reset
              ? t("maintenance.sync.resultsFields.filesDeleted")
              : t("maintenance.sync.resultsFields.orphansDeleted")}
          </span>
          <span
            className={cn(
              "text-muted-foreground",
              (reset ? totals.files_deleted : orphanTotal) > 0 &&
                "text-success",
            )}
          >
            {reset ? totals.files_deleted : orphanTotal}
          </span>
        </div>
        {reset && (
          <div className="flex justify-between">
            <span className="text-muted-foreground">
              {t("maintenance.sync.resultsFields.recordsDeleted")}
            </span>
            <span
              className={cn(
                "text-muted-foreground",
                totals.records_deleted > 0 && "text-success",
              )}
            >
              {totals.records_deleted}
            </span>
          </div>
        )}
        <div className="flex justify-between">
          <span className="text-muted-foreground">
            {t("maintenance.sync.resultsFields.skipped")}
          </span>
          <span className="text-muted-foreground">{totals.skipped}</span>
        </div>
        <div className="flex justify-between">
          <span className="text-muted-foreground">
            {currentJob?.dry_run
              ? t("maintenance.sync.resultsFields.spaceToReclaim")
              : t("maintenance.sync.resultsFields.spaceReclaimed")}
          </span>
          <span>{getUnitSizeFromBytes(totals.bytes_reclaimed)}</span>
        </div>
      </>
    );
  };

  const edgeStatusLabel = (status: MediaSyncEdgeNodeStatus) => {
    switch (status) {
      case "success":
        return t("maintenance.sync.edge.status.success");
      case "failed":
        return t("maintenance.sync.edge.status.failed");
      case "offline":
        return t("maintenance.sync.edge.status.offline");
      case "timeout":
        return t("maintenance.sync.edge.status.timeout");
    }
  };

  return (
    <>
      <div className="flex size-full flex-col md:flex-row">
        <div className="scrollbar-container order-last mb-2 mt-2 flex h-full w-full flex-col overflow-y-auto px-2 md:order-none">
          <div className="grid w-full grid-cols-1 gap-4 md:grid-cols-2">
            <div className="col-span-1">
              <Heading as="h4" className="mb-2 hidden md:block">
                {t("maintenance.sync.title")}
              </Heading>
              <div className="max-w-6xl">
                <div className="mb-5 mt-2 flex max-w-5xl flex-col gap-2 text-sm text-muted-foreground">
                  <p>{t("maintenance.sync.desc")}</p>

                  <div className="flex items-center text-primary-variant">
                    <Link
                      to={getLocaleDocUrl(
                        "configuration/record#syncing-media-files-with-disk",
                      )}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline"
                    >
                      {t("readTheDocumentation", { ns: "common" })}
                      <LuExternalLink className="ml-2 inline-flex size-3" />
                    </Link>
                  </div>
                </div>
              </div>
              <div className="space-y-6">
                {/* Media Types Selection */}
                <div>
                  <Label className="mb-2 flex flex-row items-center text-base">
                    {t("maintenance.sync.mediaTypes")}
                  </Label>
                  <div className="max-w-md space-y-2 rounded-lg bg-secondary p-4">
                    <div className="flex items-center justify-between">
                      <Label
                        htmlFor="all-media"
                        className="cursor-pointer font-medium"
                      >
                        {t("maintenance.sync.allMedia")}
                      </Label>
                      <Switch
                        id="all-media"
                        checked={selectedMediaTypes.includes("all")}
                        onCheckedChange={(checked) =>
                          handleMediaTypeChange("all", checked)
                        }
                        disabled={isJobRunning}
                      />
                    </div>
                    <div className="ml-4 space-y-2">
                      {MEDIA_TYPES.map((type) => (
                        <div
                          key={type.id}
                          className="flex items-center justify-between"
                        >
                          <Label htmlFor={type.id} className="cursor-pointer">
                            {type.label}
                          </Label>
                          <Switch
                            id={type.id}
                            checked={
                              selectedMediaTypes.includes("all") ||
                              selectedMediaTypes.includes(type.id)
                            }
                            onCheckedChange={(checked) =>
                              handleMediaTypeChange(type.id, checked)
                            }
                            disabled={
                              isJobRunning || selectedMediaTypes.includes("all")
                            }
                          />
                        </div>
                      ))}
                    </div>
                  </div>
                </div>

                {/* Options */}
                <div className="max-w-md space-y-4">
                  <div className="flex flex-col rounded-lg border border-destructive/40 p-3">
                    <div className="flex flex-row items-center justify-between gap-4">
                      <div className="space-y-0.5">
                        <Label htmlFor="reset-mode" className="cursor-pointer">
                          {t("maintenance.sync.reset")}
                        </Label>
                        <p className="text-xs text-muted-foreground">
                          {t("maintenance.sync.resetDesc")}
                        </p>
                      </div>
                      <Switch
                        id="reset-mode"
                        checked={resetMode}
                        onCheckedChange={handleResetModeChange}
                        disabled={isJobRunning}
                      />
                    </div>
                    {resetMode && (
                      <p className="mt-2 text-xs font-medium text-destructive">
                        {t("maintenance.sync.resetWarning")}
                      </p>
                    )}
                  </div>

                  <div className="flex flex-col">
                    <div className="flex flex-row items-center justify-between gap-4">
                      <div className="space-y-0.5">
                        <Label htmlFor="dry-run" className="cursor-pointer">
                          {t("maintenance.sync.dryRun")}
                        </Label>
                        <p className="text-xs text-muted-foreground">
                          {dryRun
                            ? t("maintenance.sync.dryRunEnabled")
                            : t("maintenance.sync.dryRunDisabled")}
                        </p>
                      </div>
                      <Switch
                        id="dry-run"
                        checked={dryRun}
                        onCheckedChange={setDryRun}
                        disabled={isJobRunning || resetMode}
                      />
                    </div>
                  </div>

                  <div className="flex flex-col">
                    <div className="flex flex-row items-center justify-between gap-4">
                      <div className="space-y-0.5">
                        <Label htmlFor="force" className="cursor-pointer">
                          {t("maintenance.sync.force")}
                        </Label>
                        <p className="text-xs text-muted-foreground">
                          {t("maintenance.sync.forceDesc")}
                        </p>
                      </div>
                      <Switch
                        id="force"
                        checked={force}
                        onCheckedChange={setForce}
                        disabled={isJobRunning || resetMode}
                      />
                    </div>
                  </div>

                  <div className="flex flex-col">
                    <div className="flex flex-row items-center justify-between gap-4">
                      <div className="space-y-0.5">
                        <Label htmlFor="verbose" className="cursor-pointer">
                          {t("maintenance.sync.verbose")}
                        </Label>
                        <p className="text-xs text-muted-foreground">
                          {t("maintenance.sync.verboseDesc")}
                        </p>
                      </div>
                      <Switch
                        id="verbose"
                        checked={verbose}
                        onCheckedChange={setVerbose}
                        disabled={isJobRunning || resetMode}
                      />
                    </div>
                  </div>
                </div>

                {/* Action Buttons */}
                <div className="flex w-full flex-row items-center gap-2 pt-2 md:w-[50%]">
                  <Button
                    onClick={handleStartSync}
                    disabled={isJobRunning || isSubmitting}
                    className="flex flex-1"
                    variant={"select"}
                  >
                    {(isSubmitting || isJobRunning) && (
                      <ActivityIndicator className="mr-2 size-6" />
                    )}
                    {isJobRunning
                      ? t("maintenance.sync.running")
                      : t("maintenance.sync.start")}
                  </Button>
                </div>
              </div>
            </div>

            <div className="col-span-1">
              {showStatus && (
                <div
                  data-testid="media-sync-status"
                  className="mt-4 gap-2 space-y-3 md:mt-8"
                >
                  <Separator className="my-2 flex bg-secondary md:hidden" />
                  <div className="flex flex-row items-center justify-between rounded-lg bg-card p-3 md:mr-2">
                    <Heading as="h4" className="my-2">
                      {t("maintenance.sync.currentStatus")}
                    </Heading>
                    <div
                      className={cn(
                        "flex flex-row items-center gap-2",
                        currentJob?.status === "success" && "text-green-500",
                        currentJob?.status === "failed" && "text-destructive",
                      )}
                    >
                      {currentJob?.status === "success" && (
                        <LuCheck className="size-5" />
                      )}
                      {currentJob?.status === "failed" && (
                        <LuX className="size-5" />
                      )}
                      {(currentJob?.status === "running" ||
                        currentJob?.status === "queued") && (
                        <ActivityIndicator className="size-5" />
                      )}
                      {t(`maintenance.sync.status.${statusKey}`)}
                    </div>
                  </div>

                  {/* Current Job Status */}
                  <div className="space-y-2 text-sm">
                    {currentJob?.start_time && (
                      <div className="flex gap-1">
                        <span className="text-muted-foreground">
                          {t("maintenance.sync.startTime")}:
                        </span>
                        <span className="font-mono">
                          {formatUnixTimestampToDateTime(
                            currentJob?.start_time ?? "-",
                          )}
                        </span>
                      </div>
                    )}
                    {currentJob?.end_time && (
                      <div className="flex gap-1">
                        <span className="text-muted-foreground">
                          {t("maintenance.sync.endTime")}:
                        </span>
                        <span className="font-mono">
                          {formatUnixTimestampToDateTime(currentJob?.end_time)}
                        </span>
                      </div>
                    )}
                    {mediaSyncResults && (
                      <div className="mt-2 space-y-2 md:mr-2">
                        <p className="text-sm font-medium text-muted-foreground">
                          {t("maintenance.sync.results")}
                        </p>
                        <div
                          className="rounded-md border border-secondary"
                          data-testid="media-sync-control-plane-results"
                        >
                          {/* Individual media type results */}
                          <div className="divide-y divide-secondary">
                            {Object.entries(mediaSyncResults)
                              .filter(
                                ([key, stats]) =>
                                  key !== "totals" &&
                                  key !== "reset" &&
                                  key !== "edge_nodes" &&
                                  key !== "edge_totals" &&
                                  stats !== null &&
                                  typeof stats === "object",
                              )
                              .map(([mediaType, stats]) => {
                                const mediaStats = stats as MediaSyncStats;
                                return (
                                  <div key={mediaType} className="p-3 pb-3">
                                    <p className="mb-1 font-medium capitalize">
                                      {t(`maintenance.sync.${mediaType}`)}
                                    </p>
                                    <div className="ml-2 space-y-0.5">
                                      {renderResultRows(
                                        mediaStats,
                                        isResetResult,
                                      )}
                                      {mediaStats.aborted && (
                                        <div className="flex items-center gap-2 text-destructive">
                                          <LuX className="size-4" />

                                          {t(
                                            "maintenance.sync.resultsFields.aborted",
                                          )}
                                        </div>
                                      )}
                                      {mediaStats.error && (
                                        <div className="text-destructive">
                                          {t(
                                            "maintenance.sync.resultsFields.error",
                                          )}
                                          {": "}
                                          {mediaStats.error}
                                        </div>
                                      )}
                                    </div>
                                  </div>
                                );
                              })}
                          </div>
                          {/* Totals */}
                          {mediaSyncResults.totals && (
                            <div className="border-t border-secondary bg-background_alt p-3">
                              <p className="mb-1 font-medium">
                                {t("maintenance.sync.resultsFields.totals")}
                              </p>
                              <div className="ml-2 space-y-0.5">
                                {renderResultRows(
                                  mediaSyncResults.totals,
                                  isResetResult,
                                )}
                              </div>
                            </div>
                          )}
                        </div>
                        {hasEdgeResults && (
                          <div
                            className="space-y-2"
                            data-testid="media-sync-edge-nodes"
                          >
                            <p className="text-sm font-medium text-muted-foreground">
                              {t("maintenance.sync.edge.title")}
                            </p>
                            {edgeNodes.length === 0 ? (
                              <p className="text-xs text-muted-foreground">
                                {t("maintenance.sync.edge.noNodes")}
                              </p>
                            ) : (
                              <>
                                <div className="space-y-2">
                                  {edgeNodes.map((node) => (
                                    <div
                                      key={`${node.node_id}-${node.command_id}`}
                                      data-testid={`media-sync-edge-node-${node.node_id}`}
                                      className="rounded-md border border-secondary"
                                    >
                                      <div className="flex items-center justify-between gap-2 border-b border-secondary bg-background_alt p-3">
                                        <span className="break-all font-medium">
                                          {node.node_id}
                                        </span>
                                        <span
                                          className={cn(
                                            "flex shrink-0 items-center gap-1 text-sm",
                                            EDGE_STATUS_CLASSES[node.status],
                                          )}
                                        >
                                          {node.status === "success" ? (
                                            <LuCheck className="size-4" />
                                          ) : (
                                            <LuX className="size-4" />
                                          )}
                                          {edgeStatusLabel(node.status)}
                                        </span>
                                      </div>
                                      {node.results &&
                                        Object.entries(node.results).length >
                                          0 && (
                                          <div className="divide-y divide-secondary">
                                            {Object.entries(node.results).map(
                                              ([mediaType, stats]) => (
                                                <div
                                                  key={mediaType}
                                                  className="p-3"
                                                >
                                                  <p className="mb-1 font-medium capitalize">
                                                    {t(
                                                      `maintenance.sync.${mediaType}`,
                                                    )}
                                                  </p>
                                                  <div className="ml-2 space-y-0.5">
                                                    {stats.supported ===
                                                    false ? (
                                                      <p className="text-xs text-muted-foreground">
                                                        {t(
                                                          "maintenance.sync.edge.unsupported",
                                                        )}
                                                      </p>
                                                    ) : (
                                                      <>
                                                        {renderResultRows(
                                                          stats,
                                                          isResetResult,
                                                        )}
                                                        {stats.aborted && (
                                                          <div className="flex items-center gap-2 text-destructive">
                                                            <LuX className="size-4" />
                                                            {t(
                                                              "maintenance.sync.resultsFields.aborted",
                                                            )}
                                                          </div>
                                                        )}
                                                        {stats.error && (
                                                          <div className="text-destructive">
                                                            {t(
                                                              "maintenance.sync.resultsFields.error",
                                                            )}
                                                            {": "}
                                                            {stats.error}
                                                          </div>
                                                        )}
                                                      </>
                                                    )}
                                                  </div>
                                                </div>
                                              ),
                                            )}
                                          </div>
                                        )}
                                      {node.error && (
                                        <div className="border-t border-secondary p-3 text-destructive">
                                          <p className="text-muted-foreground">
                                            {t("maintenance.sync.errorLabel")}
                                          </p>
                                          <p>{node.error}</p>
                                        </div>
                                      )}
                                    </div>
                                  ))}
                                </div>
                                {mediaSyncResults.edge_totals && (
                                  <div
                                    className="rounded-md border border-secondary bg-background_alt p-3"
                                    data-testid="media-sync-edge-totals"
                                  >
                                    <p className="mb-1 font-medium">
                                      {t("maintenance.sync.edge.totals")}
                                    </p>
                                    <div className="ml-2 space-y-0.5">
                                      {renderEdgeSummaryRows(
                                        mediaSyncResults.edge_totals,
                                        isResetResult,
                                        edgeOrphanTotal,
                                      )}
                                    </div>
                                  </div>
                                )}
                              </>
                            )}
                          </div>
                        )}
                      </div>
                    )}
                    {currentJob?.error_message && (
                      <div className="text-destructive">
                        <p className="text-muted-foreground">
                          {t("maintenance.sync.errorLabel")}
                        </p>
                        <p>{currentJob?.error_message}</p>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      <AlertDialog open={confirmOpen} onOpenChange={setConfirmOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t("maintenance.sync.resetConfirmTitle")}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t("maintenance.sync.resetConfirmDesc")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {selectedTypeLabels.map((label) => (
              <li key={label}>{label}</li>
            ))}
          </ul>
          <p className="text-sm text-destructive">
            {t("maintenance.sync.resetConfirmIrreversible")}
          </p>
          {(selectedMediaTypes.includes("all") ||
            selectedMediaTypes.includes("review_thumbnails")) && (
            <p className="text-sm font-medium text-destructive">
              {t("maintenance.sync.resetConfirmReview")}
            </p>
          )}
          {(selectedMediaTypes.includes("all") ||
            selectedMediaTypes.includes("recordings") ||
            selectedMediaTypes.includes("review_thumbnails")) && (
            <p className="text-sm font-medium text-destructive">
              {t("maintenance.sync.resetConfirmActive")}
            </p>
          )}
          {(selectedMediaTypes.includes("all") ||
            selectedMediaTypes.includes("events")) && (
            <p className="text-sm font-medium text-destructive">
              {t("maintenance.sync.resetConfirmEvents")}
            </p>
          )}
          {(selectedMediaTypes.includes("all") ||
            selectedMediaTypes.includes("face_attempts")) && (
            <p className="text-sm font-medium text-destructive">
              {t("maintenance.sync.resetConfirmFaceAttempts")}
            </p>
          )}
          <AlertDialogFooter>
            <AlertDialogCancel>
              {t("button.cancel", { ns: "common" })}
            </AlertDialogCancel>
            <AlertDialogAction
              className={cn(buttonVariants({ variant: "destructive" }))}
              onClick={handleConfirmReset}
            >
              {t("maintenance.sync.resetConfirm")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
