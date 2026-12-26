import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import {
  ScaleApiError,
  deleteEdgeNodeConfig,
  fetchEdgeNodeConfig,
  saveEdgeNodeConfig,
  type EdgeNodeConfig,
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
import {
  buildEdgeNodePayload,
  edgeNodeFormFromConfig,
  emptyEdgeNodeForm,
  validateEdgeNodeForm,
  type EdgeNodeFormState,
} from "./forms";
import {
  FormField,
  ScaleErrorAlert,
  TagField,
  backendFieldErrors,
  fieldError,
  useDialogFocusRestore,
} from "./shared";

const NO_SITE_VALUE = "__none__";

type EdgeNodeConfigFormDialogProps = {
  config: EdgeNodeConfig | null;
  initialEtag?: string | null;
  sites: SiteRow[];
  existingNodeIds: string[];
  onClose: () => void;
  onSaved: () => void | Promise<void>;
};

export function EdgeNodeConfigFormDialog({
  config,
  initialEtag,
  sites,
  existingNodeIds,
  onClose,
  onSaved,
}: EdgeNodeConfigFormDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const [form, setForm] = useState<EdgeNodeFormState>(() =>
    config ? edgeNodeFormFromConfig(config) : emptyEdgeNodeForm(),
  );
  const [etag, setEtag] = useState<string | null>(initialEtag ?? null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [requestError, setRequestError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const editing = config !== null;
  const selectableSites = sites.filter((site) => site.configured !== false);
  const siteIds = selectableSites.map((site) => site.site_id);
  const title = editing
    ? t("scale.management.edgeNode.editTitle", {
        ns: "views/system",
        nodeId: config.node_id,
      })
    : t("scale.management.edgeNode.newTitle", { ns: "views/system" });

  const updateForm = (
    updater: (current: EdgeNodeFormState) => EdgeNodeFormState,
  ) => {
    setForm((current) => updater(current));
  };

  const updateDeployment = (
    key: keyof EdgeNodeFormState["deployment"],
    value: string,
  ) => {
    updateForm((current) => ({
      ...current,
      deployment: {
        ...current.deployment,
        [key]: value,
      },
    }));
  };

  const validate = () => {
    const nextErrors = validateEdgeNodeForm(form, {
      siteIds,
      requireNodeId: !editing,
    });
    if (
      !editing &&
      existingNodeIds.includes(form.nodeId.trim()) &&
      !nextErrors.node_id
    ) {
      nextErrors.node_id = "node_exists";
    }
    return nextErrors;
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) {
      return;
    }
    const nextErrors = validate();
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) {
      return;
    }
    setSaving(true);
    setRequestError(null);
    try {
      await saveEdgeNodeConfig(
        form.nodeId.trim(),
        buildEdgeNodePayload(form),
        editing ? etag : null,
      );
      toast.success(
        t("scale.management.edgeNode.saveSuccess", {
          ns: "views/system",
          nodeId: form.nodeId.trim(),
        }),
      );
      await onSaved();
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

  const reloadLatest = async () => {
    if (!config) {
      return;
    }
    try {
      const latest = await fetchEdgeNodeConfig(config.node_id);
      setForm(edgeNodeFormFromConfig(latest));
      setEtag(latest.etag ?? null);
      setErrors({});
      setRequestError(null);
      toast.success(
        t("scale.management.reloadSuccess", { ns: "views/system" }),
      );
    } catch (error) {
      setRequestError(ScaleApiError.from(error));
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
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            {t("scale.management.edgeNode.description", {
              ns: "views/system",
            })}
          </DialogDescription>
        </DialogHeader>
        <form className="grid gap-4" onSubmit={handleSubmit}>
          <FormField
            id="edge-node-id"
            label={t("scale.management.edgeNode.fields.nodeId", {
              ns: "views/system",
            })}
            help={t("scale.management.edgeNode.fields.nodeIdHelp", {
              ns: "views/system",
            })}
            error={fieldError(errors, "node_id")}
            t={t}
          >
            <Input
              id="edge-node-id"
              value={form.nodeId}
              disabled={editing || saving}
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
            id="edge-node-site"
            label={t("scale.management.edgeNode.fields.site", {
              ns: "views/system",
            })}
            error={fieldError(errors, "site")}
            t={t}
          >
            <Select
              value={form.site || NO_SITE_VALUE}
              onValueChange={(value) =>
                updateForm((current) => ({
                  ...current,
                  site: value === NO_SITE_VALUE ? "" : value,
                }))
              }
              disabled={saving}
            >
              <SelectTrigger id="edge-node-site">
                <SelectValue
                  placeholder={t(
                    "scale.management.edgeNode.fields.sitePlaceholder",
                    {
                      ns: "views/system",
                    },
                  )}
                />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NO_SITE_VALUE}>
                  {t("scale.management.edgeNode.fields.noSite", {
                    ns: "views/system",
                  })}
                </SelectItem>
                {selectableSites.map((site) => (
                  <SelectItem key={site.site_id} value={site.site_id}>
                    {site.name && site.name !== site.site_id
                      ? `${site.name} (${site.site_id})`
                      : site.site_id}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </FormField>

          <TagField
            id="edge-node-capabilities"
            label={t("scale.management.edgeNode.fields.capabilities", {
              ns: "views/system",
            })}
            help={t("scale.management.edgeNode.fields.capabilitiesHelp", {
              ns: "views/system",
            })}
            placeholder={t(
              "scale.management.edgeNode.fields.capabilityPlaceholder",
              {
                ns: "views/system",
              },
            )}
            addLabel={t("scale.management.edgeNode.fields.addCapability", {
              ns: "views/system",
            })}
            removeLabel={(tag) =>
              t("scale.management.edgeNode.fields.removeCapability", {
                ns: "views/system",
                capability: tag,
              })
            }
            tags={form.capabilities}
            onChange={(tags) =>
              updateForm((current) => ({ ...current, capabilities: tags }))
            }
            error={fieldError(errors, "capabilities")}
            t={t}
          />

          <div className="grid gap-3 rounded-lg bg-background_alt p-3">
            <div className="flex items-center justify-between gap-3">
              <Label htmlFor="edge-node-budget-enabled">
                {t("scale.management.site.fields.enableBudget", {
                  ns: "views/system",
                })}
              </Label>
              <Switch
                id="edge-node-budget-enabled"
                checked={form.budgetEnabled}
                disabled={saving}
                onCheckedChange={(checked) =>
                  updateForm((current) => ({
                    ...current,
                    budgetEnabled: checked,
                  }))
                }
              />
            </div>
            {form.budgetEnabled && (
              <div className="grid gap-3 sm:grid-cols-3">
                {(
                  [
                    ["maxCameras", "max_cameras", "maxCameras"],
                    ["maxEventRate", "max_event_rate", "maxEventRate"],
                    [
                      "maxEmbeddingRate",
                      "max_embedding_rate",
                      "maxEmbeddingRate",
                    ],
                    ["maxStorageBytes", "max_storage_bytes", "maxStorageBytes"],
                    [
                      "maxAcceleratorSlots",
                      "max_accelerator_slots",
                      "maxAcceleratorSlots",
                    ],
                    ["reservedRatio", "reserved_ratio", "reservedRatio"],
                  ] as const
                ).map(([key, pathKey, labelKey]) => (
                  <FormField
                    key={key}
                    id={`edge-node-budget-${pathKey}`}
                    label={t(`scale.management.site.fields.${labelKey}`, {
                      ns: "views/system",
                    })}
                    error={fieldError(errors, `capacity_budget.${pathKey}`)}
                    t={t}
                  >
                    <Input
                      id={`edge-node-budget-${pathKey}`}
                      type="number"
                      step="any"
                      min={0}
                      value={form.budget[key]}
                      disabled={saving}
                      onChange={(event) =>
                        updateForm((current) => ({
                          ...current,
                          budget: {
                            ...current.budget,
                            [key]: event.target.value,
                          },
                        }))
                      }
                    />
                  </FormField>
                ))}
              </div>
            )}
          </div>

          <div className="grid gap-3 rounded-lg bg-background_alt p-3">
            <div className="flex items-center justify-between gap-3">
              <div className="grid gap-0.5">
                <Label htmlFor="edge-node-deployment-enabled">
                  {t("scale.management.edgeNode.fields.enableDeployment", {
                    ns: "views/system",
                  })}
                </Label>
                <p className="text-xs text-muted-foreground">
                  {t("scale.management.edgeNode.fields.enableDeploymentHelp", {
                    ns: "views/system",
                  })}
                </p>
              </div>
              <Switch
                id="edge-node-deployment-enabled"
                checked={form.deploymentEnabled}
                disabled={saving}
                onCheckedChange={(checked) =>
                  updateForm((current) => ({
                    ...current,
                    deploymentEnabled: checked,
                  }))
                }
              />
            </div>
            {form.deploymentEnabled && (
              <div className="grid gap-3 sm:grid-cols-2">
                <FormField
                  id="edge-node-deployment-host"
                  label={t("scale.management.edgeNode.fields.deploymentHost", {
                    ns: "views/system",
                  })}
                  help={t(
                    "scale.management.edgeNode.fields.deploymentHostHelp",
                    { ns: "views/system" },
                  )}
                  error={fieldError(errors, "deployment.host")}
                  t={t}
                >
                  <Input
                    id="edge-node-deployment-host"
                    value={form.deployment.host}
                    placeholder="192.168.1.50"
                    disabled={saving}
                    onChange={(event) =>
                      updateDeployment("host", event.target.value)
                    }
                    aria-invalid={Boolean(
                      fieldError(errors, "deployment.host"),
                    )}
                  />
                </FormField>
                <FormField
                  id="edge-node-deployment-ssh-port"
                  label={t(
                    "scale.management.edgeNode.fields.deploymentSshPort",
                    {
                      ns: "views/system",
                    },
                  )}
                  error={fieldError(errors, "deployment.ssh_port")}
                  t={t}
                >
                  <Input
                    id="edge-node-deployment-ssh-port"
                    type="number"
                    min={1}
                    max={65535}
                    value={form.deployment.sshPort}
                    disabled={saving}
                    onChange={(event) =>
                      updateDeployment("sshPort", event.target.value)
                    }
                    aria-invalid={Boolean(
                      fieldError(errors, "deployment.ssh_port"),
                    )}
                  />
                </FormField>
                <FormField
                  id="edge-node-deployment-username"
                  label={t(
                    "scale.management.edgeNode.fields.deploymentUsername",
                    { ns: "views/system" },
                  )}
                  error={fieldError(errors, "deployment.username")}
                  t={t}
                >
                  <Input
                    id="edge-node-deployment-username"
                    value={form.deployment.username}
                    disabled={saving}
                    onChange={(event) =>
                      updateDeployment("username", event.target.value)
                    }
                    aria-invalid={Boolean(
                      fieldError(errors, "deployment.username"),
                    )}
                  />
                </FormField>
                <FormField
                  id="edge-node-deployment-password"
                  label={t(
                    "scale.management.edgeNode.fields.deploymentPassword",
                    { ns: "views/system" },
                  )}
                  help={t(
                    "scale.management.edgeNode.fields.deploymentPasswordHelp",
                    { ns: "views/system" },
                  )}
                  error={fieldError(errors, "deployment.password")}
                  t={t}
                >
                  <Input
                    id="edge-node-deployment-password"
                    type="password"
                    autoComplete="new-password"
                    value={form.deployment.password}
                    disabled={saving}
                    onChange={(event) =>
                      updateDeployment("password", event.target.value)
                    }
                    aria-invalid={Boolean(
                      fieldError(errors, "deployment.password"),
                    )}
                  />
                </FormField>
                <FormField
                  id="edge-node-deployment-identity-file"
                  label={t(
                    "scale.management.edgeNode.fields.deploymentIdentityFile",
                    { ns: "views/system" },
                  )}
                  help={t(
                    "scale.management.edgeNode.fields.deploymentIdentityFileHelp",
                    { ns: "views/system" },
                  )}
                  error={fieldError(errors, "deployment.identity_file")}
                  t={t}
                >
                  <Input
                    id="edge-node-deployment-identity-file"
                    value={form.deployment.identityFile}
                    placeholder="/root/.ssh/id_ed25519"
                    disabled={saving}
                    onChange={(event) =>
                      updateDeployment("identityFile", event.target.value)
                    }
                    aria-invalid={Boolean(
                      fieldError(errors, "deployment.identity_file"),
                    )}
                  />
                </FormField>
                <FormField
                  id="edge-node-deployment-remote-dir"
                  label={t(
                    "scale.management.edgeNode.fields.deploymentRemoteDir",
                    { ns: "views/system" },
                  )}
                  help={t(
                    "scale.management.edgeNode.fields.deploymentRemoteDirHelp",
                    { ns: "views/system" },
                  )}
                  error={fieldError(errors, "deployment.remote_dir")}
                  t={t}
                >
                  <Input
                    id="edge-node-deployment-remote-dir"
                    value={form.deployment.remoteDir}
                    placeholder="/opt/frigate-edge/edge-1"
                    disabled={saving}
                    onChange={(event) =>
                      updateDeployment("remoteDir", event.target.value)
                    }
                    aria-invalid={Boolean(
                      fieldError(errors, "deployment.remote_dir"),
                    )}
                  />
                </FormField>
                <FormField
                  id="edge-node-deployment-image"
                  label={t("scale.management.edgeNode.fields.deploymentImage", {
                    ns: "views/system",
                  })}
                  help={t(
                    "scale.management.edgeNode.fields.deploymentImageHelp",
                    {
                      ns: "views/system",
                    },
                  )}
                  error={fieldError(errors, "deployment.image")}
                  t={t}
                >
                  <Input
                    id="edge-node-deployment-image"
                    value={form.deployment.image}
                    disabled={saving}
                    onChange={(event) =>
                      updateDeployment("image", event.target.value)
                    }
                    aria-invalid={Boolean(
                      fieldError(errors, "deployment.image"),
                    )}
                  />
                </FormField>
                <FormField
                  id="edge-node-deployment-control-plane-url"
                  label={t(
                    "scale.management.edgeNode.fields.deploymentControlPlaneUrl",
                    { ns: "views/system" },
                  )}
                  help={t(
                    "scale.management.edgeNode.fields.deploymentControlPlaneUrlHelp",
                    { ns: "views/system" },
                  )}
                  error={fieldError(errors, "deployment.control_plane_url")}
                  t={t}
                >
                  <Input
                    id="edge-node-deployment-control-plane-url"
                    value={form.deployment.controlPlaneUrl}
                    placeholder="ws://192.168.1.10:5001/edge/connect"
                    disabled={saving}
                    onChange={(event) =>
                      updateDeployment("controlPlaneUrl", event.target.value)
                    }
                    aria-invalid={Boolean(
                      fieldError(errors, "deployment.control_plane_url"),
                    )}
                  />
                </FormField>
                <FormField
                  id="edge-node-deployment-media-port"
                  label={t(
                    "scale.management.edgeNode.fields.deploymentMediaPort",
                    { ns: "views/system" },
                  )}
                  error={fieldError(errors, "deployment.media_port")}
                  t={t}
                >
                  <Input
                    id="edge-node-deployment-media-port"
                    type="number"
                    min={1}
                    max={65535}
                    value={form.deployment.mediaPort}
                    disabled={saving}
                    onChange={(event) =>
                      updateDeployment("mediaPort", event.target.value)
                    }
                    aria-invalid={Boolean(
                      fieldError(errors, "deployment.media_port"),
                    )}
                  />
                </FormField>
                <FormField
                  id="edge-node-deployment-public-base-url"
                  label={t(
                    "scale.management.edgeNode.fields.deploymentPublicBaseUrl",
                    { ns: "views/system" },
                  )}
                  help={t(
                    "scale.management.edgeNode.fields.deploymentPublicBaseUrlHelp",
                    { ns: "views/system" },
                  )}
                  error={fieldError(errors, "deployment.public_base_url")}
                  t={t}
                >
                  <Input
                    id="edge-node-deployment-public-base-url"
                    value={form.deployment.publicBaseUrl}
                    placeholder="http://192.168.1.50:5002"
                    disabled={saving}
                    onChange={(event) =>
                      updateDeployment("publicBaseUrl", event.target.value)
                    }
                    aria-invalid={Boolean(
                      fieldError(errors, "deployment.public_base_url"),
                    )}
                  />
                </FormField>
              </div>
            )}
          </div>

          <ScaleErrorAlert
            error={requestError}
            t={t}
            onReload={editing ? () => void reloadLatest() : undefined}
          />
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

type EdgeNodeConfigDeleteDialogProps = {
  config: EdgeNodeConfig;
  initialEtag?: string | null;
  onClose: () => void;
  onDeleted: () => void | Promise<void>;
};

export function EdgeNodeConfigDeleteDialog({
  config,
  initialEtag,
  onClose,
  onDeleted,
}: EdgeNodeConfigDeleteDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const [etag, setEtag] = useState<string | null>(initialEtag ?? null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const handleDelete = async () => {
    if (saving) {
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await deleteEdgeNodeConfig(config.node_id, etag);
      toast.success(
        t("scale.management.edgeNode.deleteSuccess", {
          ns: "views/system",
          nodeId: config.node_id,
        }),
      );
      await onDeleted();
      onClose();
    } catch (caught) {
      setError(ScaleApiError.from(caught));
      setSaving(false);
    }
  };

  const reloadLatest = async () => {
    try {
      const latest = await fetchEdgeNodeConfig(config.node_id);
      setEtag(latest.etag ?? null);
      setError(null);
      toast.success(
        t("scale.management.reloadSuccess", { ns: "views/system" }),
      );
    } catch (caught) {
      setError(ScaleApiError.from(caught));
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
            {t("scale.management.edgeNode.deleteTitle", {
              ns: "views/system",
              nodeId: config.node_id,
            })}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {t("scale.management.edgeNode.deleteDescription", {
              ns: "views/system",
            })}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <p className="rounded-md bg-background_alt p-2.5 text-sm text-muted-foreground">
          {t("scale.management.edgeNode.deleteHint", {
            ns: "views/system",
          })}
        </p>
        <ScaleErrorAlert
          error={error}
          t={t}
          onReload={() => void reloadLatest()}
        />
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
              : t("scale.management.edgeNode.deleteButton", {
                  ns: "views/system",
                })}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
