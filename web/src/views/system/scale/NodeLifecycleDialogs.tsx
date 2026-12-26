import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import { toast } from "sonner";
import {
  ScaleApiError,
  cancelNodeDrain,
  cordonNode,
  deleteNode,
  fetchDesiredState,
  fetchDesiredStateStatus,
  fetchNodeDrain,
  registerNode,
  startNodeDrain,
  uncordonNode,
  updateNodeCapabilities,
  type DesiredStateFetchResult,
  type DesiredStateStatus,
  type DrainStatus,
  type NodeStatus,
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
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  buildNodeCapabilitiesPayload,
  buildNodeRegistrationPayload,
  emptyNodeRegistrationForm,
  nodeCapabilitiesFormFromCapabilities,
  validateNodeCapabilitiesForm,
  validateNodeRegistrationForm,
  type NodeCapabilitiesFormState,
  type NodeRegistrationFormState,
} from "./forms";
import {
  FormField,
  ScaleErrorAlert,
  TagField,
  backendFieldErrors,
  fieldError,
  useDialogFocusRestore,
  type ScaleTranslateFn,
} from "./shared";

const AUTO_TARGET_VALUE = "__auto__";

function formatTime(
  value: number | null | undefined,
  language: string,
): string {
  if (typeof value !== "number") {
    return "-";
  }
  return new Date(value * 1000).toLocaleString(language || undefined);
}

function localizeConvergenceState(
  state: string | undefined,
  t: ScaleTranslateFn,
): string {
  switch (state) {
    case "pending":
      return t("scale.management.desiredState.states.pending", {
        ns: "views/system",
      });
    case "applying":
      return t("scale.management.desiredState.states.applying", {
        ns: "views/system",
      });
    case "converged":
      return t("scale.management.desiredState.states.converged", {
        ns: "views/system",
      });
    case "apply_failed":
      return t("scale.management.desiredState.states.applyFailed", {
        ns: "views/system",
      });
    case "config_rejected":
      return t("scale.management.desiredState.states.configRejected", {
        ns: "views/system",
      });
    case "disconnected":
      return t("scale.management.desiredState.states.disconnected", {
        ns: "views/system",
      });
    case "node_lost":
      return t("scale.management.desiredState.states.nodeLost", {
        ns: "views/system",
      });
    default:
      return state || "-";
  }
}

type NodeRegisterDialogProps = {
  sites: SiteRow[];
  onClose: () => void;
  onRegistered: () => void | Promise<void>;
};

export function NodeRegisterDialog({
  sites,
  onClose,
  onRegistered,
}: NodeRegisterDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const [form, setForm] = useState<NodeRegistrationFormState>(() =>
    emptyNodeRegistrationForm(),
  );
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [requestError, setRequestError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);

  const updateForm = (
    updater: (current: NodeRegistrationFormState) => NodeRegistrationFormState,
  ) => setForm((current) => updater(current));

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) {
      return;
    }
    const nextErrors = validateNodeRegistrationForm(form);
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) {
      return;
    }
    setSaving(true);
    setRequestError(null);
    try {
      const payload = buildNodeRegistrationPayload(form);
      await registerNode(payload);
      toast.success(
        t("scale.management.register.success", {
          ns: "views/system",
          nodeId: payload.node_id,
        }),
      );
      await onRegistered();
      onClose();
    } catch (error) {
      const scaleError = ScaleApiError.from(error);
      setRequestError(scaleError);
      if (scaleError.fieldErrors.length > 0 || scaleError.fieldPath) {
        setErrors((current) => ({
          ...current,
          ...backendFieldErrors(scaleError),
        }));
      }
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
        onCloseAutoFocus={onCloseAutoFocus}
        className="scrollbar-container max-h-[90dvh] overflow-y-auto sm:max-w-2xl"
      >
        <DialogHeader>
          <DialogTitle>
            {t("scale.management.register.title", { ns: "views/system" })}
          </DialogTitle>
          <DialogDescription>
            {t("scale.management.register.description", {
              ns: "views/system",
            })}
          </DialogDescription>
        </DialogHeader>
        <form className="grid gap-4" onSubmit={handleSubmit}>
          <div className="grid gap-3 sm:grid-cols-3">
            <FormField
              id="register-node-id"
              label={t("scale.management.register.fields.nodeId", {
                ns: "views/system",
              })}
              error={fieldError(errors, "node_id")}
              t={t}
            >
              <Input
                id="register-node-id"
                value={form.nodeId}
                disabled={saving}
                onChange={(event) =>
                  updateForm((current) => ({
                    ...current,
                    nodeId: event.target.value,
                  }))
                }
                aria-invalid={Boolean(fieldError(errors, "node_id"))}
              />
            </FormField>
            <FormField
              id="register-site-id"
              label={t("scale.management.register.fields.site", {
                ns: "views/system",
              })}
              error={fieldError(errors, "site_id")}
              t={t}
            >
              <Input
                id="register-site-id"
                list="register-site-options"
                value={form.siteId}
                disabled={saving}
                onChange={(event) =>
                  updateForm((current) => ({
                    ...current,
                    siteId: event.target.value,
                  }))
                }
              />
              <datalist id="register-site-options">
                {sites
                  .filter((site) => site.configured !== false)
                  .map((site) => (
                    <option key={site.site_id} value={site.site_id} />
                  ))}
              </datalist>
            </FormField>
            <FormField
              id="register-version"
              label={t("scale.management.register.fields.version", {
                ns: "views/system",
              })}
              error={fieldError(errors, "version")}
              t={t}
            >
              <Input
                id="register-version"
                value={form.version}
                disabled={saving}
                onChange={(event) =>
                  updateForm((current) => ({
                    ...current,
                    version: event.target.value,
                  }))
                }
              />
            </FormField>
          </div>

          <div className="grid gap-3 rounded-lg bg-background_alt p-3">
            <div className="text-sm font-medium">
              {t("scale.management.register.fields.capabilities", {
                ns: "views/system",
              })}
            </div>
            <div className="flex flex-wrap gap-4">
              <label className="flex items-center gap-2 text-sm">
                <Checkbox
                  id="register-gpu"
                  checked={form.gpu}
                  disabled={saving}
                  onCheckedChange={(checked) =>
                    updateForm((current) => ({
                      ...current,
                      gpu: checked === true,
                    }))
                  }
                />
                {t("scale.management.register.fields.gpu", {
                  ns: "views/system",
                })}
              </label>
              <label className="flex items-center gap-2 text-sm">
                <Checkbox
                  id="register-npu"
                  checked={form.npu}
                  disabled={saving}
                  onCheckedChange={(checked) =>
                    updateForm((current) => ({
                      ...current,
                      npu: checked === true,
                    }))
                  }
                />
                {t("scale.management.register.fields.npu", {
                  ns: "views/system",
                })}
              </label>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <TagField
                id="register-embedding-models"
                label={t("scale.management.register.fields.embeddingModels", {
                  ns: "views/system",
                })}
                placeholder={t(
                  "scale.management.register.fields.embeddingModelsPlaceholder",
                  { ns: "views/system" },
                )}
                addLabel={t("scale.management.register.fields.addLabel", {
                  ns: "views/system",
                })}
                removeLabel={(label) =>
                  t("scale.management.register.fields.removeLabel", {
                    ns: "views/system",
                    label,
                  })
                }
                tags={form.embeddingModels}
                onChange={(tags) =>
                  updateForm((current) => ({
                    ...current,
                    embeddingModels: tags,
                  }))
                }
                error={fieldError(errors, "capabilities.embedding_models")}
                t={t}
              />
              <TagField
                id="register-features"
                label={t("scale.management.register.fields.features", {
                  ns: "views/system",
                })}
                placeholder={t(
                  "scale.management.register.fields.featuresPlaceholder",
                  { ns: "views/system" },
                )}
                addLabel={t("scale.management.register.fields.addLabel", {
                  ns: "views/system",
                })}
                removeLabel={(label) =>
                  t("scale.management.register.fields.removeLabel", {
                    ns: "views/system",
                    label,
                  })
                }
                tags={form.features}
                onChange={(tags) =>
                  updateForm((current) => ({ ...current, features: tags }))
                }
                error={fieldError(errors, "capabilities.features")}
                t={t}
              />
            </div>
            <div className="grid gap-3 sm:grid-cols-3">
              {(
                [
                  ["streamCapacity", "stream_capacity", "streamCapacity"],
                  ["cpuCores", "cpu_cores", "cpuCores"],
                  ["memoryBytes", "memory_bytes", "memoryBytes"],
                  ["diskBytes", "disk_bytes", "diskBytes"],
                  ["networkMbps", "network_mbps", "networkMbps"],
                ] as const
              ).map(([key, pathKey, labelKey]) => (
                <FormField
                  key={key}
                  id={`register-${pathKey}`}
                  label={t(`scale.management.register.fields.${labelKey}`, {
                    ns: "views/system",
                  })}
                  error={fieldError(errors, `capabilities.${pathKey}`)}
                  t={t}
                >
                  <Input
                    id={`register-${pathKey}`}
                    type="number"
                    min={0}
                    step="any"
                    value={form[key]}
                    disabled={saving}
                    onChange={(event) =>
                      updateForm((current) => ({
                        ...current,
                        [key]: event.target.value,
                      }))
                    }
                  />
                </FormField>
              ))}
            </div>
            <p className="text-xs text-muted-foreground">
              {t("scale.management.register.noneHint", {
                ns: "views/system",
              })}
            </p>
          </div>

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
            <Button type="submit" disabled={saving}>
              {saving
                ? t("scale.management.submitting", { ns: "views/system" })
                : t("scale.management.register.submit", {
                    ns: "views/system",
                  })}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

type NodeActionConfirmDialogProps = {
  nodeId: string;
  action: "cordon" | "uncordon";
  onClose: () => void;
  onDone: () => void | Promise<void>;
};

export function NodeActionConfirmDialog({
  nodeId,
  action,
  onClose,
  onDone,
}: NodeActionConfirmDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const handleConfirm = async () => {
    if (saving) {
      return;
    }
    setSaving(true);
    setError(null);
    try {
      if (action === "cordon") {
        await cordonNode(nodeId);
        toast.success(
          t("scale.management.lifecycle.cordonSuccess", {
            ns: "views/system",
            nodeId,
          }),
        );
      } else {
        await uncordonNode(nodeId);
        toast.success(
          t("scale.management.lifecycle.uncordonSuccess", {
            ns: "views/system",
            nodeId,
          }),
        );
      }
      await onDone();
      onClose();
    } catch (caught) {
      setError(ScaleApiError.from(caught));
      setSaving(false);
    }
  };

  const titleKey =
    action === "cordon"
      ? "scale.management.lifecycle.cordonTitle"
      : "scale.management.lifecycle.uncordonTitle";
  const descriptionKey =
    action === "cordon"
      ? "scale.management.lifecycle.cordonDescription"
      : "scale.management.lifecycle.uncordonDescription";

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
            {t(titleKey, { ns: "views/system", nodeId })}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {t(descriptionKey, { ns: "views/system" })}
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
            onClick={() => void handleConfirm()}
          >
            {saving
              ? t("scale.management.submitting", { ns: "views/system" })
              : action === "cordon"
                ? t("scale.management.lifecycle.cordon", {
                    ns: "views/system",
                  })
                : t("scale.management.lifecycle.uncordon", {
                    ns: "views/system",
                  })}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

type NodeDeleteDialogProps = {
  nodeId: string;
  onClose: () => void;
  onDeleted: () => void | Promise<void>;
};

export function NodeDeleteDialog({
  nodeId,
  onClose,
  onDeleted,
}: NodeDeleteDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const handleDelete = async () => {
    if (saving) {
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await deleteNode(nodeId);
      toast.success(
        t("scale.management.nodeDelete.success", {
          ns: "views/system",
          nodeId,
        }),
      );
      await onDeleted();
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
            {t("scale.management.nodeDelete.title", {
              ns: "views/system",
              nodeId,
            })}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {t("scale.management.nodeDelete.description", {
              ns: "views/system",
            })}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <p className="rounded-md bg-background_alt p-2.5 text-sm text-muted-foreground">
          {t("scale.management.nodeDelete.hint", {
            ns: "views/system",
          })}
        </p>
        <ScaleErrorAlert error={error} t={t} />
        <AlertDialogFooter>
          <AlertDialogCancel disabled={saving}>
            {t("scale.management.cancel", { ns: "views/system" })}
          </AlertDialogCancel>
          <Button
            type="button"
            variant="destructive"
            disabled={saving}
            onClick={() => void handleDelete()}
          >
            {saving
              ? t("scale.management.deleting", { ns: "views/system" })
              : t("scale.management.nodeDelete.deleteButton", {
                  ns: "views/system",
                })}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

type NodeDrainCancelDialogProps = {
  nodeId: string;
  onClose: () => void;
  onCancelled: () => void | Promise<void>;
};

export function NodeDrainCancelDialog({
  nodeId,
  onClose,
  onCancelled,
}: NodeDrainCancelDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const handleCancel = async () => {
    if (saving) {
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await cancelNodeDrain(nodeId);
      toast.success(
        t("scale.management.drain.cancelSuccess", {
          ns: "views/system",
          nodeId,
        }),
      );
      await onCancelled();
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
            {t("scale.management.drain.cancelTitle", {
              ns: "views/system",
              nodeId,
            })}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {t("scale.management.drain.cancelDescription", {
              ns: "views/system",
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
            variant="destructive"
            disabled={saving}
            onClick={() => void handleCancel()}
          >
            {saving
              ? t("scale.management.submitting", { ns: "views/system" })
              : t("scale.management.drain.cancelButton", {
                  ns: "views/system",
                })}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

type NodeDrainDialogProps = {
  node: NodeStatus;
  nodes: NodeStatus[];
  startInProgressMode: boolean;
  onClose: () => void;
  onChanged: () => void | Promise<void>;
  onCompleted: () => void | Promise<void>;
};

export function NodeDrainDialog({
  node,
  nodes,
  startInProgressMode,
  onClose,
  onChanged,
  onCompleted,
}: NodeDrainDialogProps) {
  const { t, i18n } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const drainSessionId = useId();
  const [progressMode, setProgressMode] = useState(startInProgressMode);
  const [polling, setPolling] = useState(startInProgressMode);
  const [targetNodeId, setTargetNodeId] = useState("");
  const [startedStatus, setStartedStatus] = useState<DrainStatus | null>(null);
  const [starting, setStarting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [requestError, setRequestError] = useState<unknown>(null);
  const wasDrainingRef = useRef(startInProgressMode);
  const completionNotifiedRef = useRef(false);

  const {
    data: liveStatus,
    error: progressError,
    isValidating,
    mutate: refreshProgress,
  } = useSWR<DrainStatus>(
    progressMode ? ["node-drain", node.node_id, drainSessionId] : null,
    () => fetchNodeDrain(node.node_id),
    {
      revalidateOnFocus: false,
      refreshInterval: polling ? 1000 : 0,
    },
  );

  const status = liveStatus ?? startedStatus;

  useEffect(() => {
    if (!progressMode || !liveStatus) {
      return;
    }
    if (liveStatus.draining) {
      wasDrainingRef.current = true;
    }
    const finished =
      liveStatus.completed || (wasDrainingRef.current && !liveStatus.draining);
    if (finished && !completionNotifiedRef.current) {
      completionNotifiedRef.current = true;
      setPolling(false);
      toast.success(
        t("scale.management.drain.completedNotice", {
          ns: "views/system",
        }),
      );
      void onCompleted();
    }
  }, [liveStatus, onCompleted, progressMode, t]);

  const handleStart = async (event: React.FormEvent) => {
    event.preventDefault();
    if (starting) {
      return;
    }
    setStarting(true);
    setRequestError(null);
    try {
      const result = await startNodeDrain(
        node.node_id,
        targetNodeId || undefined,
      );
      setStartedStatus(result);
      setProgressMode(true);
      setPolling(result.draining && !result.completed);
      wasDrainingRef.current = result.draining;
      toast.success(
        t("scale.management.drain.startSuccess", {
          ns: "views/system",
          nodeId: node.node_id,
        }),
      );
    } catch (caught) {
      setRequestError(ScaleApiError.from(caught));
      setStarting(false);
    }
  };

  const handleCancelDrain = async () => {
    if (cancelling) {
      return;
    }
    setCancelling(true);
    setRequestError(null);
    try {
      await cancelNodeDrain(node.node_id);
      toast.success(
        t("scale.management.drain.cancelSuccess", {
          ns: "views/system",
          nodeId: node.node_id,
        }),
      );
      await onChanged();
      onClose();
    } catch (caught) {
      setRequestError(ScaleApiError.from(caught));
      setCancelling(false);
    }
  };

  const otherNodes = useMemo(
    () => nodes.filter((item) => item.node_id !== node.node_id),
    [node.node_id, nodes],
  );

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next && !starting && !cancelling) {
          onClose();
        }
      }}
    >
      <DialogContent
        onCloseAutoFocus={onCloseAutoFocus}
        className="scrollbar-container max-h-[90dvh] overflow-y-auto sm:max-w-xl"
      >
        <DialogHeader>
          <DialogTitle>
            {progressMode
              ? t("scale.management.drain.progressTitle", {
                  ns: "views/system",
                  nodeId: node.node_id,
                })
              : t("scale.management.drain.title", {
                  ns: "views/system",
                  nodeId: node.node_id,
                })}
          </DialogTitle>
          <DialogDescription>
            {progressMode
              ? t("scale.management.drain.progressDescription", {
                  ns: "views/system",
                })
              : t("scale.management.drain.description", {
                  ns: "views/system",
                })}
          </DialogDescription>
        </DialogHeader>

        {!progressMode ? (
          <form className="grid gap-4" onSubmit={handleStart}>
            <div className="rounded-lg bg-background_alt p-3 text-sm text-muted-foreground">
              {t("scale.management.lifecycle.cordonDescription", {
                ns: "views/system",
              })}
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="drain-target-node">
                {t("scale.management.drain.targetLabel", {
                  ns: "views/system",
                })}
              </Label>
              <Select
                value={targetNodeId || AUTO_TARGET_VALUE}
                onValueChange={(value) =>
                  setTargetNodeId(value === AUTO_TARGET_VALUE ? "" : value)
                }
                disabled={starting}
              >
                <SelectTrigger id="drain-target-node">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={AUTO_TARGET_VALUE}>
                    {t("scale.management.drain.targetAuto", {
                      ns: "views/system",
                    })}
                  </SelectItem>
                  {otherNodes.map((item) => (
                    <SelectItem key={item.node_id} value={item.node_id}>
                      {item.node_id}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <ScaleErrorAlert error={requestError} t={t} />
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={starting}
                onClick={onClose}
              >
                {t("scale.management.cancel", { ns: "views/system" })}
              </Button>
              <Button type="submit" disabled={starting}>
                {starting
                  ? t("scale.management.submitting", { ns: "views/system" })
                  : t("scale.management.drain.confirm", {
                      ns: "views/system",
                    })}
              </Button>
            </DialogFooter>
          </form>
        ) : (
          <div className="grid gap-4">
            {progressError && (
              <ScaleErrorAlert
                error={progressError}
                t={t}
                onReload={() => void refreshProgress()}
              />
            )}
            {!status && !progressError ? (
              <p className="text-sm text-muted-foreground">
                {t("scale.management.drain.loading", {
                  ns: "views/system",
                })}
              </p>
            ) : status ? (
              <>
                <div className="grid grid-cols-2 gap-3 rounded-lg bg-background_alt p-3 text-sm">
                  <div className="flex flex-col gap-0.5">
                    <span className="text-xs text-muted-foreground">
                      {t("scale.management.drain.fields.draining", {
                        ns: "views/system",
                      })}
                    </span>
                    <span>
                      {status.draining
                        ? t("scale.values.yes", { ns: "views/system" })
                        : t("scale.values.no", { ns: "views/system" })}
                    </span>
                  </div>
                  <div className="flex flex-col gap-0.5">
                    <span className="text-xs text-muted-foreground">
                      {t("scale.management.drain.fields.completed", {
                        ns: "views/system",
                      })}
                    </span>
                    <span>
                      {status.completed
                        ? t("scale.values.yes", { ns: "views/system" })
                        : t("scale.values.no", { ns: "views/system" })}
                    </span>
                  </div>
                  <div className="flex flex-col gap-0.5">
                    <span className="text-xs text-muted-foreground">
                      {t("scale.management.drain.fields.remainingCameras", {
                        ns: "views/system",
                      })}
                    </span>
                    <span className="break-words">
                      {status.remaining_cameras.join(", ") || "-"}
                    </span>
                  </div>
                  <div className="flex flex-col gap-0.5">
                    <span className="text-xs text-muted-foreground">
                      {t("scale.management.drain.fields.unmigratedCameras", {
                        ns: "views/system",
                      })}
                    </span>
                    <span className="break-words">
                      {status.unmigrated_cameras.join(", ") || "-"}
                    </span>
                  </div>
                  <div className="flex flex-col gap-0.5">
                    <span className="text-xs text-muted-foreground">
                      {t("scale.management.drain.fields.migratedCameras", {
                        ns: "views/system",
                      })}
                    </span>
                    <span className="break-words">
                      {status.migrated_cameras.join(", ") || "-"}
                    </span>
                  </div>
                  <div className="flex flex-col gap-0.5">
                    <span className="text-xs text-muted-foreground">
                      {t("scale.management.drain.fields.inProgressSegments", {
                        ns: "views/system",
                      })}
                    </span>
                    <span className="break-words">
                      {status.in_progress_segments.join(", ") || "-"}
                    </span>
                  </div>
                  <div className="flex flex-col gap-0.5">
                    <span className="text-xs text-muted-foreground">
                      {t("scale.management.drain.fields.lastAttemptAt", {
                        ns: "views/system",
                      })}
                    </span>
                    <span>
                      {formatTime(status.last_attempt_at, i18n.language)}
                    </span>
                  </div>
                  <div className="flex flex-col gap-0.5">
                    <span className="text-xs text-muted-foreground">
                      {t("scale.management.drain.fields.completedAt", {
                        ns: "views/system",
                      })}
                    </span>
                    <span>
                      {formatTime(status.completed_at, i18n.language)}
                    </span>
                  </div>
                </div>
                <div className="grid gap-1 text-sm">
                  <div className="text-xs text-muted-foreground">
                    {t("scale.management.drain.fields.failureReasons", {
                      ns: "views/system",
                    })}
                  </div>
                  {Object.keys(status.failure_reasons ?? {}).length > 0 ? (
                    <ul className="list-disc pl-5 text-destructive">
                      {Object.entries(status.failure_reasons).map(
                        ([camera, reason]) => (
                          <li key={camera} className="break-words">
                            <span className="font-medium">{camera}:</span>{" "}
                            {reason}
                          </li>
                        ),
                      )}
                    </ul>
                  ) : (
                    <span>-</span>
                  )}
                </div>
              </>
            ) : null}
            <ScaleErrorAlert error={requestError} t={t} />
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={!status || cancelling}
                onClick={() => {
                  setPolling(false);
                  onClose();
                }}
              >
                {t("scale.management.close", { ns: "views/system" })}
              </Button>
              {status?.draining && (
                <Button
                  type="button"
                  variant="destructive"
                  disabled={cancelling}
                  onClick={() => void handleCancelDrain()}
                >
                  {cancelling
                    ? t("scale.management.submitting", {
                        ns: "views/system",
                      })
                    : t("scale.management.drain.cancelButton", {
                        ns: "views/system",
                      })}
                </Button>
              )}
              <Button
                type="button"
                disabled={isValidating}
                onClick={() => void refreshProgress()}
              >
                {t("scale.management.drain.refresh", {
                  ns: "views/system",
                })}
              </Button>
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

type DesiredStateDialogProps = {
  nodeId: string;
  onClose: () => void;
};

export function DesiredStateDialog({
  nodeId,
  onClose,
}: DesiredStateDialogProps) {
  const { t, i18n } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const [status, setStatus] = useState<DesiredStateStatus | null>(null);
  const [desired, setDesired] = useState<DesiredStateFetchResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [notModified, setNotModified] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(
    async (ifNoneMatch?: string | null) => {
      setRefreshing(true);
      try {
        const [nextStatus, nextDesired] = await Promise.all([
          fetchDesiredStateStatus(nodeId),
          fetchDesiredState(nodeId, ifNoneMatch),
        ]);
        setStatus(nextStatus);
        if (nextDesired.notModified) {
          setNotModified(true);
          setDesired((current) =>
            current
              ? {
                  ...current,
                  notModified: true,
                  etag: nextDesired.etag ?? current.etag,
                  configVersion:
                    nextDesired.configVersion ?? current.configVersion,
                  desiredVersion:
                    nextDesired.desiredVersion ?? current.desiredVersion,
                }
              : nextDesired,
          );
        } else {
          setNotModified(false);
          setDesired(nextDesired);
        }
        setError(null);
      } catch (caught) {
        setError(ScaleApiError.from(caught));
        setNotModified(false);
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [nodeId],
  );

  useEffect(() => {
    void load(null);
  }, [load]);

  const handleRefresh = () => {
    const etag = status?.etag ?? desired?.etag ?? null;
    void load(etag);
  };

  const notConfigured = error instanceof ScaleApiError && error.status === 404;
  const convergenceState = status?.convergence_state ?? status?.state;
  const conditionRows = status?.conditions ?? [];
  const pendingChanges = status?.pending_changes ?? [];
  const desiredPayload =
    desired?.payload && Object.keys(desired.payload).length > 0
      ? desired.payload
      : null;

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) {
          onClose();
        }
      }}
    >
      <DialogContent
        onCloseAutoFocus={onCloseAutoFocus}
        className="scrollbar-container max-h-[90dvh] overflow-y-auto sm:max-w-2xl"
      >
        <DialogHeader>
          <DialogTitle>
            {t("scale.management.desiredState.title", {
              ns: "views/system",
              nodeId,
            })}
          </DialogTitle>
          <DialogDescription>
            {t("scale.management.desiredState.description", {
              ns: "views/system",
            })}
          </DialogDescription>
        </DialogHeader>

        {loading && !status && !error ? (
          <p className="text-sm text-muted-foreground">
            {t("scale.management.desiredState.loading", {
              ns: "views/system",
            })}
          </p>
        ) : notConfigured ? (
          <Alert variant="warning">
            <AlertTitle>
              {t("scale.management.desiredState.notConfiguredTitle", {
                ns: "views/system",
              })}
            </AlertTitle>
            <AlertDescription>
              {t("scale.management.desiredState.notConfigured", {
                ns: "views/system",
              })}
            </AlertDescription>
          </Alert>
        ) : (
          <>
            {error && (
              <ScaleErrorAlert
                error={error}
                t={t}
                onReload={() => handleRefresh()}
              />
            )}
            {notModified && (
              <Alert variant="info">
                <AlertDescription>
                  {t("scale.management.desiredState.notModified", {
                    ns: "views/system",
                  })}
                </AlertDescription>
              </Alert>
            )}
            {status && (
              <div className="grid grid-cols-1 gap-3 rounded-lg bg-background_alt p-3 text-sm sm:grid-cols-2">
                {(
                  [
                    ["desiredVersion", String(status.desired_version ?? "-")],
                    ["appliedVersion", String(status.applied_version ?? "-")],
                    ["configVersion", String(status.config_version ?? "-")],
                    ["etag", status.etag ?? "-"],
                    [
                      "convergenceState",
                      localizeConvergenceState(convergenceState, t),
                    ],
                    [
                      "converged",
                      status.converged
                        ? t("scale.values.yes", { ns: "views/system" })
                        : t("scale.values.no", { ns: "views/system" }),
                    ],
                    [
                      "lastReportedAt",
                      formatTime(status.last_reported_at, i18n.language),
                    ],
                  ] as const
                ).map(([labelKey, value]) => (
                  <div key={labelKey} className="flex min-w-0 flex-col gap-0.5">
                    <span className="text-xs text-muted-foreground">
                      {t(`scale.management.desiredState.fields.${labelKey}`, {
                        ns: "views/system",
                      })}
                    </span>
                    <span className="break-all text-sm">{value}</span>
                  </div>
                ))}
                <div className="flex min-w-0 flex-col gap-0.5 sm:col-span-2">
                  <span className="text-xs text-muted-foreground">
                    {t("scale.management.desiredState.fields.pendingChanges", {
                      ns: "views/system",
                    })}
                  </span>
                  <span className="break-all text-sm">
                    {pendingChanges.length > 0
                      ? pendingChanges.join(", ")
                      : t("scale.management.none", { ns: "views/system" })}
                  </span>
                </div>
                <div className="flex min-w-0 flex-col gap-0.5 sm:col-span-2">
                  <span className="text-xs text-muted-foreground">
                    {t("scale.management.desiredState.fields.conditions", {
                      ns: "views/system",
                    })}
                  </span>
                  {conditionRows.length > 0 ? (
                    <ul className="grid gap-1 text-sm">
                      {conditionRows.map((condition, index) => (
                        <li
                          key={`${condition.type ?? "condition"}-${index}`}
                          className="break-words"
                        >
                          <span className="font-medium">
                            {condition.type ?? "-"}
                          </span>
                          {": "}
                          {condition.status ?? "-"}
                          {condition.reason ? ` (${condition.reason})` : ""}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <span className="text-sm">
                      {t("scale.management.none", { ns: "views/system" })}
                    </span>
                  )}
                </div>
                <div className="flex min-w-0 flex-col gap-0.5 sm:col-span-2">
                  <span className="text-xs text-muted-foreground">
                    {t("scale.management.desiredState.fields.error", {
                      ns: "views/system",
                    })}
                  </span>
                  <span
                    className={
                      status.error ? "break-words text-destructive" : "text-sm"
                    }
                  >
                    {status.error ||
                      t("scale.management.none", { ns: "views/system" })}
                  </span>
                </div>
                {desiredPayload && (
                  <details className="sm:col-span-2">
                    <summary className="cursor-pointer text-sm font-medium">
                      {t("scale.management.desiredState.payloadDetails", {
                        ns: "views/system",
                      })}
                    </summary>
                    <pre className="mt-2 max-h-64 overflow-auto rounded-md bg-background p-2 text-xs">
                      {JSON.stringify(desiredPayload, null, 2)}
                    </pre>
                  </details>
                )}
              </div>
            )}
          </>
        )}

        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose}>
            {t("scale.management.close", { ns: "views/system" })}
          </Button>
          <Button type="button" disabled={refreshing} onClick={handleRefresh}>
            {refreshing
              ? t("scale.management.desiredState.refreshing", {
                  ns: "views/system",
                })
              : t("scale.management.desiredState.refresh", {
                  ns: "views/system",
                })}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

type NodeCapabilitiesDialogProps = {
  node: NodeStatus;
  onClose: () => void;
  onUpdated: () => void | Promise<void>;
};

export function NodeCapabilitiesDialog({
  node,
  onClose,
  onUpdated,
}: NodeCapabilitiesDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const [form, setForm] = useState<NodeCapabilitiesFormState>(() =>
    nodeCapabilitiesFormFromCapabilities(node.capabilities),
  );
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [requestError, setRequestError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);

  const updateForm = (
    updater: (current: NodeCapabilitiesFormState) => NodeCapabilitiesFormState,
  ) => setForm((current) => updater(current));

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) {
      return;
    }
    const nextErrors = validateNodeCapabilitiesForm(form);
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) {
      return;
    }
    setSaving(true);
    setRequestError(null);
    try {
      await updateNodeCapabilities(
        node.node_id,
        buildNodeCapabilitiesPayload(form),
      );
      toast.success(
        t("scale.management.capabilities.success", {
          ns: "views/system",
          nodeId: node.node_id,
        }),
      );
      await onUpdated();
      onClose();
    } catch (error) {
      const scaleError = ScaleApiError.from(error);
      setRequestError(scaleError);
      if (scaleError.fieldErrors.length > 0 || scaleError.fieldPath) {
        setErrors((current) => ({
          ...current,
          ...backendFieldErrors(scaleError),
        }));
      }
      setSaving(false);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(nextOpen) => {
        if (!nextOpen && !saving) {
          onClose();
        }
      }}
    >
      <DialogContent
        onCloseAutoFocus={onCloseAutoFocus}
        className="scrollbar-container max-h-[90dvh] overflow-y-auto sm:max-w-2xl"
      >
        <DialogHeader>
          <DialogTitle>
            {t("scale.management.capabilities.title", {
              ns: "views/system",
              nodeId: node.node_id,
            })}
          </DialogTitle>
          <DialogDescription>
            {t("scale.management.capabilities.description", {
              ns: "views/system",
            })}
          </DialogDescription>
        </DialogHeader>
        <form className="grid gap-4" onSubmit={handleSubmit}>
          <div className="grid gap-3 rounded-lg bg-background_alt p-3">
            <div className="flex flex-wrap gap-4">
              <label className="flex items-center gap-2 text-sm">
                <Checkbox
                  id="capabilities-gpu"
                  checked={form.gpu}
                  disabled={saving}
                  onCheckedChange={(checked) =>
                    updateForm((current) => ({
                      ...current,
                      gpu: checked === true,
                    }))
                  }
                />
                {t("scale.management.register.fields.gpu", {
                  ns: "views/system",
                })}
              </label>
              <label className="flex items-center gap-2 text-sm">
                <Checkbox
                  id="capabilities-npu"
                  checked={form.npu}
                  disabled={saving}
                  onCheckedChange={(checked) =>
                    updateForm((current) => ({
                      ...current,
                      npu: checked === true,
                    }))
                  }
                />
                {t("scale.management.register.fields.npu", {
                  ns: "views/system",
                })}
              </label>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <TagField
                id="capabilities-embedding-models"
                label={t("scale.management.register.fields.embeddingModels", {
                  ns: "views/system",
                })}
                placeholder={t(
                  "scale.management.register.fields.embeddingModelsPlaceholder",
                  { ns: "views/system" },
                )}
                addLabel={t("scale.management.register.fields.addLabel", {
                  ns: "views/system",
                })}
                removeLabel={(label) =>
                  t("scale.management.register.fields.removeLabel", {
                    ns: "views/system",
                    label,
                  })
                }
                tags={form.embeddingModels}
                onChange={(tags) =>
                  updateForm((current) => ({
                    ...current,
                    embeddingModels: tags,
                  }))
                }
                error={fieldError(errors, "capabilities.embedding_models")}
                t={t}
              />
              <TagField
                id="capabilities-features"
                label={t("scale.management.register.fields.features", {
                  ns: "views/system",
                })}
                placeholder={t(
                  "scale.management.register.fields.featuresPlaceholder",
                  { ns: "views/system" },
                )}
                addLabel={t("scale.management.register.fields.addLabel", {
                  ns: "views/system",
                })}
                removeLabel={(label) =>
                  t("scale.management.register.fields.removeLabel", {
                    ns: "views/system",
                    label,
                  })
                }
                tags={form.features}
                onChange={(tags) =>
                  updateForm((current) => ({ ...current, features: tags }))
                }
                error={fieldError(errors, "capabilities.features")}
                t={t}
              />
            </div>
            <div className="grid gap-3 sm:grid-cols-3">
              {(
                [
                  ["streamCapacity", "stream_capacity", "streamCapacity"],
                  ["cpuCores", "cpu_cores", "cpuCores"],
                  ["memoryBytes", "memory_bytes", "memoryBytes"],
                  ["diskBytes", "disk_bytes", "diskBytes"],
                  ["networkMbps", "network_mbps", "networkMbps"],
                ] as const
              ).map(([key, pathKey, labelKey]) => (
                <FormField
                  key={key}
                  id={`capabilities-${pathKey}`}
                  label={t(`scale.management.register.fields.${labelKey}`, {
                    ns: "views/system",
                  })}
                  error={fieldError(errors, `capabilities.${pathKey}`)}
                  t={t}
                >
                  <Input
                    id={`capabilities-${pathKey}`}
                    type="number"
                    min={0}
                    step="any"
                    value={form[key]}
                    disabled={saving}
                    onChange={(event) =>
                      updateForm((current) => ({
                        ...current,
                        [key]: event.target.value,
                      }))
                    }
                  />
                </FormField>
              ))}
            </div>
          </div>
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
            <Button type="submit" disabled={saving}>
              {saving
                ? t("scale.management.saving", { ns: "views/system" })
                : t("scale.management.save", { ns: "views/system" })}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
