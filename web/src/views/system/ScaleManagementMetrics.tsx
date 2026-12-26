import { useState } from "react";
import useSWR, { useSWRConfig } from "swr";
import { toast } from "sonner";
import { useTranslation } from "react-i18next";
import {
  LuArrowRightLeft,
  LuBuilding2,
  LuDatabase,
  LuGauge,
  LuPlus,
  LuMapPin,
  LuRefreshCw,
  LuServer,
} from "react-icons/lu";
import { Button } from "@/components/ui/button";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import RestartDialog from "@/components/overlay/dialog/RestartDialog";
import { useRestart } from "@/api/ws";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { cn } from "@/lib/utils";
import {
  NODE_LIST_FIELDS,
  ScaleApiError,
  deployEdgeNode,
  fetchCapacitySummary,
  fetchDeploymentMode,
  fetchEdgeDeployments,
  fetchMediaIndex,
  isScaleNotFound,
  fetchMigrations,
  fetchRetentionPolicies,
  fetchSchedulerStatus,
  reassignExpiredCameras,
  saveDeploymentMode,
  type CapacityAlertThresholds,
  type CapacityBudget,
  type DeploymentMode,
  type DeploymentModeResponse,
  type EdgeDeploymentState,
  type EdgeDeploymentsResponse,
  type EdgeNodeConfig,
  type EdgeNodesResponse,
  type NodeStatus,
  type NodesResponse,
  type ReassignExpiredResponse,
  type RetentionPoliciesResponse,
  type SchedulerStatusResponse,
  type SiteRow,
  type SitesResponse,
} from "@/api/scale";
import { SiteDeleteDialog, SiteFormDialog } from "./scale/SiteManagement";
import {
  EdgeNodeConfigDeleteDialog,
  EdgeNodeConfigFormDialog,
} from "./scale/EdgeNodeConfigManagement";
import {
  DesiredStateDialog,
  NodeActionConfirmDialog,
  NodeDeleteDialog,
  NodeDrainCancelDialog,
  NodeCapabilitiesDialog,
  NodeDrainDialog,
  NodeRegisterDialog,
} from "./scale/NodeLifecycleDialogs";
import { PlacementPanel } from "./scale/PlacementManagement";
import {
  ScaleErrorAlert,
  blockedDimensionText,
  nodeCapabilitiesSummary,
  useDialogFocusRestore,
} from "./scale/shared";

type ScaleSection =
  "sites" | "nodes" | "placement" | "capacity" | "migrations" | "indexes";

const sections: ScaleSection[] = [
  "sites",
  "nodes",
  "placement",
  "capacity",
  "migrations",
  "indexes",
];

const sectionIcons: Record<ScaleSection, React.ReactNode> = {
  sites: <LuBuilding2 className="size-4" />,
  nodes: <LuServer className="size-4" />,
  placement: <LuMapPin className="size-4" />,
  capacity: <LuGauge className="size-4" />,
  migrations: <LuArrowRightLeft className="size-4" />,
  indexes: <LuDatabase className="size-4" />,
};

type AlertRow = {
  alert_id: string;
  type: string;
  severity: string;
  site_id?: string;
  metric: string;
  current: number;
  threshold: number;
  unit?: string;
  message?: string;
};

type CapacitySummaryResponse = {
  view?: string;
  sites?: { site_id?: string; has_alerts?: boolean }[];
  nodes?: { node_id?: string; site_id?: string; has_alerts?: boolean }[];
  cameras?: { camera_id?: string; site_id?: string }[];
  alerts?: AlertRow[];
  alert_count?: number;
  alerts_by_severity?: Record<string, number>;
  cache_hit?: boolean;
};

type MigrationRow = {
  camera_id: string;
  from_node_id?: string | null;
  to_node_id?: string | null;
  outcome: string;
  reason?: string | null;
  attempted_at?: number;
};

type MigrationsResponse = {
  migrations: MigrationRow[];
  count: number;
  total: number;
};

type InterruptionRow = {
  interruption_id: string;
  camera_id: string;
  site_id?: string;
  previous_node_id?: string;
  available?: boolean;
  advisories?: string[];
};

type InterruptionsResponse = {
  interruptions: InterruptionRow[];
  count: number;
};

type MediaLocationRow = {
  media_id: string;
  camera_id?: string;
  node_id?: string;
  kind?: string;
  available?: boolean;
  expired?: boolean;
  query_status?: string;
};

type MediaIndexResponse = {
  locations: MediaLocationRow[];
  count: number;
  expired_count: number;
  retention_hint?: string | null;
};

type SemanticIndexStatusResponse = {
  enabled: boolean;
  enabled_cameras: string[];
  status: {
    active_model_version?: {
      model_id?: string;
      model_version?: string;
      dimensions?: number;
      preprocessing_version?: string;
    };
    state?: string;
    incomplete?: boolean;
    backfill_completed?: number;
    backfill_total?: number;
    backfill_progress?: number;
    coverage_start?: number;
    coverage_end?: number;
    lag_seconds?: number;
    degraded_reason?: string;
    warning?: string;
  };
};

type StatusTone = "neutral" | "success" | "warning" | "danger";

type TranslateFn = ReturnType<typeof useTranslation>["t"];

const statusToneClasses: Record<StatusTone, string> = {
  neutral: "bg-secondary text-secondary-foreground",
  success: "bg-green-500/15 text-green-600 dark:text-green-400",
  warning: "bg-amber-500/15 text-amber-600 dark:text-amber-400",
  danger: "bg-red-500/15 text-red-600 dark:text-red-400",
};

function formatTimestamp(value: number | undefined, locale: string) {
  if (typeof value !== "number") {
    return "-";
  }
  return new Date(value * 1000).toLocaleString(locale || undefined);
}

function localizeNodeState(
  state: string | undefined,
  healthy: boolean | undefined,
  t: TranslateFn,
) {
  const value = state || (healthy ? "healthy" : "unknown");
  switch (value) {
    case "healthy":
      return t("scale.nodes.healthy", { ns: "views/system" });
    case "degraded":
      return t("scale.nodes.degraded", { ns: "views/system" });
    case "stale":
      return t("scale.nodes.stale", { ns: "views/system" });
    case "unhealthy":
      return t("scale.nodes.unhealthy", { ns: "views/system" });
    case "unknown":
      return t("scale.nodes.unknown", { ns: "views/system" });
    default:
      return value;
  }
}

function nodeStateTone(
  state: string | undefined,
  healthy: boolean | undefined,
): StatusTone {
  const value = state || (healthy ? "healthy" : "unknown");
  switch (value) {
    case "healthy":
      return "success";
    case "degraded":
    case "unhealthy":
      return "danger";
    case "stale":
      return "warning";
    default:
      return "neutral";
  }
}

function localizeDeploymentMode(
  mode: string | null | undefined,
  t: TranslateFn,
) {
  switch (mode) {
    case "all-in-one":
      return t("scale.management.deploymentMode.modes.allInOne", {
        ns: "views/system",
      });
    case "control-plane":
      return t("scale.management.deploymentMode.modes.controlPlane", {
        ns: "views/system",
      });
    case "edge-agent":
      return t("scale.management.deploymentMode.modes.edgeAgent", {
        ns: "views/system",
      });
    default:
      return mode || "-";
  }
}

function localizeEdgeDeploymentState(
  state: EdgeDeploymentState,
  t: TranslateFn,
) {
  switch (state) {
    case "not_deployed":
      return t("scale.management.edgeDeployment.states.notDeployed", {
        ns: "views/system",
      });
    case "deploying":
      return t("scale.management.edgeDeployment.states.deploying", {
        ns: "views/system",
      });
    case "deployed":
      return t("scale.management.edgeDeployment.states.deployed", {
        ns: "views/system",
      });
    case "failed":
      return t("scale.management.edgeDeployment.states.failed", {
        ns: "views/system",
      });
  }
}

function edgeDeploymentStateTone(state: EdgeDeploymentState): StatusTone {
  switch (state) {
    case "deployed":
      return "success";
    case "deploying":
      return "warning";
    case "failed":
      return "danger";
    default:
      return "neutral";
  }
}

function localizeAlertType(type: string, t: TranslateFn) {
  switch (type) {
    case "event_rate_exceeded":
      return t("scale.capacity.alertTypes.eventRateExceeded", {
        ns: "views/system",
      });
    case "capacity_ratio_exceeded":
      return t("scale.capacity.alertTypes.capacityRatioExceeded", {
        ns: "views/system",
      });
    case "embedding_latency_exceeded":
      return t("scale.capacity.alertTypes.embeddingLatencyExceeded", {
        ns: "views/system",
      });
    case "retention_below_target":
      return t("scale.capacity.alertTypes.retentionBelowTarget", {
        ns: "views/system",
      });
    default:
      return type;
  }
}

function localizeSeverity(severity: string, t: TranslateFn) {
  switch (severity) {
    case "warning":
      return t("scale.capacity.severity.warning", { ns: "views/system" });
    case "critical":
      return t("scale.capacity.severity.critical", { ns: "views/system" });
    case "info":
      return t("scale.capacity.severity.info", { ns: "views/system" });
    default:
      return severity;
  }
}

function severityTone(severity: string): StatusTone {
  switch (severity) {
    case "critical":
      return "danger";
    case "warning":
      return "warning";
    default:
      return "neutral";
  }
}

function localizeMigrationOutcome(outcome: string, t: TranslateFn) {
  switch (outcome) {
    case "migrated":
      return t("scale.migrations.outcomes.migrated", { ns: "views/system" });
    case "failed":
      return t("scale.migrations.outcomes.failed", { ns: "views/system" });
    case "rejected":
      return t("scale.migrations.outcomes.rejected", { ns: "views/system" });
    default:
      return outcome;
  }
}

function migrationOutcomeTone(outcome: string): StatusTone {
  switch (outcome) {
    case "migrated":
      return "success";
    case "failed":
      return "danger";
    case "rejected":
      return "warning";
    default:
      return "neutral";
  }
}

function localizeSemanticState(state: string | undefined, t: TranslateFn) {
  switch (state) {
    case "disabled":
      return t("scale.indexes.states.disabled", { ns: "views/system" });
    case "backfilling":
      return t("scale.indexes.states.backfilling", { ns: "views/system" });
    case "ready":
      return t("scale.indexes.states.ready", { ns: "views/system" });
    case "degraded":
      return t("scale.indexes.states.degraded", { ns: "views/system" });
    default:
      return state || "-";
  }
}

function PanelCard({
  children,
  className,
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "rounded-lg bg-background_alt p-2.5 md:rounded-2xl",
        className,
      )}
    >
      {children}
    </div>
  );
}

function PanelMessage({ children }: { children: React.ReactNode }) {
  return (
    <div className="rounded-lg bg-background_alt p-4 text-sm text-muted-foreground md:rounded-2xl">
      {children}
    </div>
  );
}

function PanelHeader({
  title,
  count,
  children,
}: {
  title: string;
  count?: number;
  children?: React.ReactNode;
}) {
  return (
    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2">
        <div className="text-sm font-medium text-muted-foreground">{title}</div>
        {count !== undefined && (
          <span className="rounded-full bg-secondary px-2 py-0.5 text-xs text-muted-foreground">
            {count}
          </span>
        )}
      </div>
      {children}
    </div>
  );
}

function StatusChip({
  tone = "neutral",
  children,
}: {
  tone?: StatusTone;
  children: React.ReactNode;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium",
        statusToneClasses[tone],
      )}
    >
      {children}
    </span>
  );
}

function StatCard({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="rounded-lg bg-background_alt p-2.5 md:rounded-2xl">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 text-lg font-semibold">{value}</div>
    </div>
  );
}

function DetailItem({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="break-words text-sm">{children}</span>
    </div>
  );
}

function RefreshButton({ onClick }: { onClick: () => void }) {
  const { t } = useTranslation(["views/system"]);

  return (
    <Button
      size="sm"
      variant="ghost"
      className="h-8 gap-1.5 px-2 text-muted-foreground hover:text-primary"
      onClick={onClick}
    >
      <LuRefreshCw className="size-4" />
      {t("scale.refresh", { ns: "views/system" })}
    </Button>
  );
}

function FilterToolbar({
  label,
  value,
  onChange,
  onRefresh,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  onRefresh: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center justify-end gap-2">
      <label className="flex items-center gap-2 text-sm">
        <span className="text-muted-foreground">{label}</span>
        <Input
          className="h-8 w-40"
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
      </label>
      <RefreshButton onClick={onRefresh} />
    </div>
  );
}

async function revalidateScaleKeys(
  mutate: ReturnType<typeof useSWRConfig>["mutate"],
  names: string[],
) {
  await mutate((key) => {
    const first = Array.isArray(key) ? key[0] : key;
    return (
      typeof first === "string" &&
      names.some((name) => first === name || first.startsWith(`${name}/`))
    );
  });
}

function semanticSummaryText(
  semantic: SiteRow["semantic_search"],
  t: TranslateFn,
) {
  if (semantic?.enabled === true) {
    return t("scale.management.site.fields.semanticEnabled", {
      ns: "views/system",
    });
  }
  if (semantic?.enabled === false) {
    return t("scale.management.site.fields.semanticDisabled", {
      ns: "views/system",
    });
  }
  return t("scale.management.site.fields.semanticInherit", {
    ns: "views/system",
  });
}

function retentionSummaryText(
  policy: SiteRow["retention_policy"],
  t: TranslateFn,
) {
  if (!policy) {
    return "";
  }
  let template: string;
  switch (policy.template) {
    case "30d":
      template = t("scale.management.site.fields.template30d", {
        ns: "views/system",
      });
      break;
    case "90d":
      template = t("scale.management.site.fields.template90d", {
        ns: "views/system",
      });
      break;
    case "180d":
      template = t("scale.management.site.fields.template180d", {
        ns: "views/system",
      });
      break;
    case "custom":
      template = t("scale.management.site.fields.templateCustom", {
        ns: "views/system",
      });
      break;
    default:
      template = policy.template;
  }
  const days =
    policy.retention_days !== null && policy.retention_days !== undefined
      ? `, ${t("scale.management.site.fields.retentionDays", {
          ns: "views/system",
        })}: ${policy.retention_days}`
      : "";
  return `${template}${days}`;
}

function budgetSummaryText(
  budget: CapacityBudget | null | undefined,
  t: TranslateFn,
) {
  if (!budget) {
    return "";
  }
  const parts: string[] = [];
  const add = (key: string, value: number | null | undefined) => {
    if (value !== null && value !== undefined) {
      parts.push(`${t(key, { ns: "views/system" })}: ${value}`);
    }
  };
  add("scale.management.site.fields.maxCameras", budget.max_cameras);
  add("scale.management.site.fields.maxEventRate", budget.max_event_rate);
  add(
    "scale.management.site.fields.maxEmbeddingRate",
    budget.max_embedding_rate,
  );
  add("scale.management.site.fields.maxStorageBytes", budget.max_storage_bytes);
  add(
    "scale.management.site.fields.maxAcceleratorSlots",
    budget.max_accelerator_slots,
  );
  add("scale.management.site.fields.reservedRatio", budget.reserved_ratio);
  return parts.join(", ");
}

function alertsSummaryText(
  alerts: CapacityAlertThresholds | null | undefined,
  t: TranslateFn,
) {
  if (!alerts) {
    return "";
  }
  const parts: string[] = [];
  const add = (key: string, value: number | null | undefined) => {
    if (value !== null && value !== undefined) {
      parts.push(`${t(key, { ns: "views/system" })}: ${value}`);
    }
  };
  add("scale.management.site.fields.eventRate", alerts.event_rate);
  add("scale.management.site.fields.capacityRatio", alerts.capacity_ratio);
  add(
    "scale.management.site.fields.embeddingLatencyMs",
    alerts.embedding_latency_ms,
  );
  add(
    "scale.management.site.fields.retentionWarningDays",
    alerts.retention_warning_days,
  );
  return parts.join(", ");
}

function SitesPanel() {
  const { t } = useTranslation(["views/system"]);
  const isAdmin = useIsAdmin();
  const { mutate: globalMutate } = useSWRConfig();
  const { data, error, isLoading, mutate } = useSWR<SitesResponse>("sites", {
    revalidateOnFocus: false,
  });
  const [createOpen, setCreateOpen] = useState(false);
  const [editingSite, setEditingSite] = useState<SiteRow | null>(null);
  const [deletingSite, setDeletingSite] = useState<SiteRow | null>(null);

  const refreshAfterChange = async () => {
    await Promise.all([
      mutate(),
      revalidateScaleKeys(globalMutate, ["edge-nodes", "nodes"]),
    ]);
  };

  return (
    <div>
      <PanelHeader title={t("scale.sections.sites")} count={data?.count}>
        <div className="flex flex-wrap items-center justify-end gap-2">
          {isAdmin && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-8 gap-1.5"
              onClick={() => setCreateOpen(true)}
            >
              <LuPlus className="size-4" />
              {t("scale.management.site.newButton", {
                ns: "views/system",
              })}
            </Button>
          )}
          <RefreshButton onClick={() => void mutate()} />
        </div>
      </PanelHeader>
      {isLoading && !data ? (
        <PanelMessage>{t("scale.loading")}</PanelMessage>
      ) : error ? (
        <PanelMessage>
          <ScaleErrorAlert error={error} t={t} />
        </PanelMessage>
      ) : !data?.sites.length ? (
        <PanelMessage>{t("scale.empty")}</PanelMessage>
      ) : (
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          {data.sites.map((site) => {
            const configured = site.configured !== false;
            const budget = budgetSummaryText(site.capacity_budget, t);
            const alerts = alertsSummaryText(site.capacity_alert_thresholds, t);
            const retention = retentionSummaryText(site.retention_policy, t);
            return (
              <PanelCard key={site.site_id} className="flex flex-col gap-2">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">
                        {site.name || site.site_id}
                      </span>
                      <StatusChip tone={configured ? "success" : "neutral"}>
                        {configured
                          ? t("scale.management.configured", {
                              ns: "views/system",
                            })
                          : t("scale.management.inherited", {
                              ns: "views/system",
                            })}
                      </StatusChip>
                    </div>
                    {site.name && (
                      <span className="font-mono text-xs text-muted-foreground">
                        {site.site_id}
                      </span>
                    )}
                  </div>
                  {isAdmin && (
                    <div className="flex flex-wrap gap-1.5">
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-7 px-2 text-xs"
                        aria-label={t("scale.management.site.editAria", {
                          ns: "views/system",
                          siteId: site.site_id,
                        })}
                        onClick={() => setEditingSite(site)}
                      >
                        {t("scale.management.edit", {
                          ns: "views/system",
                        })}
                      </Button>
                      {configured && (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 px-2 text-xs text-destructive"
                          aria-label={t("scale.management.site.deleteAria", {
                            ns: "views/system",
                            siteId: site.site_id,
                          })}
                          onClick={() => setDeletingSite(site)}
                        >
                          {t("scale.management.delete", {
                            ns: "views/system",
                          })}
                        </Button>
                      )}
                    </div>
                  )}
                </div>
                <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
                  <span>
                    <span className="text-muted-foreground">
                      {t("scale.sites.nodes")}:
                    </span>{" "}
                    {site.node_count}
                  </span>
                  <span>
                    <span className="text-muted-foreground">
                      {t("scale.sites.cameras")}:
                    </span>{" "}
                    {site.camera_count}
                  </span>
                </div>
                <div className="grid gap-1 text-xs text-muted-foreground">
                  <div className="break-words">
                    {t("scale.management.site.summary.semantic", {
                      ns: "views/system",
                    })}
                    : {semanticSummaryText(site.semantic_search, t)}
                  </div>
                  <div className="break-words">
                    {t("scale.management.site.summary.retention", {
                      ns: "views/system",
                    })}
                    :{" "}
                    {retention ||
                      t("scale.management.site.summary.notConfigured", {
                        ns: "views/system",
                      })}
                  </div>
                  <div className="break-words">
                    {t("scale.management.site.summary.budget", {
                      ns: "views/system",
                    })}
                    :{" "}
                    {budget ||
                      t("scale.management.site.summary.notConfigured", {
                        ns: "views/system",
                      })}
                  </div>
                  <div className="break-words">
                    {t("scale.management.site.summary.alerts", {
                      ns: "views/system",
                    })}
                    :{" "}
                    {alerts ||
                      t("scale.management.site.summary.notConfigured", {
                        ns: "views/system",
                      })}
                  </div>
                  <div className="break-words">
                    {t("scale.sites.nodes")}: {site.node_ids.join(", ") || "-"}
                  </div>
                  <div className="break-words">
                    {t("scale.sites.cameras")}:{" "}
                    {site.camera_ids.join(", ") || "-"}
                  </div>
                </div>
              </PanelCard>
            );
          })}
        </div>
      )}
      {isAdmin && createOpen && (
        <SiteFormDialog
          site={null}
          existingSiteIds={data?.sites.map((site) => site.site_id) ?? []}
          onClose={() => setCreateOpen(false)}
          onSaved={refreshAfterChange}
        />
      )}
      {isAdmin && editingSite && (
        <SiteFormDialog
          site={editingSite}
          initialEtag={data?.etag}
          existingSiteIds={data?.sites.map((site) => site.site_id) ?? []}
          onClose={() => setEditingSite(null)}
          onSaved={refreshAfterChange}
        />
      )}
      {isAdmin && deletingSite && (
        <SiteDeleteDialog
          site={deletingSite}
          initialEtag={data?.etag}
          onClose={() => setDeletingSite(null)}
          onDeleted={refreshAfterChange}
        />
      )}
    </div>
  );
}

function EdgeDeployDialog({
  config,
  onClose,
  onDeployed,
}: {
  config: EdgeNodeConfig;
  onClose: () => void;
  onDeployed: () => void | Promise<void>;
}) {
  const { t } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const handleDeploy = async () => {
    if (saving) {
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await deployEdgeNode(config.node_id);
      toast.success(
        t("scale.management.edgeDeployment.deployStarted", {
          ns: "views/system",
          nodeId: config.node_id,
        }),
      );
      await onDeployed();
      onClose();
    } catch (caught) {
      setError(ScaleApiError.from(caught));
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
      <AlertDialogContent onCloseAutoFocus={onCloseAutoFocus}>
        <AlertDialogHeader>
          <AlertDialogTitle>
            {t("scale.management.edgeDeployment.deployTitle", {
              ns: "views/system",
              nodeId: config.node_id,
            })}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {t("scale.management.edgeDeployment.deployDescription", {
              ns: "views/system",
              nodeId: config.node_id,
              host: config.deployment?.host ?? "-",
            })}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <ScaleErrorAlert error={error} t={t} />
        <AlertDialogFooter>
          <AlertDialogCancel disabled={saving}>
            {t("scale.management.cancel", { ns: "views/system" })}
          </AlertDialogCancel>
          <Button
            type="button"
            disabled={saving}
            onClick={() => void handleDeploy()}
          >
            {saving
              ? t("scale.management.edgeDeployment.deploying", {
                  ns: "views/system",
                })
              : t("scale.management.edgeDeployment.deployConfirm", {
                  ns: "views/system",
                })}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

function NodesPanel() {
  const { t, i18n } = useTranslation(["views/system"]);
  const isAdmin = useIsAdmin();
  const { mutate: globalMutate } = useSWRConfig();
  const [siteFilter, setSiteFilter] = useState("");
  const [registerOpen, setRegisterOpen] = useState(false);
  const [createConfigOpen, setCreateConfigOpen] = useState(false);
  const [editingConfig, setEditingConfig] = useState<EdgeNodeConfig | null>(
    null,
  );
  const [deletingConfig, setDeletingConfig] = useState<EdgeNodeConfig | null>(
    null,
  );
  const [deployConfig, setDeployConfig] = useState<EdgeNodeConfig | null>(null);
  const [modeError, setModeError] = useState<unknown>(null);
  const [savingMode, setSavingMode] = useState(false);
  const [restartDialogOpen, setRestartDialogOpen] = useState(false);
  const { send: sendRestart } = useRestart();
  const [deletingNode, setDeletingNode] = useState<NodeStatus | null>(null);
  const [actionTarget, setActionTarget] = useState<{
    nodeId: string;
    action: "cordon" | "uncordon";
  } | null>(null);
  const [drainTarget, setDrainTarget] = useState<{
    node: NodeStatus;
    progress: boolean;
  } | null>(null);
  const [cancelDrainTarget, setCancelDrainTarget] = useState<NodeStatus | null>(
    null,
  );
  const [desiredStateNodeId, setDesiredStateNodeId] = useState<string | null>(
    null,
  );
  const [capabilitiesNode, setCapabilitiesNode] = useState<NodeStatus | null>(
    null,
  );
  const trimmedSite = siteFilter.trim();
  const { data, error, isLoading, mutate } = useSWR<NodesResponse>(
    trimmedSite
      ? ["nodes", { site: trimmedSite, fields: NODE_LIST_FIELDS }]
      : ["nodes", { fields: NODE_LIST_FIELDS }],
    { revalidateOnFocus: false },
  );
  const { data: sitesData } = useSWR<SitesResponse>("sites", {
    revalidateOnFocus: false,
  });
  const {
    data: edgeNodesData,
    error: edgeNodesError,
    isLoading: edgeNodesLoading,
    mutate: mutateEdgeNodes,
  } = useSWR<EdgeNodesResponse>("edge-nodes", {
    revalidateOnFocus: false,
  });
  const {
    data: deploymentModeData,
    error: deploymentModeError,
    isLoading: deploymentModeLoading,
    mutate: mutateDeploymentMode,
  } = useSWR<DeploymentModeResponse>(
    isAdmin ? "deployment/mode" : null,
    fetchDeploymentMode,
    { revalidateOnFocus: false },
  );
  const {
    data: edgeDeploymentsData,
    error: edgeDeploymentsError,
    mutate: mutateEdgeDeployments,
  } = useSWR<EdgeDeploymentsResponse>(
    isAdmin ? "edge-deployments" : null,
    fetchEdgeDeployments,
    {
      revalidateOnFocus: false,
      refreshInterval: (latest) =>
        latest?.edge_deployments.some(
          (deployment) => deployment.state === "deploying",
        )
          ? 2000
          : 0,
    },
  );

  const siteOptions = sitesData?.sites ?? [];
  const edgeDeploymentById = new Map(
    (edgeDeploymentsData?.edge_deployments ?? []).map((status) => [
      status.node_id,
      status,
    ]),
  );

  const refreshAfterNodeChange = async () => {
    await Promise.all([
      mutate(),
      revalidateScaleKeys(globalMutate, [
        "sites",
        "scheduler/status",
        "placements",
      ]),
    ]);
  };

  const refreshAfterConfigChange = async () => {
    await Promise.all([
      mutateEdgeNodes(),
      mutateEdgeDeployments(),
      mutate(),
      revalidateScaleKeys(globalMutate, ["sites"]),
    ]);
  };

  const refreshAfterDeployment = async () => {
    await Promise.all([
      mutateEdgeDeployments(),
      mutateEdgeNodes(),
      mutateDeploymentMode(),
      mutate(),
      revalidateScaleKeys(globalMutate, ["sites"]),
    ]);
  };

  const refreshAfterDrain = async () => {
    await Promise.all([
      mutate(),
      revalidateScaleKeys(globalMutate, ["sites", "migrations"]),
    ]);
  };

  const refreshAll = () => {
    void Promise.all([
      mutate(),
      mutateEdgeNodes(),
      mutateDeploymentMode(),
      mutateEdgeDeployments(),
      revalidateScaleKeys(globalMutate, ["sites"]),
    ]);
  };

  const handleModeChange = async (value: string) => {
    if (savingMode || !deploymentModeData) {
      return;
    }
    const nextMode = value as DeploymentMode;
    if (nextMode === deploymentModeData.configured_mode) {
      return;
    }
    setSavingMode(true);
    setModeError(null);
    try {
      const response = await saveDeploymentMode(
        nextMode,
        deploymentModeData.etag,
      );
      toast.success(
        t("scale.management.deploymentMode.saveSuccess", {
          ns: "views/system",
          mode: localizeDeploymentMode(nextMode, t),
        }),
      );
      await Promise.all([mutateDeploymentMode(), mutateEdgeDeployments()]);
      if (response.restart_required) {
        setRestartDialogOpen(true);
      }
    } catch (caught) {
      setModeError(ScaleApiError.from(caught));
    } finally {
      setSavingMode(false);
    }
  };

  return (
    <div>
      <PanelHeader title={t("scale.sections.nodes")} count={data?.count}>
        <div className="flex flex-wrap items-center justify-end gap-2">
          {isAdmin && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-8 gap-1.5"
              onClick={() => setRegisterOpen(true)}
            >
              <LuPlus className="size-4" />
              {t("scale.management.register.button", {
                ns: "views/system",
              })}
            </Button>
          )}
          <FilterToolbar
            label={t("scale.filters.site")}
            value={siteFilter}
            onChange={setSiteFilter}
            onRefresh={refreshAll}
          />
        </div>
      </PanelHeader>

      {isAdmin && (
        <PanelCard className="mb-3">
          <PanelHeader
            title={t("scale.management.deploymentMode.title", {
              ns: "views/system",
            })}
          >
            <RefreshButton
              onClick={() =>
                void Promise.all([
                  mutateDeploymentMode(),
                  mutateEdgeDeployments(),
                ])
              }
            />
          </PanelHeader>
          <p className="text-xs text-muted-foreground">
            {t("scale.management.deploymentMode.description", {
              ns: "views/system",
            })}
          </p>
          {deploymentModeError ? (
            <ScaleErrorAlert error={deploymentModeError} t={t} />
          ) : deploymentModeLoading && !deploymentModeData ? (
            <p className="mt-3 text-sm text-muted-foreground">
              {t("scale.loading")}
            </p>
          ) : deploymentModeData ? (
            <>
              <ToggleGroup
                type="single"
                value={deploymentModeData.configured_mode}
                onValueChange={(value) => {
                  if (value) {
                    void handleModeChange(value);
                  }
                }}
                className="mt-3 grid w-full gap-2 sm:grid-cols-2"
              >
                {(deploymentModeData.available_modes?.length
                  ? deploymentModeData.available_modes
                  : (["all-in-one", "control-plane"] as DeploymentMode[])
                ).map((mode) => (
                  <ToggleGroupItem
                    key={mode}
                    value={mode}
                    disabled={savingMode}
                    className="flex h-auto flex-col items-start gap-1 p-3 text-left"
                  >
                    <span className="font-medium">
                      {localizeDeploymentMode(mode, t)}
                    </span>
                    <span className="whitespace-normal text-xs font-normal text-muted-foreground">
                      {t(
                        `scale.management.deploymentMode.modeDescriptions.${
                          mode === "all-in-one" ? "allInOne" : "controlPlane"
                        }`,
                        { ns: "views/system" },
                      )}
                    </span>
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
              {savingMode && (
                <p className="mt-1 text-xs text-muted-foreground">
                  {t("scale.management.saving", { ns: "views/system" })}
                </p>
              )}
              <div className="mt-3 grid gap-2 sm:grid-cols-3">
                <DetailItem
                  label={t("scale.management.deploymentMode.configuredMode", {
                    ns: "views/system",
                  })}
                >
                  {localizeDeploymentMode(
                    deploymentModeData.configured_mode,
                    t,
                  )}
                </DetailItem>
                <DetailItem
                  label={t("scale.management.deploymentMode.effectiveMode", {
                    ns: "views/system",
                  })}
                >
                  {localizeDeploymentMode(deploymentModeData.effective_mode, t)}
                </DetailItem>
                <DetailItem
                  label={t("scale.management.deploymentMode.runningMode", {
                    ns: "views/system",
                  })}
                >
                  {localizeDeploymentMode(deploymentModeData.running_mode, t)}
                </DetailItem>
              </div>
              {deploymentModeData.override_source && (
                <div className="mt-2 rounded-lg bg-secondary p-2.5 text-xs text-muted-foreground">
                  {t("scale.management.deploymentMode.overrideNotice", {
                    ns: "views/system",
                    source:
                      deploymentModeData.override_source === "cli"
                        ? t(
                            "scale.management.deploymentMode.overrideSources.cli",
                            {
                              ns: "views/system",
                            },
                          )
                        : t(
                            "scale.management.deploymentMode.overrideSources.environment",
                            { ns: "views/system" },
                          ),
                    mode: localizeDeploymentMode(
                      deploymentModeData.override_mode ??
                        deploymentModeData.effective_mode,
                      t,
                    ),
                  })}
                </div>
              )}
              {deploymentModeData.restart_required && (
                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-400">
                  <span>
                    {t("scale.management.deploymentMode.restartRequired", {
                      ns: "views/system",
                    })}
                  </span>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-7 px-2 text-xs"
                    onClick={() => setRestartDialogOpen(true)}
                  >
                    {t("scale.management.deploymentMode.restartButton", {
                      ns: "views/system",
                    })}
                  </Button>
                </div>
              )}
              {(deploymentModeData.running_mode !== "control-plane" ||
                !deploymentModeData.edge_channel_enabled) && (
                <p className="mt-2 text-xs text-muted-foreground">
                  {t("scale.management.deploymentMode.controlPlaneDeployHint", {
                    ns: "views/system",
                  })}
                </p>
              )}
              <ScaleErrorAlert error={modeError} t={t} />
            </>
          ) : null}
        </PanelCard>
      )}

      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <div className="text-sm font-medium text-muted-foreground">
            {t("scale.management.edgeNode.title", {
              ns: "views/system",
            })}
          </div>
          <span className="rounded-full bg-secondary px-2 py-0.5 text-xs text-muted-foreground">
            {edgeNodesData?.count ?? edgeNodesData?.edge_nodes.length ?? 0}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {isAdmin && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-8 gap-1.5"
              onClick={() => setCreateConfigOpen(true)}
            >
              <LuPlus className="size-4" />
              {t("scale.management.edgeNode.newButton", {
                ns: "views/system",
              })}
            </Button>
          )}
          <RefreshButton
            onClick={() =>
              void Promise.all([mutateEdgeNodes(), mutateEdgeDeployments()])
            }
          />
        </div>
      </div>

      {isAdmin && edgeDeploymentsError && (
        <PanelMessage>
          <ScaleErrorAlert error={edgeDeploymentsError} t={t} />
        </PanelMessage>
      )}

      {edgeNodesLoading && !edgeNodesData ? (
        <PanelMessage>{t("scale.loading")}</PanelMessage>
      ) : edgeNodesError ? (
        <PanelMessage>
          <ScaleErrorAlert error={edgeNodesError} t={t} />
        </PanelMessage>
      ) : !edgeNodesData?.edge_nodes.length ? (
        <PanelMessage>
          {t("scale.management.edgeNode.empty", { ns: "views/system" })}
        </PanelMessage>
      ) : (
        <PanelCard>
          {edgeNodesData.edge_nodes.map((config) => {
            const deploymentStatus = edgeDeploymentById.get(config.node_id);
            const deploymentState: EdgeDeploymentState =
              deploymentStatus?.state ?? "not_deployed";
            const deploymentBusy = deploymentState === "deploying";
            const deploymentCanRun =
              deploymentModeData?.running_mode === "control-plane" &&
              deploymentModeData?.edge_channel_enabled === true;
            return (
              <div
                key={config.node_id}
                className="flex flex-col gap-2 border-b border-border px-1 py-2 text-sm last:border-b-0"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="font-medium">{config.node_id}</div>
                    <div className="text-xs text-muted-foreground">
                      {t("scale.management.edgeNode.fields.site", {
                        ns: "views/system",
                      })}
                      :{" "}
                      {config.site ||
                        t("scale.management.edgeNode.fields.noSite", {
                          ns: "views/system",
                        })}
                    </div>
                  </div>
                  {isAdmin && (
                    <div className="flex flex-wrap gap-1.5">
                      {config.deployment && (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 px-2 text-xs"
                          aria-label={t(
                            "scale.management.edgeDeployment.deployAria",
                            {
                              ns: "views/system",
                              nodeId: config.node_id,
                            },
                          )}
                          disabled={!deploymentCanRun || deploymentBusy}
                          title={
                            !deploymentCanRun
                              ? t(
                                  "scale.management.deploymentMode.controlPlaneDeployHint",
                                  { ns: "views/system" },
                                )
                              : undefined
                          }
                          onClick={() => setDeployConfig(config)}
                        >
                          {deploymentBusy
                            ? t("scale.management.edgeDeployment.deploying", {
                                ns: "views/system",
                              })
                            : t(
                                "scale.management.edgeDeployment.deployButton",
                                {
                                  ns: "views/system",
                                },
                              )}
                        </Button>
                      )}
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-7 px-2 text-xs"
                        aria-label={t("scale.management.edgeNode.editAria", {
                          ns: "views/system",
                          nodeId: config.node_id,
                        })}
                        onClick={() => setEditingConfig(config)}
                      >
                        {t("scale.management.edit", {
                          ns: "views/system",
                        })}
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-7 px-2 text-xs text-destructive"
                        aria-label={t("scale.management.edgeNode.deleteAria", {
                          ns: "views/system",
                          nodeId: config.node_id,
                        })}
                        onClick={() => setDeletingConfig(config)}
                      >
                        {t("scale.management.delete", {
                          ns: "views/system",
                        })}
                      </Button>
                    </div>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <span className="text-muted-foreground">
                    {t("scale.management.edgeNode.fields.capabilities", {
                      ns: "views/system",
                    })}
                    :
                  </span>
                  {config.capabilities?.length ? (
                    config.capabilities.map((capability) => (
                      <StatusChip key={capability}>{capability}</StatusChip>
                    ))
                  ) : (
                    <span>-</span>
                  )}
                </div>
                <div className="break-words text-xs text-muted-foreground">
                  {t("scale.management.edgeNode.fields.capacityBudget", {
                    ns: "views/system",
                  })}
                  :{" "}
                  {budgetSummaryText(config.capacity_budget, t) ||
                    t("scale.management.none", { ns: "views/system" })}
                </div>
                {isAdmin && (
                  <div className="flex flex-wrap items-center gap-1.5 text-xs">
                    <span className="text-muted-foreground">
                      {t("scale.management.edgeDeployment.statusLabel", {
                        ns: "views/system",
                      })}
                      :
                    </span>
                    <StatusChip tone={edgeDeploymentStateTone(deploymentState)}>
                      {localizeEdgeDeploymentState(deploymentState, t)}
                    </StatusChip>
                    {deploymentStatus?.host && (
                      <span className="text-muted-foreground">
                        {deploymentStatus.host}
                      </span>
                    )}
                  </div>
                )}
                {isAdmin && config.deployment ? (
                  <div className="break-words text-xs text-muted-foreground">
                    {t("scale.management.edgeDeployment.target", {
                      ns: "views/system",
                      target: `${config.deployment.username ?? "root"}@${config.deployment.host}:${config.deployment.ssh_port ?? 22}`,
                    })}
                  </div>
                ) : isAdmin ? (
                  <div className="text-xs text-muted-foreground">
                    {t("scale.management.edgeDeployment.notConfiguredHint", {
                      ns: "views/system",
                    })}
                  </div>
                ) : null}
                {isAdmin && deploymentStatus?.error && (
                  <div className="break-words text-xs text-destructive">
                    {deploymentStatus.error}
                  </div>
                )}
              </div>
            );
          })}
        </PanelCard>
      )}

      <div className="mb-2 mt-4 flex items-center gap-2">
        <div className="text-sm font-medium text-muted-foreground">
          {t("scale.management.runtimeNodes", { ns: "views/system" })}
        </div>
        <span className="rounded-full bg-secondary px-2 py-0.5 text-xs text-muted-foreground">
          {data?.count ?? 0}
        </span>
      </div>

      {isLoading && !data ? (
        <PanelMessage>{t("scale.loading")}</PanelMessage>
      ) : error ? (
        <PanelMessage>
          <ScaleErrorAlert error={error} t={t} />
        </PanelMessage>
      ) : !data?.nodes.length ? (
        <PanelMessage>{t("scale.empty")}</PanelMessage>
      ) : (
        <PanelCard>
          {data.nodes.map((node) => (
            <div
              key={node.node_id}
              className="flex flex-col gap-2 border-b border-border px-1 py-2 text-sm last:border-b-0"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="font-medium">{node.node_id}</div>
                  <div className="text-xs text-muted-foreground">
                    {node.site_id || "-"}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <StatusChip tone={nodeStateTone(node.state, node.healthy)}>
                    {localizeNodeState(node.state, node.healthy, t)}
                  </StatusChip>
                  {node.degraded && (
                    <StatusChip tone="danger">
                      {t("scale.nodes.degraded")}
                    </StatusChip>
                  )}
                  {node.cordoned && (
                    <StatusChip tone="warning">
                      {t("scale.nodes.cordoned")}
                    </StatusChip>
                  )}
                  {node.draining && (
                    <StatusChip tone="warning">
                      {t("scale.nodes.draining")}
                    </StatusChip>
                  )}
                  <span className="text-muted-foreground">
                    {t("scale.nodes.heartbeat")}:{" "}
                    {formatTimestamp(node.last_heartbeat_at, i18n.language)}
                  </span>
                </div>
              </div>
              <div className="text-xs text-muted-foreground">
                {nodeCapabilitiesSummary(node.capabilities)}
              </div>
              {isAdmin && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-7 px-2 text-xs"
                    aria-label={t("scale.management.capabilities.editAria", {
                      ns: "views/system",
                      nodeId: node.node_id,
                    })}
                    onClick={() => setCapabilitiesNode(node)}
                  >
                    {t("scale.management.edit", { ns: "views/system" })}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-7 px-2 text-xs"
                    aria-label={t("scale.management.desiredState.buttonAria", {
                      ns: "views/system",
                      nodeId: node.node_id,
                    })}
                    onClick={() => setDesiredStateNodeId(node.node_id)}
                  >
                    {t("scale.management.desiredState.button", {
                      ns: "views/system",
                    })}
                  </Button>
                  {node.cordoned ? (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 px-2 text-xs"
                      aria-label={t("scale.management.lifecycle.uncordonAria", {
                        ns: "views/system",
                        nodeId: node.node_id,
                      })}
                      onClick={() =>
                        setActionTarget({
                          nodeId: node.node_id,
                          action: "uncordon",
                        })
                      }
                    >
                      {t("scale.management.lifecycle.uncordon", {
                        ns: "views/system",
                      })}
                    </Button>
                  ) : (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 px-2 text-xs"
                      aria-label={t("scale.management.lifecycle.cordonAria", {
                        ns: "views/system",
                        nodeId: node.node_id,
                      })}
                      onClick={() =>
                        setActionTarget({
                          nodeId: node.node_id,
                          action: "cordon",
                        })
                      }
                    >
                      {t("scale.management.lifecycle.cordon", {
                        ns: "views/system",
                      })}
                    </Button>
                  )}
                  {node.draining ? (
                    <>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-7 px-2 text-xs"
                        aria-label={t("scale.management.drain.progressAria", {
                          ns: "views/system",
                          nodeId: node.node_id,
                        })}
                        onClick={() => setDrainTarget({ node, progress: true })}
                      >
                        {t("scale.management.drain.progressButton", {
                          ns: "views/system",
                        })}
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-7 px-2 text-xs text-destructive"
                        aria-label={t("scale.management.drain.cancelAria", {
                          ns: "views/system",
                          nodeId: node.node_id,
                        })}
                        onClick={() => setCancelDrainTarget(node)}
                      >
                        {t("scale.management.drain.cancelButton", {
                          ns: "views/system",
                        })}
                      </Button>
                    </>
                  ) : (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 px-2 text-xs"
                      aria-label={t("scale.management.drain.startAria", {
                        ns: "views/system",
                        nodeId: node.node_id,
                      })}
                      onClick={() => setDrainTarget({ node, progress: false })}
                    >
                      {t("scale.management.drain.button", {
                        ns: "views/system",
                      })}
                    </Button>
                  )}
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-7 px-2 text-xs text-destructive"
                    aria-label={t("scale.management.nodeDelete.deleteAria", {
                      ns: "views/system",
                      nodeId: node.node_id,
                    })}
                    onClick={() => setDeletingNode(node)}
                  >
                    {t("scale.management.delete", {
                      ns: "views/system",
                    })}
                  </Button>
                </div>
              )}
            </div>
          ))}
        </PanelCard>
      )}

      {isAdmin && registerOpen && (
        <NodeRegisterDialog
          sites={siteOptions}
          onClose={() => setRegisterOpen(false)}
          onRegistered={refreshAfterNodeChange}
        />
      )}
      {isAdmin && createConfigOpen && (
        <EdgeNodeConfigFormDialog
          config={null}
          sites={siteOptions}
          existingNodeIds={
            edgeNodesData?.edge_nodes.map((config) => config.node_id) ?? []
          }
          onClose={() => setCreateConfigOpen(false)}
          onSaved={refreshAfterConfigChange}
        />
      )}
      {isAdmin && editingConfig && (
        <EdgeNodeConfigFormDialog
          config={editingConfig}
          initialEtag={edgeNodesData?.etag}
          sites={siteOptions}
          existingNodeIds={
            edgeNodesData?.edge_nodes.map((config) => config.node_id) ?? []
          }
          onClose={() => setEditingConfig(null)}
          onSaved={refreshAfterConfigChange}
        />
      )}
      {isAdmin && deployConfig && (
        <EdgeDeployDialog
          config={deployConfig}
          onClose={() => setDeployConfig(null)}
          onDeployed={refreshAfterDeployment}
        />
      )}
      <RestartDialog
        isOpen={restartDialogOpen}
        onClose={() => setRestartDialogOpen(false)}
        onRestart={() => sendRestart("restart")}
      />
      {isAdmin && deletingConfig && (
        <EdgeNodeConfigDeleteDialog
          config={deletingConfig}
          initialEtag={edgeNodesData?.etag}
          onClose={() => setDeletingConfig(null)}
          onDeleted={refreshAfterConfigChange}
        />
      )}
      {isAdmin && actionTarget && (
        <NodeActionConfirmDialog
          nodeId={actionTarget.nodeId}
          action={actionTarget.action}
          onClose={() => setActionTarget(null)}
          onDone={refreshAfterNodeChange}
        />
      )}
      {isAdmin && drainTarget && (
        <NodeDrainDialog
          node={drainTarget.node}
          nodes={data?.nodes ?? []}
          startInProgressMode={drainTarget.progress}
          onClose={() => setDrainTarget(null)}
          onChanged={refreshAfterDrain}
          onCompleted={refreshAfterDrain}
        />
      )}
      {isAdmin && cancelDrainTarget && (
        <NodeDrainCancelDialog
          nodeId={cancelDrainTarget.node_id}
          onClose={() => setCancelDrainTarget(null)}
          onCancelled={refreshAfterDrain}
        />
      )}
      {isAdmin && deletingNode && (
        <NodeDeleteDialog
          nodeId={deletingNode.node_id}
          onClose={() => setDeletingNode(null)}
          onDeleted={refreshAfterDrain}
        />
      )}
      {isAdmin && desiredStateNodeId && (
        <DesiredStateDialog
          nodeId={desiredStateNodeId}
          onClose={() => setDesiredStateNodeId(null)}
        />
      )}
      {isAdmin && capabilitiesNode && (
        <NodeCapabilitiesDialog
          node={capabilitiesNode}
          onClose={() => setCapabilitiesNode(null)}
          onUpdated={refreshAfterNodeChange}
        />
      )}
    </div>
  );
}

function CapacityPanel() {
  const { t } = useTranslation(["views/system"]);
  const [siteFilter, setSiteFilter] = useState("");
  const [nodeFilter, setNodeFilter] = useState("");
  const [cameraFilter, setCameraFilter] = useState("");
  const [windowSeconds, setWindowSeconds] = useState("3600");
  const trimmedSite = siteFilter.trim();
  const trimmedNode = nodeFilter.trim();
  const trimmedCamera = cameraFilter.trim();
  const params = {
    ...(trimmedSite ? { site_id: trimmedSite } : {}),
    ...(trimmedNode ? { node_id: trimmedNode } : {}),
    ...(trimmedCamera ? { camera_id: trimmedCamera } : {}),
    window_seconds: Number(windowSeconds) || 3600,
  };
  const { data, error, isLoading, mutate } = useSWR<CapacitySummaryResponse>(
    ["capacity/summary", params],
    () => fetchCapacitySummary(params) as Promise<CapacitySummaryResponse>,
    { revalidateOnFocus: false },
  );
  const {
    data: scheduler,
    error: schedulerError,
    isLoading: schedulerLoading,
    mutate: mutateScheduler,
  } = useSWR<SchedulerStatusResponse>(
    ["scheduler/status", trimmedSite],
    () => fetchSchedulerStatus(trimmedSite || undefined),
    { revalidateOnFocus: false },
  );
  const alerts = data?.alerts ?? [];
  const refreshAll = () => {
    void mutate();
    void mutateScheduler();
  };

  return (
    <div>
      <PanelHeader title={t("scale.sections.capacity")}>
        <div className="flex flex-wrap items-end justify-end gap-2">
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.site")}</span>
            <Input
              id="capacity-filter-site"
              className="h-8 w-32"
              value={siteFilter}
              onChange={(event) => setSiteFilter(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.node")}</span>
            <Input
              id="capacity-filter-node"
              className="h-8 w-32"
              value={nodeFilter}
              onChange={(event) => setNodeFilter(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.camera")}</span>
            <Input
              id="capacity-filter-camera"
              className="h-8 w-32"
              value={cameraFilter}
              onChange={(event) => setCameraFilter(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.timeWindow")}</span>
            <select
              id="capacity-filter-window"
              className="h-8 rounded-md border border-input bg-background px-2 text-sm"
              value={windowSeconds}
              onChange={(event) => setWindowSeconds(event.target.value)}
            >
              <option value="3600">{t("scale.capacity.window.oneHour")}</option>
              <option value="21600">
                {t("scale.capacity.window.sixHours")}
              </option>
              <option value="86400">
                {t("scale.capacity.window.twentyFourHours")}
              </option>
            </select>
          </label>
          <RefreshButton onClick={refreshAll} />
        </div>
      </PanelHeader>
      {isLoading && !data ? (
        <PanelMessage>{t("scale.loading")}</PanelMessage>
      ) : error ? (
        <PanelMessage>
          <ScaleErrorAlert error={error} t={t} />
        </PanelMessage>
      ) : (
        <div className="flex flex-col gap-3">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
            <StatCard
              label={t("scale.capacity.sites")}
              value={data?.sites?.length ?? 0}
            />
            <StatCard
              label={t("scale.capacity.nodes")}
              value={data?.nodes?.length ?? 0}
            />
            <StatCard
              label={t("scale.capacity.cameras")}
              value={data?.cameras?.length ?? 0}
            />
            <StatCard
              label={t("scale.capacity.alerts")}
              value={data?.alert_count ?? alerts.length}
            />
            <StatCard
              label={t("scale.capacity.cache")}
              value={
                data?.cache_hit
                  ? t("scale.capacity.cacheHit")
                  : t("scale.capacity.cacheMiss")
              }
            />
          </div>
          {alerts.length === 0 ? (
            <PanelMessage>{t("scale.capacity.noAlerts")}</PanelMessage>
          ) : (
            <PanelCard>
              {alerts.map((alert) => (
                <div
                  key={alert.alert_id}
                  className="border-b border-border px-1 py-2 text-sm last:border-b-0"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-medium">
                        {localizeAlertType(alert.type, t)}
                      </span>
                      <StatusChip tone={severityTone(alert.severity)}>
                        {localizeSeverity(alert.severity, t)}
                      </StatusChip>
                    </div>
                    <span className="text-xs text-muted-foreground">
                      {alert.site_id || "-"} / {alert.metric}
                    </span>
                  </div>
                  <div className="mt-1 text-xs text-muted-foreground">
                    {alert.current} / {alert.threshold} {alert.unit || ""}
                  </div>
                  {alert.message && (
                    <div className="mt-1 text-xs">{alert.message}</div>
                  )}
                </div>
              ))}
            </PanelCard>
          )}
        </div>
      )}

      <div className="mt-4">
        <PanelHeader
          title={t("scale.capacity.schedulerTitle")}
          count={scheduler?.nodes.length ?? 0}
        />
        {schedulerLoading && !scheduler ? (
          <PanelMessage>{t("scale.loading")}</PanelMessage>
        ) : schedulerError ? (
          <PanelMessage>
            <ScaleErrorAlert error={schedulerError} t={t} />
          </PanelMessage>
        ) : !scheduler?.nodes.length ? (
          <PanelMessage>{t("scale.capacity.schedulerEmpty")}</PanelMessage>
        ) : (
          <PanelCard className="overflow-x-auto">
            <table className="w-full min-w-[960px] text-left text-xs">
              <thead className="text-muted-foreground">
                <tr className="border-b border-border">
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.node")}
                  </th>
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.site")}
                  </th>
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.capabilities")}
                  </th>
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.health")}
                  </th>
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.cordon")}
                  </th>
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.drain")}
                  </th>
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.eligible")}
                  </th>
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.capacity")}
                  </th>
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.usage")}
                  </th>
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.violations")}
                  </th>
                  <th className="px-1 py-2">
                    {t("scale.capacity.columns.degradedReasons")}
                  </th>
                </tr>
              </thead>
              <tbody>
                {scheduler.nodes.map((node) => {
                  const violations = [
                    ...(node.capacity_violations ?? []),
                    ...(node.headroom_violations ?? []),
                  ].map((item) => blockedDimensionText(t, item));
                  return (
                    <tr
                      key={node.node_id}
                      className="border-b border-border align-top last:border-b-0"
                    >
                      <td className="px-1 py-2 font-medium">{node.node_id}</td>
                      <td className="px-1 py-2">{node.site_id || "-"}</td>
                      <td className="px-1 py-2">
                        {node.capabilities.join(", ") || "-"}
                      </td>
                      <td className="px-1 py-2">
                        {node.healthy
                          ? t("scale.values.yes")
                          : t("scale.values.no")}
                      </td>
                      <td className="px-1 py-2">
                        {node.cordoned
                          ? t("scale.values.yes")
                          : t("scale.values.no")}
                      </td>
                      <td className="px-1 py-2">
                        {node.draining
                          ? t("scale.values.yes")
                          : t("scale.values.no")}
                      </td>
                      <td className="px-1 py-2">
                        {node.eligible
                          ? t("scale.values.yes")
                          : t("scale.values.no")}
                      </td>
                      <td className="px-1 py-2">
                        {node.usage?.cameras ?? 0} /{" "}
                        {node.capacity?.max_cameras ?? "-"}
                      </td>
                      <td className="px-1 py-2">
                        {t("scale.capacity.usage.cameras", {
                          value: node.usage?.cameras ?? 0,
                        })}
                        {", "}
                        {t("scale.capacity.usage.eventRate", {
                          value: node.usage?.event_rate ?? 0,
                        })}
                        {", "}
                        {t("scale.capacity.usage.embeddingRate", {
                          value: node.usage?.embedding_rate ?? 0,
                        })}
                      </td>
                      <td className="px-1 py-2">
                        {violations.join(", ") || "-"}
                      </td>
                      <td className="px-1 py-2">
                        {(node.degraded_reasons ?? []).join(", ") || "-"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </PanelCard>
        )}
      </div>
    </div>
  );
}

function MigrationsPanel() {
  const { t, i18n } = useTranslation(["views/system"]);
  const { mutate: globalMutate } = useSWRConfig();
  const isAdmin = useIsAdmin();
  const [cameraFilter, setCameraFilter] = useState("");
  const [fromNodeFilter, setFromNodeFilter] = useState("");
  const [toNodeFilter, setToNodeFilter] = useState("");
  const [outcomeFilter, setOutcomeFilter] = useState("");
  const [limitFilter, setLimitFilter] = useState("50");
  const [reassignOpen, setReassignOpen] = useState(false);
  const [reassignTarget, setReassignTarget] = useState("");
  const [reassignSaving, setReassignSaving] = useState(false);
  const [reassignError, setReassignError] = useState<unknown>(null);
  const [reassignResult, setReassignResult] =
    useState<ReassignExpiredResponse | null>(null);
  const trimmedCamera = cameraFilter.trim();
  const trimmedFrom = fromNodeFilter.trim();
  const trimmedTo = toNodeFilter.trim();
  const parsedLimit = Number(limitFilter);
  const limit =
    Number.isFinite(parsedLimit) && parsedLimit > 0 ? parsedLimit : 50;
  const migrationParams = {
    ...(trimmedCamera ? { camera_id: trimmedCamera } : {}),
    ...(trimmedFrom ? { from_node_id: trimmedFrom } : {}),
    ...(trimmedTo ? { to_node_id: trimmedTo } : {}),
    ...(outcomeFilter ? { outcome: outcomeFilter } : {}),
    limit,
  };
  const interruptionParams = trimmedCamera
    ? { camera_id: trimmedCamera, unresolved_only: true }
    : { unresolved_only: true };
  const {
    data: migrations,
    error: migrationsError,
    isLoading: migrationsLoading,
    mutate: mutateMigrations,
  } = useSWR<MigrationsResponse>(
    ["migrations", migrationParams],
    () => fetchMigrations(migrationParams),
    { revalidateOnFocus: false },
  );
  const {
    data: interruptions,
    error: interruptionsError,
    isLoading: interruptionsLoading,
    mutate: mutateInterruptions,
  } = useSWR<InterruptionsResponse>(
    ["migrations/interruptions", interruptionParams],
    { revalidateOnFocus: false },
  );
  const refreshAll = () => {
    void mutateMigrations();
    void mutateInterruptions();
  };
  const clearFilters = () => {
    setCameraFilter("");
    setFromNodeFilter("");
    setToNodeFilter("");
    setOutcomeFilter("");
    setLimitFilter("50");
  };
  const openReassign = () => {
    setReassignTarget("");
    setReassignError(null);
    setReassignResult(null);
    setReassignOpen(true);
  };
  const closeReassign = () => {
    if (reassignSaving) {
      return;
    }
    setReassignOpen(false);
    setReassignError(null);
    setReassignResult(null);
  };
  const submitReassign = async () => {
    setReassignSaving(true);
    setReassignError(null);
    try {
      const result = await reassignExpiredCameras(
        reassignTarget.trim() || undefined,
      );
      setReassignResult(result);
      toast.success(t("scale.migrations.reassignSuccess"));
      await Promise.all([
        mutateMigrations(),
        mutateInterruptions(),
        revalidateScaleKeys(globalMutate, [
          "nodes",
          "sites",
          "placements",
          "migrations",
        ]),
      ]);
    } catch (error) {
      setReassignError(error);
    } finally {
      setReassignSaving(false);
    }
  };
  const unresolved = (reassignResult?.unresolved_interruptions ?? [])
    .map((item) => {
      if (item && typeof item === "object" && "camera_id" in item) {
        return String(item.camera_id ?? "");
      }
      return String(item ?? "");
    })
    .filter(Boolean);

  return (
    <div>
      <PanelHeader title={t("scale.sections.migrations")}>
        <div className="flex flex-wrap items-end justify-end gap-2">
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.camera")}</span>
            <Input
              id="migration-filter-camera"
              className="h-8 w-28"
              value={cameraFilter}
              onChange={(event) => setCameraFilter(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.fromNode")}</span>
            <Input
              id="migration-filter-from-node"
              className="h-8 w-28"
              value={fromNodeFilter}
              onChange={(event) => setFromNodeFilter(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.toNode")}</span>
            <Input
              id="migration-filter-to-node"
              className="h-8 w-28"
              value={toNodeFilter}
              onChange={(event) => setToNodeFilter(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.outcome")}</span>
            <select
              id="migration-filter-outcome"
              className="h-8 rounded-md border border-input bg-background px-2 text-sm"
              value={outcomeFilter}
              onChange={(event) => setOutcomeFilter(event.target.value)}
            >
              <option value="">{t("scale.filters.all")}</option>
              <option value="migrated">
                {t("scale.migrations.outcomes.migrated")}
              </option>
              <option value="failed">
                {t("scale.migrations.outcomes.failed")}
              </option>
              <option value="rejected">
                {t("scale.migrations.outcomes.rejected")}
              </option>
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.limit")}</span>
            <Input
              id="migration-filter-limit"
              className="h-8 w-20"
              type="number"
              min={1}
              value={limitFilter}
              onChange={(event) => setLimitFilter(event.target.value)}
            />
          </label>
          <Button variant="ghost" size="sm" onClick={clearFilters}>
            {t("scale.filters.clear")}
          </Button>
          {isAdmin && (
            <Button
              variant="secondary"
              size="sm"
              aria-label={t("scale.migrations.reassignAria")}
              onClick={openReassign}
            >
              {t("scale.migrations.reassignButton")}
            </Button>
          )}
          <RefreshButton onClick={refreshAll} />
        </div>
      </PanelHeader>
      <div className="mb-3">
        <PanelHeader
          title={t("scale.migrations.interruptions")}
          count={interruptions?.count ?? 0}
        />
        {interruptionsLoading && !interruptions ? (
          <PanelMessage>{t("scale.loading")}</PanelMessage>
        ) : interruptionsError ? (
          <PanelMessage>
            <ScaleErrorAlert error={interruptionsError} t={t} />
          </PanelMessage>
        ) : !interruptions?.interruptions.length ? (
          <PanelMessage>{t("scale.migrations.noInterruptions")}</PanelMessage>
        ) : (
          <PanelCard>
            {interruptions.interruptions.map((item) => (
              <div
                key={item.interruption_id}
                className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-1 py-2 text-sm last:border-b-0"
              >
                <span className="font-medium">{item.camera_id}</span>
                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <span className="text-muted-foreground">
                    {item.previous_node_id || "-"} / {item.site_id || "-"}
                  </span>
                  <StatusChip tone={item.available ? "success" : "danger"}>
                    {item.available
                      ? t("scale.migrations.available")
                      : t("scale.migrations.unavailable")}
                  </StatusChip>
                </div>
              </div>
            ))}
          </PanelCard>
        )}
      </div>
      <div>
        <PanelHeader
          title={t("scale.migrations.history")}
          count={migrations?.count ?? 0}
        />
        {migrationsLoading && !migrations ? (
          <PanelMessage>{t("scale.loading")}</PanelMessage>
        ) : migrationsError ? (
          <PanelMessage>
            <ScaleErrorAlert error={migrationsError} t={t} />
          </PanelMessage>
        ) : !migrations?.migrations.length ? (
          <PanelMessage>{t("scale.empty")}</PanelMessage>
        ) : (
          <PanelCard>
            {migrations.migrations.map((migration, index) => (
              <div
                key={`${migration.camera_id}-${migration.attempted_at ?? index}`}
                className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-1 py-2 text-sm last:border-b-0"
              >
                <span className="font-medium">{migration.camera_id}</span>
                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <span className="text-muted-foreground">
                    {migration.from_node_id || "-"} →{" "}
                    {migration.to_node_id || "-"}
                  </span>
                  <StatusChip tone={migrationOutcomeTone(migration.outcome)}>
                    {localizeMigrationOutcome(migration.outcome, t)}
                  </StatusChip>
                  <span className="text-muted-foreground">
                    {formatTimestamp(migration.attempted_at, i18n.language)}
                  </span>
                </div>
              </div>
            ))}
          </PanelCard>
        )}
      </div>
      <Dialog
        open={reassignOpen}
        onOpenChange={(next) => {
          if (!next) {
            closeReassign();
          }
        }}
      >
        <DialogContent
          onCloseAutoFocus={useDialogFocusRestore()}
          className="scrollbar-container max-h-[90dvh] overflow-y-auto sm:max-w-lg"
        >
          <DialogHeader>
            <DialogTitle>{t("scale.migrations.reassignTitle")}</DialogTitle>
            <DialogDescription>
              {t("scale.migrations.reassignDescription")}
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-3">
            <label className="grid gap-1.5 text-sm">
              <span className="font-medium">
                {t("scale.migrations.reassignTargetLabel")}
              </span>
              <Input
                id="migration-reassign-target"
                value={reassignTarget}
                disabled={reassignSaving || Boolean(reassignResult)}
                placeholder={t("scale.migrations.reassignTargetAuto")}
                onChange={(event) => setReassignTarget(event.target.value)}
              />
            </label>
            <ScaleErrorAlert error={reassignError} t={t} />
            {reassignResult && (
              <div
                role="status"
                className="rounded-md border border-border bg-background_alt p-3 text-sm"
              >
                <div className="font-medium">
                  {t("scale.migrations.reassignSummary", {
                    count: reassignResult.reassigned ?? 0,
                  })}
                </div>
                <div className="mt-1 text-xs text-muted-foreground">
                  {t("scale.migrations.reassignUnresolved", {
                    items: unresolved.length
                      ? unresolved.join(", ")
                      : t("scale.management.none"),
                  })}
                </div>
              </div>
            )}
          </div>
          <DialogFooter>
            {reassignResult ? (
              <Button type="button" onClick={closeReassign}>
                {t("scale.management.close")}
              </Button>
            ) : (
              <>
                <Button
                  type="button"
                  variant="outline"
                  disabled={reassignSaving}
                  onClick={closeReassign}
                >
                  {t("scale.management.cancel")}
                </Button>
                <Button
                  type="button"
                  disabled={reassignSaving}
                  onClick={() => void submitReassign()}
                >
                  {reassignSaving
                    ? t("scale.management.submitting")
                    : t("scale.migrations.reassignConfirm")}
                </Button>
              </>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function IndexesPanel() {
  const { t } = useTranslation(["views/system"]);
  const [cameraFilter, setCameraFilter] = useState("");
  const [nodeFilter, setNodeFilter] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [availableFilter, setAvailableFilter] = useState("");
  const [retentionSiteFilter, setRetentionSiteFilter] = useState("");
  const [retentionCameraFilter, setRetentionCameraFilter] = useState("");
  const trimmedCamera = cameraFilter.trim();
  const trimmedNode = nodeFilter.trim();
  const mediaParams = {
    ...(trimmedCamera ? { camera_id: trimmedCamera } : {}),
    ...(trimmedNode ? { node_id: trimmedNode } : {}),
    ...(kindFilter ? { kind: kindFilter } : {}),
    ...(availableFilter ? { available: availableFilter === "available" } : {}),
  };
  const {
    data: media,
    error: mediaError,
    isLoading: mediaLoading,
    mutate: mutateMedia,
  } = useSWR<MediaIndexResponse>(
    ["media/index", mediaParams],
    () => fetchMediaIndex(mediaParams),
    { revalidateOnFocus: false },
  );
  const retentionParams = {
    ...(retentionSiteFilter.trim()
      ? { site_id: retentionSiteFilter.trim() }
      : {}),
    ...(retentionCameraFilter.trim()
      ? { camera_id: retentionCameraFilter.trim() }
      : {}),
  };
  const {
    data: retention,
    error: retentionError,
    isLoading: retentionLoading,
    mutate: mutateRetention,
  } = useSWR<RetentionPoliciesResponse>(
    ["retention/policies", retentionParams],
    () => fetchRetentionPolicies(retentionParams),
    { revalidateOnFocus: false },
  );
  const {
    data: semantic,
    error: semanticError,
    isLoading: semanticLoading,
    mutate: mutateSemantic,
  } = useSWR<SemanticIndexStatusResponse>("semantic/index/status", {
    revalidateOnFocus: false,
  });
  const semanticStatus = semantic?.status;
  const refreshAll = () => {
    void mutateMedia();
    void mutateRetention();
    void mutateSemantic();
  };

  return (
    <div>
      <PanelHeader title={t("scale.sections.indexes")}>
        <RefreshButton onClick={refreshAll} />
      </PanelHeader>
      <div className="mb-4">
        <PanelHeader title={t("scale.indexes.retentionTitle")} />
        <div className="mb-2 flex flex-wrap items-end gap-2">
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.site")}</span>
            <Input
              id="retention-filter-site"
              className="h-8 w-32"
              value={retentionSiteFilter}
              onChange={(event) => setRetentionSiteFilter(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.camera")}</span>
            <Input
              id="retention-filter-camera"
              className="h-8 w-32"
              value={retentionCameraFilter}
              onChange={(event) => setRetentionCameraFilter(event.target.value)}
            />
          </label>
        </div>
        {retentionLoading && !retention ? (
          <PanelMessage>{t("scale.loading")}</PanelMessage>
        ) : retentionError ? (
          isScaleNotFound(retentionError) ? (
            <PanelMessage>{t("scale.errors.notFound")}</PanelMessage>
          ) : (
            <PanelMessage>
              <ScaleErrorAlert error={retentionError} t={t} />
            </PanelMessage>
          )
        ) : !retention?.cameras?.length ? (
          <PanelMessage>{t("scale.indexes.retentionEmpty")}</PanelMessage>
        ) : (
          <PanelCard>
            <div className="grid gap-1 border-b border-border px-1 pb-2 text-sm sm:grid-cols-3">
              <div>
                <span className="text-muted-foreground">
                  {t("scale.indexes.retentionTemplate")}:{" "}
                </span>
                {retention.template || "-"}
              </div>
              <div>
                <span className="text-muted-foreground">
                  {t("scale.indexes.retentionDefaultDays")}:{" "}
                </span>
                {retention.default_retention_days ?? "-"}
              </div>
              <div>
                <span className="text-muted-foreground">
                  {t("scale.indexes.retentionCategories")}:{" "}
                </span>
                {(retention.categories ?? []).join(", ") || "-"}
              </div>
            </div>
            {retention.cameras.map((camera) => (
              <div
                key={camera.camera_id}
                className="border-b border-border px-1 py-2 text-sm last:border-b-0"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-medium">
                    {camera.camera_id}{" "}
                    <span className="text-xs text-muted-foreground">
                      ({camera.site_id || "-"})
                    </span>
                  </span>
                  <div className="text-xs text-muted-foreground">
                    {t("scale.indexes.retentionDays")}:{" "}
                    {camera.retention_days ?? "-"} |{" "}
                    {t("scale.indexes.retentionSource")}:{" "}
                    {camera.retention_source || "-"}
                  </div>
                </div>
                <div className="mt-1 text-xs text-muted-foreground">
                  {t("scale.indexes.retentionAssets")}:{" "}
                  {Object.entries(camera.assets ?? {})
                    .map(
                      ([asset, policy]) =>
                        `${asset}=${policy.days} (${policy.source})`,
                    )
                    .join(", ") || "-"}
                </div>
                <div className="mt-1 text-xs text-muted-foreground">
                  {t("scale.indexes.retentionMediaDifference")}:{" "}
                  {camera.media_metadata_difference ?? "-"}
                </div>
                <div className="mt-1 text-xs text-muted-foreground">
                  {t("scale.indexes.retentionMediaHint")}:{" "}
                  {camera.media_metadata_retention_hint || "-"}
                </div>
              </div>
            ))}
          </PanelCard>
        )}
      </div>
      <div className="mb-3">
        <PanelHeader title={t("scale.indexes.semanticTitle")} />
        {semanticLoading && !semantic ? (
          <PanelMessage>{t("scale.loading")}</PanelMessage>
        ) : semanticError ? (
          <PanelMessage>
            <ScaleErrorAlert error={semanticError} t={t} />
          </PanelMessage>
        ) : (
          <PanelCard>
            <div className="grid gap-2 text-sm sm:grid-cols-2">
              <DetailItem label={t("scale.indexes.state")}>
                {semantic?.enabled
                  ? localizeSemanticState(semanticStatus?.state, t)
                  : t("scale.indexes.disabled")}
              </DetailItem>
              <DetailItem label={t("scale.indexes.enabledCameras")}>
                {(semantic?.enabled_cameras ?? []).join(", ") || "-"}
              </DetailItem>
              <DetailItem label={t("scale.indexes.incomplete")}>
                {semanticStatus?.incomplete
                  ? t("scale.values.yes")
                  : t("scale.values.no")}
              </DetailItem>
              <DetailItem label={t("scale.indexes.backfill")}>
                {`${semanticStatus?.backfill_completed ?? 0} / ${semanticStatus?.backfill_total ?? 0}`}
              </DetailItem>
              <DetailItem label={t("scale.indexes.progress")}>
                {semanticStatus?.backfill_progress !== undefined
                  ? `${Math.round((semanticStatus.backfill_progress ?? 0) * 100)}%`
                  : "-"}
              </DetailItem>
              <DetailItem label={t("scale.indexes.lag")}>
                {t("scale.indexes.lagValue", {
                  seconds: semanticStatus?.lag_seconds ?? "-",
                })}
              </DetailItem>
              {(semanticStatus?.degraded_reason || semanticStatus?.warning) && (
                <div className="text-xs text-amber-600 dark:text-amber-400 sm:col-span-2">
                  {semanticStatus?.degraded_reason || semanticStatus?.warning}
                </div>
              )}
            </div>
          </PanelCard>
        )}
      </div>
      <div>
        <PanelHeader title={t("scale.indexes.mediaTitle")} />
        <div className="mb-2 flex flex-wrap items-end gap-2">
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.camera")}</span>
            <Input
              id="media-filter-camera"
              className="h-8 w-32"
              value={cameraFilter}
              onChange={(event) => setCameraFilter(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.node")}</span>
            <Input
              id="media-filter-node"
              className="h-8 w-32"
              value={nodeFilter}
              onChange={(event) => setNodeFilter(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.kind")}</span>
            <select
              id="media-filter-kind"
              className="h-8 rounded-md border border-input bg-background px-2 text-sm"
              value={kindFilter}
              onChange={(event) => setKindFilter(event.target.value)}
            >
              <option value="">{t("scale.indexes.kindOptions.all")}</option>
              <option value="event_clip">
                {t("scale.indexes.kindOptions.event_clip")}
              </option>
              <option value="recording">
                {t("scale.indexes.kindOptions.recording")}
              </option>
              <option value="thumbnail">
                {t("scale.indexes.kindOptions.thumbnail")}
              </option>
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span>{t("scale.filters.available")}</span>
            <select
              id="media-filter-available"
              className="h-8 rounded-md border border-input bg-background px-2 text-sm"
              value={availableFilter}
              onChange={(event) => setAvailableFilter(event.target.value)}
            >
              <option value="">
                {t("scale.indexes.availableOptions.all")}
              </option>
              <option value="available">
                {t("scale.indexes.availableOptions.available")}
              </option>
              <option value="unavailable">
                {t("scale.indexes.availableOptions.unavailable")}
              </option>
            </select>
          </label>
        </div>
        {mediaLoading && !media ? (
          <PanelMessage>{t("scale.loading")}</PanelMessage>
        ) : mediaError ? (
          <PanelMessage>
            <ScaleErrorAlert error={mediaError} t={t} />
          </PanelMessage>
        ) : !media?.locations.length ? (
          <PanelMessage>{t("scale.empty")}</PanelMessage>
        ) : (
          <PanelCard>
            {media.locations.map((location) => (
              <div
                key={location.media_id}
                className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-1 py-2 text-sm last:border-b-0"
              >
                <div className="min-w-0">
                  <div className="truncate font-medium">
                    {location.media_id}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {location.camera_id || "-"} / {location.node_id || "-"} /{" "}
                    {location.kind || "-"}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <StatusChip tone={location.available ? "success" : "danger"}>
                    {location.available
                      ? t("scale.migrations.available")
                      : t("scale.migrations.unavailable")}
                  </StatusChip>
                  {location.expired && (
                    <StatusChip tone="warning">
                      {t("scale.indexes.expired")}
                    </StatusChip>
                  )}
                </div>
              </div>
            ))}
            {media.retention_hint && (
              <div className="px-1 py-2 text-xs text-muted-foreground">
                {media.retention_hint}
              </div>
            )}
          </PanelCard>
        )}
      </div>
    </div>
  );
}

export default function ScaleManagementMetrics({
  isActive = true,
}: {
  isActive?: boolean;
}) {
  const { t } = useTranslation(["views/system"]);
  const isAdmin = useIsAdmin();
  const [section, setSection] = useState<ScaleSection>("sites");
  const visibleSections = sections.filter(
    (item) => item !== "placement" || isAdmin,
  );

  return (
    <div className="scrollbar-container mt-4 flex size-full flex-col gap-3 overflow-y-auto">
      <ToggleGroup
        type="single"
        size="sm"
        value={section}
        onValueChange={(value) => {
          if (value) {
            setSection(value as ScaleSection);
          }
        }}
        className="sticky top-0 z-10 w-full shrink-0 justify-start overflow-x-auto bg-background *:rounded-md"
        aria-label={t("scale.title")}
      >
        {visibleSections.map((item) => (
          <ToggleGroupItem
            key={item}
            value={item}
            className="flex shrink-0 items-center gap-1.5 px-3 py-2"
          >
            {sectionIcons[item]}
            <span>{t("scale.sections." + item)}</span>
          </ToggleGroupItem>
        ))}
      </ToggleGroup>
      <div
        className={cn(
          "flex shrink-0 flex-col gap-3",
          !isActive && "opacity-70",
        )}
      >
        {section === "sites" && <SitesPanel />}
        {section === "nodes" && <NodesPanel />}
        {section === "placement" && isAdmin && <PlacementPanel />}
        {section === "capacity" && <CapacityPanel />}
        {section === "migrations" && <MigrationsPanel />}
        {section === "indexes" && <IndexesPanel />}
      </div>
    </div>
  );
}
