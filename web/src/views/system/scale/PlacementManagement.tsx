import { useMemo, useState } from "react";
import useSWR, { useSWRConfig } from "swr";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import {
  LuArrowRightLeft,
  LuPencil,
  LuRefreshCw,
  LuTrash2,
} from "react-icons/lu";
import {
  ScaleApiError,
  assignPlacement,
  checkSchedulerAdmission,
  fetchNodes,
  fetchPlacements,
  fetchSites,
  migrateCamera,
  releasePlacement,
  updateCameraSite,
  type NodeStatus,
  type Placement,
  type SchedulerAdmissionResponse,
  type SiteRow,
} from "@/api/scale";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import {
  FormField,
  ScaleErrorAlert,
  blockedDimensionText,
  nodeCapabilitiesSummary,
  placementReasonText,
  useDialogFocusRestore,
  type ScaleTranslateFn,
} from "./shared";

async function revalidateScaleKeys(
  mutate: ReturnType<typeof useSWRConfig>["mutate"],
  names: string[],
) {
  await mutate((key) => {
    const first = Array.isArray(key) ? key[0] : key;
    return (
      typeof first === "string" &&
      names.some((name) => first === name || first.startsWith(name + "/"))
    );
  });
}

function formatTimestamp(value?: number | null): string {
  if (value === null || value === undefined) {
    return "-";
  }
  return new Date(value * 1000).toLocaleString();
}

function placementStateLabel(t: ScaleTranslateFn, state: string): string {
  const key = "scale.placement.states." + state;
  const translated = t(key, { ns: "views/system" });
  return translated === key ? state : translated;
}

function PlacementConstraints({
  placement,
  t,
}: {
  placement: Placement;
  t: ScaleTranslateFn;
}) {
  const parts: string[] = [];
  if (placement.required_node_id) {
    parts.push(
      t("scale.placement.requiredNode", {
        ns: "views/system",
        nodeId: placement.required_node_id,
      }),
    );
  }
  if (placement.preferred_node_id) {
    parts.push(
      t("scale.placement.preferredNode", {
        ns: "views/system",
        nodeId: placement.preferred_node_id,
      }),
    );
  }
  if (placement.required_capabilities.length > 0) {
    parts.push(
      t("scale.placement.requiredCapabilities", {
        ns: "views/system",
      }) +
        ": " +
        placement.required_capabilities.join(", "),
    );
  }
  if (parts.length === 0) {
    return (
      <span className="text-xs text-muted-foreground">
        {t("scale.placement.none", { ns: "views/system" })}
      </span>
    );
  }
  return (
    <span className="flex flex-wrap gap-1 text-xs text-muted-foreground">
      {parts.join(" | ")}
    </span>
  );
}

type PlacementDialogProps = {
  placement: Placement;
  nodes: NodeStatus[];
  onClose: () => void;
  onUpdated: () => Promise<void>;
};

function PlacementAssignmentDialog({
  placement,
  nodes,
  onClose,
  onUpdated,
}: PlacementDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const isMigrate = placement.state === "active";
  const [targetNodeId, setTargetNodeId] = useState("");
  const [allowDegraded, setAllowDegraded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [requestError, setRequestError] = useState<ScaleApiError | null>(null);

  const availableNodes = useMemo(
    () =>
      nodes.filter(
        (node) =>
          node.site_id === placement.site_id &&
          (!isMigrate || node.node_id !== placement.node_id),
      ),
    [nodes, placement.site_id, placement.node_id, isMigrate],
  );

  const admissionInput = useMemo(
    () => ({
      camera_id: placement.camera_id,
      site_id: placement.site_id ?? undefined,
      required_capabilities:
        placement.required_capabilities.length > 0
          ? placement.required_capabilities
          : undefined,
      node_id: targetNodeId || undefined,
      allow_degraded: allowDegraded,
    }),
    [placement, targetNodeId, allowDegraded],
  );
  const {
    data: admission,
    error: admissionError,
    isLoading: admissionLoading,
  } = useSWR<SchedulerAdmissionResponse>(
    ["scheduler/admission", admissionInput],
    () => checkSchedulerAdmission(admissionInput),
    { revalidateOnFocus: false },
  );

  const blocked =
    Boolean(admissionError) ||
    admissionLoading ||
    !admission ||
    !admission.accepted;
  const admissionScaleError =
    admissionError instanceof ScaleApiError ? admissionError : null;

  const submit = async () => {
    if (blocked || saving) {
      return;
    }
    setSaving(true);
    setRequestError(null);
    try {
      let nodeId: string | null = targetNodeId || null;
      if (isMigrate) {
        const result = await migrateCamera(
          placement.camera_id,
          targetNodeId || undefined,
        );
        nodeId = result.to_node_id ?? nodeId;
        toast.success(
          t("scale.placement.assignDialog.successMigrate", {
            ns: "views/system",
            cameraId: placement.camera_id,
            nodeId: nodeId ?? "",
          }),
        );
      } else {
        const result = await assignPlacement({
          camera_id: placement.camera_id,
          node_id: targetNodeId || undefined,
          allow_degraded: allowDegraded,
        });
        nodeId = result.placement.node_id ?? nodeId;
        toast.success(
          t("scale.placement.assignDialog.successAssign", {
            ns: "views/system",
            cameraId: placement.camera_id,
            nodeId: nodeId ?? "",
          }),
        );
      }
      await onUpdated();
      onClose();
    } catch (error) {
      setRequestError(
        error instanceof ScaleApiError
          ? error
          : new ScaleApiError({ code: "error", message: String(error) }),
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next && !saving) {
          onClose();
        }
      }}
    >
      <DialogContent
        onCloseAutoFocus={useDialogFocusRestore()}
        className="scrollbar-container max-h-[90dvh] overflow-y-auto sm:max-w-2xl"
      >
        <DialogHeader>
          <DialogTitle>
            {isMigrate
              ? t("scale.placement.assignDialog.migrateTitle", {
                  ns: "views/system",
                  cameraId: placement.camera_id,
                })
              : t("scale.placement.assignDialog.title", {
                  ns: "views/system",
                  cameraId: placement.camera_id,
                })}
          </DialogTitle>
          <DialogDescription>
            {t("scale.placement.assignDialog.description", {
              ns: "views/system",
            })}
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          <p className="text-sm text-muted-foreground">
            {t("scale.placement.site", { ns: "views/system" })}:{" "}
            {placement.site_id ?? "-"}
          </p>
          <PlacementConstraints placement={placement} t={t} />
          <FormField
            id="placement-target-node"
            label={t("scale.placement.assignDialog.targetLabel", {
              ns: "views/system",
            })}
            t={t}
          >
            <select
              id="placement-target-node"
              className="shadow-xs flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm outline-none disabled:cursor-not-allowed disabled:opacity-50"
              value={targetNodeId}
              disabled={saving}
              onChange={(event) => setTargetNodeId(event.target.value)}
            >
              <option value="">
                {t("scale.placement.assignDialog.targetAuto", {
                  ns: "views/system",
                })}
              </option>
              {availableNodes.map((node) => (
                <option key={node.node_id} value={node.node_id}>
                  {node.node_id}
                </option>
              ))}
            </select>
          </FormField>
          <label className="flex items-center gap-2 text-sm">
            <input
              id="placement-allow-degraded"
              type="checkbox"
              className="size-4"
              checked={allowDegraded}
              disabled={saving}
              onChange={(event) => setAllowDegraded(event.target.checked)}
            />
            {t("scale.placement.assignDialog.allowDegraded", {
              ns: "views/system",
            })}
          </label>
          <div
            className="grid gap-2 rounded-md border p-3 text-sm"
            aria-live="polite"
          >
            <div className="font-medium">
              {t("scale.placement.assignDialog.precheckTitle", {
                ns: "views/system",
              })}
            </div>
            {admissionLoading && (
              <p className="text-muted-foreground">
                {t("scale.placement.assignDialog.precheckLoading", {
                  ns: "views/system",
                })}
              </p>
            )}
            {admissionScaleError && (
              <ScaleErrorAlert error={admissionScaleError} t={t} />
            )}
            {admission && admission.accepted && (
              <>
                <p className="text-green-600 dark:text-green-400">
                  {admission.node_id
                    ? t("scale.placement.assignDialog.accepted", {
                        ns: "views/system",
                        nodeId: admission.node_id,
                      })
                    : t("scale.placement.assignDialog.acceptedAuto", {
                        ns: "views/system",
                      })}
                </p>
                {admission.degraded && (
                  <p className="text-amber-600 dark:text-amber-400">
                    {t("scale.placement.assignDialog.degraded", {
                      ns: "views/system",
                      reasons: admission.degraded_reasons.join(", "),
                    })}
                  </p>
                )}
                {admission.preferred_node_id && (
                  <p className="text-xs text-muted-foreground">
                    {admission.preferred_node_honored
                      ? t("scale.placement.assignDialog.preferredHonored", {
                          ns: "views/system",
                          nodeId: admission.preferred_node_id,
                        })
                      : t("scale.placement.assignDialog.preferredUnhonored", {
                          ns: "views/system",
                          nodeId: admission.preferred_node_id,
                        })}
                  </p>
                )}
              </>
            )}
            {admission && !admission.accepted && (
              <div className="grid gap-1">
                <p className="text-destructive">
                  {t("scale.placement.assignDialog.rejected", {
                    ns: "views/system",
                    reason: placementReasonText(t, admission.reason),
                  })}
                </p>
                {admission.blocked_dimensions.length > 0 && (
                  <p className="text-xs text-muted-foreground">
                    {t("scale.errors.blockedDimensions", {
                      ns: "views/system",
                      items: admission.blocked_dimensions
                        .map((dimension) => blockedDimensionText(t, dimension))
                        .join(", "),
                    })}
                  </p>
                )}
              </div>
            )}
          </div>
          <ScaleErrorAlert error={requestError} t={t} />
        </div>
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            disabled={saving}
            onClick={onClose}
          >
            {t("scale.management.cancel", { ns: "views/system" })}
          </Button>
          <Button
            type="button"
            disabled={saving || blocked}
            onClick={() => void submit()}
          >
            {saving
              ? t("scale.management.saving", { ns: "views/system" })
              : isMigrate
                ? t("scale.placement.assignDialog.submitMigrate", {
                    ns: "views/system",
                  })
                : t("scale.placement.assignDialog.submitAssign", {
                    ns: "views/system",
                  })}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function PlacementReleaseDialog({
  placement,
  onClose,
  onUpdated,
}: {
  placement: Placement;
  onClose: () => void;
  onUpdated: () => Promise<void>;
}) {
  const { t } = useTranslation(["views/system"]);
  const [saving, setSaving] = useState(false);
  const [requestError, setRequestError] = useState<ScaleApiError | null>(null);

  const confirm = async () => {
    if (saving) {
      return;
    }
    setSaving(true);
    setRequestError(null);
    try {
      await releasePlacement(placement.camera_id, placement.epoch ?? undefined);
      toast.success(
        t("scale.placement.releaseDialog.success", {
          ns: "views/system",
          cameraId: placement.camera_id,
        }),
      );
      await onUpdated();
      onClose();
    } catch (error) {
      setRequestError(
        error instanceof ScaleApiError
          ? error
          : new ScaleApiError({ code: "error", message: String(error) }),
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <AlertDialog
      open
      onOpenChange={(next) => {
        if (!next && !saving) {
          onClose();
        }
      }}
    >
      <AlertDialogContent onCloseAutoFocus={useDialogFocusRestore()}>
        <AlertDialogHeader>
          <AlertDialogTitle>
            {t("scale.placement.releaseDialog.title", {
              ns: "views/system",
              cameraId: placement.camera_id,
            })}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {t("scale.placement.releaseDialog.description", {
              ns: "views/system",
              nodeId: placement.node_id ?? "-",
            })}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <p className="text-sm text-muted-foreground">
          {t("scale.placement.releaseDialog.hint", { ns: "views/system" })}
        </p>
        <ScaleErrorAlert error={requestError} t={t} />
        <AlertDialogFooter>
          <AlertDialogCancel disabled={saving}>
            {t("scale.management.cancel", { ns: "views/system" })}
          </AlertDialogCancel>
          <Button
            type="button"
            variant="destructive"
            disabled={saving}
            onClick={() => void confirm()}
          >
            {saving
              ? t("scale.management.saving", { ns: "views/system" })
              : t("scale.placement.releaseDialog.confirm", {
                  ns: "views/system",
                })}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

export function PlacementPanel() {
  const { t } = useTranslation(["views/system"]);
  const { mutate: globalMutate } = useSWRConfig();
  const [siteFilter, setSiteFilter] = useState("");
  const [nodeFilter, setNodeFilter] = useState("");
  const [stateFilter, setStateFilter] = useState("");
  const [assigning, setAssigning] = useState<Placement | null>(null);
  const [releasing, setReleasing] = useState<Placement | null>(null);
  const [siteEditing, setSiteEditing] = useState<Placement | null>(null);

  const placementParams = useMemo(
    () => ({
      site_id: siteFilter || undefined,
      node_id: nodeFilter || undefined,
      state: stateFilter || undefined,
      limit: 100,
    }),
    [siteFilter, nodeFilter, stateFilter],
  );
  const {
    data: placementsData,
    error: placementsError,
    isLoading: placementsLoading,
    mutate: mutatePlacements,
  } = useSWR(
    ["placements", placementParams],
    () => fetchPlacements(placementParams),
    {
      revalidateOnFocus: false,
    },
  );
  const { data: activeData } = useSWR(
    ["placements", { state: "active" }],
    () => fetchPlacements({ state: "active", limit: 200 }),
    { revalidateOnFocus: false },
  );
  const { data: nodesData, isLoading: nodesLoading } = useSWR(
    [
      "nodes",
      {
        fields:
          "node_id,site_id,healthy,state,degraded,cordoned,draining,last_heartbeat_at,version,capabilities",
      },
    ],
    () => fetchNodes(),
    { revalidateOnFocus: false },
  );
  const { data: sitesData } = useSWR("sites", () => fetchSites(), {
    revalidateOnFocus: false,
  });

  const placements = placementsData?.placements ?? [];
  const nodes = nodesData?.nodes ?? [];
  const sites = sitesData?.sites ?? [];
  const activePlacements = useMemo(
    () => activeData?.placements ?? [],
    [activeData],
  );
  const loading = placementsLoading || nodesLoading;
  const filtersActive = Boolean(siteFilter || nodeFilter || stateFilter);

  const refreshAfterChange = async () => {
    await Promise.all([
      revalidateScaleKeys(globalMutate, [
        "placements",
        "nodes",
        "sites",
        "migrations",
        "scheduler/status",
      ]),
    ]);
  };

  const clearFilters = () => {
    setSiteFilter("");
    setNodeFilter("");
    setStateFilter("");
  };

  const activeByNode = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const item of activePlacements) {
      if (!item.node_id) {
        continue;
      }
      const existing = map.get(item.node_id) ?? [];
      existing.push(item.camera_id);
      map.set(item.node_id, existing);
    }
    return map;
  }, [activePlacements]);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-2 rounded-lg border p-4">
        <div className="text-sm font-medium">
          {t("scale.sections.placement", { ns: "views/system" })}
        </div>
        <p className="text-sm text-muted-foreground">
          {t("scale.placement.description", { ns: "views/system" })}
        </p>
        <div className="flex flex-wrap items-end gap-2">
          <Label className="grid gap-1 text-xs" htmlFor="placement-filter-site">
            {t("scale.filters.site", { ns: "views/system" })}
            <select
              id="placement-filter-site"
              aria-label={t("scale.filters.site", { ns: "views/system" })}
              className="h-9 rounded-md border border-input bg-background px-2 text-sm"
              value={siteFilter}
              onChange={(event) => setSiteFilter(event.target.value)}
            >
              <option value="">
                {t("scale.filters.all", { ns: "views/system" })}
              </option>
              {sites.map((site: SiteRow) => (
                <option key={site.site_id} value={site.site_id}>
                  {site.site_id}
                </option>
              ))}
            </select>
          </Label>
          <Label className="grid gap-1 text-xs" htmlFor="placement-filter-node">
            {t("scale.filters.node", { ns: "views/system" })}
            <select
              id="placement-filter-node"
              aria-label={t("scale.filters.node", { ns: "views/system" })}
              className="h-9 rounded-md border border-input bg-background px-2 text-sm"
              value={nodeFilter}
              onChange={(event) => setNodeFilter(event.target.value)}
            >
              <option value="">
                {t("scale.filters.all", { ns: "views/system" })}
              </option>
              {nodes.map((node) => (
                <option key={node.node_id} value={node.node_id}>
                  {node.node_id}
                </option>
              ))}
            </select>
          </Label>
          <Label
            className="grid gap-1 text-xs"
            htmlFor="placement-filter-state"
          >
            {t("scale.filters.state", { ns: "views/system" })}
            <select
              id="placement-filter-state"
              aria-label={t("scale.filters.state", { ns: "views/system" })}
              className="h-9 rounded-md border border-input bg-background px-2 text-sm"
              value={stateFilter}
              onChange={(event) => setStateFilter(event.target.value)}
            >
              <option value="">
                {t("scale.filters.all", { ns: "views/system" })}
              </option>
              {["unassigned", "active", "expired", "released", "revoked"].map(
                (state) => (
                  <option key={state} value={state}>
                    {placementStateLabel(t, state)}
                  </option>
                ),
              )}
            </select>
          </Label>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-9"
            disabled={!filtersActive}
            onClick={clearFilters}
          >
            {t("scale.filters.clear", { ns: "views/system" })}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-9 gap-1.5"
            onClick={() => void mutatePlacements()}
          >
            <LuRefreshCw className="size-4" />
            {t("scale.refresh", { ns: "views/system" })}
          </Button>
        </div>
      </div>

      <div className="rounded-lg border p-4">
        <div className="mb-2 text-sm font-medium">
          {t("scale.placement.camera", { ns: "views/system" })}
        </div>
        {placementsError && (
          <ScaleErrorAlert
            error={
              placementsError instanceof ScaleApiError
                ? placementsError
                : new ScaleApiError({
                    code: "error",
                    message: String(placementsError),
                  })
            }
            t={t}
          />
        )}
        {loading ? (
          <p className="text-sm text-muted-foreground">
            {t("scale.loading", { ns: "views/system" })}
          </p>
        ) : placements.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {t("scale.placement.empty", { ns: "views/system" })}
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs text-muted-foreground">
                <tr>
                  <th className="p-2">
                    {t("scale.placement.camera", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.site", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.currentNode", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.leaseState", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.epoch", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.expiresAt", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.constraints", { ns: "views/system" })}
                  </th>
                  <th className="p-2" />
                </tr>
              </thead>
              <tbody>
                {placements.map((placement) => {
                  const canAssign = Boolean(placement.site_id);
                  const isActive = placement.state === "active";
                  return (
                    <tr key={placement.camera_id} className="border-t">
                      <td className="p-2 font-medium">{placement.camera_id}</td>
                      <td className="p-2">{placement.site_id ?? "-"}</td>
                      <td className="p-2">{placement.node_id ?? "-"}</td>
                      <td className="p-2">
                        {placementStateLabel(t, placement.state)}
                      </td>
                      <td className="p-2">{placement.epoch ?? "-"}</td>
                      <td className="p-2">
                        {formatTimestamp(placement.expires_at)}
                      </td>
                      <td className="p-2">
                        <PlacementConstraints placement={placement} t={t} />
                      </td>
                      <td className="p-2">
                        <div className="flex justify-end gap-1">
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            aria-label={t(
                              "scale.placement.siteDialog.editAria",
                              {
                                ns: "views/system",
                                cameraId: placement.camera_id,
                              },
                            )}
                            onClick={() => setSiteEditing(placement)}
                          >
                            <LuPencil className="size-3.5" />
                            {t("scale.placement.siteDialog.edit", {
                              ns: "views/system",
                            })}
                          </Button>
                          {!canAssign ? (
                            <span className="max-w-48 text-right text-xs text-muted-foreground">
                              {t("scale.placement.noSitePrompt", {
                                ns: "views/system",
                              })}
                            </span>
                          ) : (
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              aria-label={
                                isActive && placement.node_id === null
                                  ? t("scale.placement.assignAria", {
                                      ns: "views/system",
                                      cameraId: placement.camera_id,
                                    })
                                  : t(
                                      isActive
                                        ? "scale.placement.migrateAria"
                                        : "scale.placement.assignAria",
                                      {
                                        ns: "views/system",
                                        cameraId: placement.camera_id,
                                      },
                                    )
                              }
                              onClick={() => setAssigning(placement)}
                            >
                              <LuArrowRightLeft className="size-3.5" />
                              {isActive
                                ? t("scale.placement.migrate", {
                                    ns: "views/system",
                                  })
                                : t("scale.placement.assign", {
                                    ns: "views/system",
                                  })}
                            </Button>
                          )}
                          {isActive && (
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              aria-label={t("scale.placement.releaseAria", {
                                ns: "views/system",
                                cameraId: placement.camera_id,
                              })}
                              onClick={() => setReleasing(placement)}
                            >
                              <LuTrash2 className="size-3.5" />
                              {t("scale.placement.release", {
                                ns: "views/system",
                              })}
                            </Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="rounded-lg border p-4">
        <div className="mb-2 text-sm font-medium">
          {t("scale.placement.nodesTitle", { ns: "views/system" })}
        </div>
        {nodes.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {t("scale.empty", { ns: "views/system" })}
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs text-muted-foreground">
                <tr>
                  <th className="p-2">
                    {t("scale.filters.node", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.site", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.capabilities", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.healthy", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.eligible", { ns: "views/system" })}
                  </th>
                  <th className="p-2">
                    {t("scale.placement.boundCameras", { ns: "views/system" })}
                  </th>
                </tr>
              </thead>
              <tbody>
                {nodes.map((node) => {
                  const bound = activeByNode.get(node.node_id) ?? [];
                  const eligible =
                    Boolean(node.healthy) && !node.cordoned && !node.draining;
                  return (
                    <tr key={node.node_id} className="border-t">
                      <td className="p-2 font-medium">{node.node_id}</td>
                      <td className="p-2">{node.site_id ?? "-"}</td>
                      <td className="p-2 text-xs">
                        {nodeCapabilitiesSummary(node.capabilities)}
                      </td>
                      <td className="p-2">
                        {node.healthy
                          ? t("scale.placement.healthy", { ns: "views/system" })
                          : t("scale.nodes.unhealthy", { ns: "views/system" })}
                      </td>
                      <td className="p-2">
                        {eligible
                          ? t("scale.placement.eligible", {
                              ns: "views/system",
                            })
                          : t("scale.placement.none", { ns: "views/system" })}
                      </td>
                      <td className="p-2">
                        {bound.length > 0
                          ? bound.join(", ")
                          : t("scale.placement.none", { ns: "views/system" })}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {assigning && (
        <PlacementAssignmentDialog
          placement={assigning}
          nodes={nodes}
          onClose={() => setAssigning(null)}
          onUpdated={refreshAfterChange}
        />
      )}
      {siteEditing && (
        <CameraSiteDialog
          placement={siteEditing}
          sites={sites}
          onClose={() => setSiteEditing(null)}
          onUpdated={refreshAfterChange}
        />
      )}
      {releasing && (
        <PlacementReleaseDialog
          placement={releasing}
          onClose={() => setReleasing(null)}
          onUpdated={refreshAfterChange}
        />
      )}
    </div>
  );
}

type CameraSiteDialogProps = {
  placement: Placement;
  sites: SiteRow[];
  onClose: () => void;
  onUpdated: () => Promise<void>;
};

function CameraSiteDialog({
  placement,
  sites,
  onClose,
  onUpdated,
}: CameraSiteDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const restoreFocus = useDialogFocusRestore();
  const [site, setSite] = useState(placement.site_id ?? "");
  const [saving, setSaving] = useState(false);
  const [requestError, setRequestError] = useState<ScaleApiError | null>(null);
  const configuredSites = useMemo(
    () => sites.filter((item) => item.configured !== false),
    [sites],
  );

  const submit = async () => {
    if (!site || saving) {
      return;
    }
    setSaving(true);
    setRequestError(null);
    try {
      await updateCameraSite(placement.camera_id, site);
      toast.success(
        t("scale.placement.siteDialog.success", {
          ns: "views/system",
          cameraId: placement.camera_id,
          site,
        }),
      );
      await onUpdated();
      onClose();
    } catch (err) {
      setRequestError(
        err instanceof ScaleApiError
          ? err
          : new ScaleApiError({ code: "error", message: String(err) }),
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next && !saving) {
          onClose();
        }
      }}
    >
      <DialogContent
        onCloseAutoFocus={restoreFocus}
        className="scrollbar-container sm:max-w-md"
      >
        <DialogHeader>
          <DialogTitle>
            {t("scale.placement.siteDialog.title", {
              ns: "views/system",
              cameraId: placement.camera_id,
            })}
          </DialogTitle>
          <DialogDescription>
            {t("scale.placement.siteDialog.description", {
              ns: "views/system",
            })}
          </DialogDescription>
        </DialogHeader>
        <FormField
          id="camera-site-select"
          label={t("scale.placement.siteDialog.siteLabel", {
            ns: "views/system",
          })}
          t={t}
        >
          <select
            id="camera-site-select"
            className="h-9 w-full rounded-md border border-input bg-background px-2 text-sm"
            value={site}
            disabled={saving}
            onChange={(event) => setSite(event.target.value)}
          >
            <option value="">
              {t("scale.placement.siteDialog.selectSite", {
                ns: "views/system",
              })}
            </option>
            {configuredSites.map((option) => (
              <option key={option.site_id} value={option.site_id}>
                {option.name
                  ? `${option.name} (${option.site_id})`
                  : option.site_id}
              </option>
            ))}
          </select>
        </FormField>
        <ScaleErrorAlert error={requestError} t={t} />
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            disabled={saving}
            onClick={onClose}
          >
            {t("scale.management.cancel", { ns: "views/system" })}
          </Button>
          <Button type="button" disabled={saving || !site} onClick={submit}>
            {saving
              ? t("scale.management.saving", { ns: "views/system" })
              : t("scale.placement.siteDialog.save", {
                  ns: "views/system",
                })}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
