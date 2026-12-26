import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import {
  ScaleApiError,
  deleteSiteConfig,
  fetchSite,
  saveSiteConfig,
  type RetentionTemplate,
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
  buildSitePayload,
  siteFormFromSite,
  emptySiteForm,
  validateSiteForm,
  type SiteFormState,
} from "./forms";
import {
  FormField,
  ScaleErrorAlert,
  backendFieldErrors,
  fieldError,
  useDialogFocusRestore,
  type ScaleTranslateFn,
} from "./shared";

type SiteFormDialogProps = {
  site: SiteRow | null;
  initialEtag?: string | null;
  existingSiteIds: string[];
  onClose: () => void;
  onSaved: () => void | Promise<void>;
};

export function SiteFormDialog({
  site,
  initialEtag,
  existingSiteIds,
  onClose,
  onSaved,
}: SiteFormDialogProps) {
  const { t } = useTranslation(["views/system"]);
  const onCloseAutoFocus = useDialogFocusRestore();
  const [form, setForm] = useState<SiteFormState>(() =>
    site ? siteFormFromSite(site) : emptySiteForm(),
  );
  const [etag, setEtag] = useState<string | null>(initialEtag ?? null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [requestError, setRequestError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const editing = site !== null;
  const title = editing
    ? t("scale.management.site.editTitle", {
        ns: "views/system",
        siteId: site.site_id,
      })
    : t("scale.management.site.newTitle", { ns: "views/system" });

  const updateForm = (updater: (current: SiteFormState) => SiteFormState) => {
    setForm((current) => updater(current));
  };

  const validate = () => {
    const nextErrors = validateSiteForm(form, {
      requireSiteId: !editing,
    });
    if (
      !editing &&
      existingSiteIds.includes(form.siteId.trim()) &&
      !nextErrors.site_id
    ) {
      nextErrors.site_id = "site_exists";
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
      const result = await saveSiteConfig(
        form.siteId.trim(),
        buildSitePayload(form),
        editing ? etag : null,
      );
      toast.success(
        t("scale.management.site.saveSuccess", {
          ns: "views/system",
          siteId: form.siteId.trim(),
        }),
      );
      await onSaved();
      onClose();
      return result;
    } catch (error) {
      const scaleError = ScaleApiError.from(error);
      setRequestError(scaleError);
      if (scaleError.fieldErrors.length > 0 || scaleError.fieldPath) {
        setErrors((current) => ({
          ...current,
          ...backendFieldErrors(scaleError),
        }));
      }
    } finally {
      setSaving(false);
    }
  };

  const reloadLatest = async () => {
    if (!site) {
      return;
    }
    try {
      const latest = await fetchSite(site.site_id);
      setForm(siteFormFromSite(latest));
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

  const formError = (path: string) => fieldError(errors, path);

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
            {t("scale.management.site.description", {
              ns: "views/system",
            })}
          </DialogDescription>
        </DialogHeader>
        <form className="grid gap-4" onSubmit={handleSubmit}>
          <div className="grid gap-3 sm:grid-cols-2">
            <FormField
              id="site-id"
              label={t("scale.management.site.fields.siteId", {
                ns: "views/system",
              })}
              help={t("scale.management.site.fields.siteIdHelp", {
                ns: "views/system",
              })}
              error={formError("site_id")}
              t={t}
            >
              <Input
                id="site-id"
                value={form.siteId}
                disabled={editing || saving}
                onChange={(event) =>
                  updateForm((current) => ({
                    ...current,
                    siteId: event.target.value,
                  }))
                }
                aria-invalid={Boolean(formError("site_id"))}
              />
            </FormField>
            <FormField
              id="site-name"
              label={t("scale.management.site.fields.name", {
                ns: "views/system",
              })}
              error={formError("name")}
              t={t}
            >
              <Input
                id="site-name"
                value={form.name}
                placeholder={form.siteId}
                disabled={saving}
                onChange={(event) =>
                  updateForm((current) => ({
                    ...current,
                    name: event.target.value,
                  }))
                }
              />
            </FormField>
          </div>

          <FormField
            id="site-semantic-mode"
            label={t("scale.management.site.fields.semanticSearch", {
              ns: "views/system",
            })}
            error={formError("semantic_search")}
            t={t}
          >
            <Select
              value={form.semanticMode}
              onValueChange={(value) =>
                updateForm((current) => ({
                  ...current,
                  semanticMode:
                    value === "enabled" || value === "disabled"
                      ? value
                      : "inherit",
                }))
              }
              disabled={saving}
            >
              <SelectTrigger id="site-semantic-mode">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="inherit">
                  {t("scale.management.site.fields.semanticInherit", {
                    ns: "views/system",
                  })}
                </SelectItem>
                <SelectItem value="enabled">
                  {t("scale.management.site.fields.semanticEnabled", {
                    ns: "views/system",
                  })}
                </SelectItem>
                <SelectItem value="disabled">
                  {t("scale.management.site.fields.semanticDisabled", {
                    ns: "views/system",
                  })}
                </SelectItem>
              </SelectContent>
            </Select>
          </FormField>

          <div className="grid gap-3 rounded-lg bg-background_alt p-3">
            <div className="flex items-center justify-between gap-3">
              <Label htmlFor="site-retention-enabled">
                {t("scale.management.site.fields.enableRetention", {
                  ns: "views/system",
                })}
              </Label>
              <Switch
                id="site-retention-enabled"
                checked={form.retentionEnabled}
                disabled={saving}
                onCheckedChange={(checked) =>
                  updateForm((current) => ({
                    ...current,
                    retentionEnabled: checked,
                  }))
                }
              />
            </div>
            {form.retentionEnabled && (
              <div className="grid gap-3 sm:grid-cols-2">
                <FormField
                  id="site-retention-template"
                  label={t("scale.management.site.fields.retentionTemplate", {
                    ns: "views/system",
                  })}
                  error={formError("retention_policy.template")}
                  t={t}
                >
                  <Select
                    value={form.retentionTemplate}
                    onValueChange={(value) =>
                      updateForm((current) => ({
                        ...current,
                        retentionTemplate: value as RetentionTemplate,
                      }))
                    }
                    disabled={saving}
                  >
                    <SelectTrigger id="site-retention-template">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="30d">
                        {t("scale.management.site.fields.template30d", {
                          ns: "views/system",
                        })}
                      </SelectItem>
                      <SelectItem value="90d">
                        {t("scale.management.site.fields.template90d", {
                          ns: "views/system",
                        })}
                      </SelectItem>
                      <SelectItem value="180d">
                        {t("scale.management.site.fields.template180d", {
                          ns: "views/system",
                        })}
                      </SelectItem>
                      <SelectItem value="custom">
                        {t("scale.management.site.fields.templateCustom", {
                          ns: "views/system",
                        })}
                      </SelectItem>
                    </SelectContent>
                  </Select>
                </FormField>
                <FormField
                  id="site-retention-days"
                  label={t("scale.management.site.fields.retentionDays", {
                    ns: "views/system",
                  })}
                  help={t("scale.management.site.fields.retentionDaysHelp", {
                    ns: "views/system",
                  })}
                  error={formError("retention_policy.retention_days")}
                  t={t}
                >
                  <Input
                    id="site-retention-days"
                    type="number"
                    min={1}
                    value={form.retentionDays}
                    disabled={saving}
                    onChange={(event) =>
                      updateForm((current) => ({
                        ...current,
                        retentionDays: event.target.value,
                      }))
                    }
                    aria-invalid={Boolean(
                      formError("retention_policy.retention_days"),
                    )}
                  />
                </FormField>
                <div className="grid gap-3 sm:col-span-2 sm:grid-cols-3">
                  {(
                    [
                      [
                        "recordings",
                        "recordings",
                        "retention_policy.asset_overrides.recordings",
                      ],
                      [
                        "eventClips",
                        "eventClips",
                        "retention_policy.asset_overrides.event_clips",
                      ],
                      [
                        "eventMetadata",
                        "eventMetadata",
                        "retention_policy.asset_overrides.event_metadata",
                      ],
                      [
                        "thumbnails",
                        "thumbnails",
                        "retention_policy.asset_overrides.thumbnails",
                      ],
                      [
                        "semanticVectors",
                        "semanticVectors",
                        "retention_policy.asset_overrides.semantic_vectors",
                      ],
                    ] as const
                  ).map(([key, labelKey, path]) => (
                    <FormField
                      key={key}
                      id={`site-asset-${key}`}
                      label={t(`scale.management.site.fields.${labelKey}`, {
                        ns: "views/system",
                      })}
                      error={formError(path)}
                      t={t}
                    >
                      <Input
                        id={`site-asset-${key}`}
                        type="number"
                        min={1}
                        value={form.assetOverrides[key]}
                        disabled={saving}
                        onChange={(event) =>
                          updateForm((current) => ({
                            ...current,
                            assetOverrides: {
                              ...current.assetOverrides,
                              [key]: event.target.value,
                            },
                          }))
                        }
                      />
                    </FormField>
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="grid gap-3 rounded-lg bg-background_alt p-3">
            <div className="flex items-center justify-between gap-3">
              <Label htmlFor="site-budget-enabled">
                {t("scale.management.site.fields.enableBudget", {
                  ns: "views/system",
                })}
              </Label>
              <Switch
                id="site-budget-enabled"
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
                    id={`site-budget-${pathKey}`}
                    label={t(`scale.management.site.fields.${labelKey}`, {
                      ns: "views/system",
                    })}
                    error={formError(`capacity_budget.${pathKey}`)}
                    t={t}
                  >
                    <Input
                      id={`site-budget-${pathKey}`}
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
              <Label htmlFor="site-alerts-enabled">
                {t("scale.management.site.fields.enableAlerts", {
                  ns: "views/system",
                })}
              </Label>
              <Switch
                id="site-alerts-enabled"
                checked={form.alertsEnabled}
                disabled={saving}
                onCheckedChange={(checked) =>
                  updateForm((current) => ({
                    ...current,
                    alertsEnabled: checked,
                  }))
                }
              />
            </div>
            {form.alertsEnabled && (
              <div className="grid gap-3 sm:grid-cols-2">
                {(
                  [
                    [
                      "eventRate",
                      "event_rate",
                      "eventRate",
                      "scale.management.site.fields.eventRate",
                    ],
                    [
                      "capacityRatio",
                      "capacity_ratio",
                      "capacityRatio",
                      "scale.management.site.fields.capacityRatio",
                    ],
                    [
                      "embeddingLatencyMs",
                      "embedding_latency_ms",
                      "embeddingLatencyMs",
                      "scale.management.site.fields.embeddingLatencyMs",
                    ],
                    [
                      "retentionWarningDays",
                      "retention_warning_days",
                      "retentionWarningDays",
                      "scale.management.site.fields.retentionWarningDays",
                    ],
                  ] as const
                ).map(([key, pathKey, , labelKey]) => (
                  <FormField
                    key={key}
                    id={`site-alert-${pathKey}`}
                    label={t(labelKey, { ns: "views/system" })}
                    error={formError(`capacity_alert_thresholds.${pathKey}`)}
                    t={t}
                  >
                    <Input
                      id={`site-alert-${pathKey}`}
                      type="number"
                      step="any"
                      min={0}
                      value={form.alerts[key]}
                      disabled={saving}
                      onChange={(event) =>
                        updateForm((current) => ({
                          ...current,
                          alerts: {
                            ...current.alerts,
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

type SiteDeleteDialogProps = {
  site: SiteRow;
  initialEtag?: string | null;
  onClose: () => void;
  onDeleted: () => void | Promise<void>;
};

export function SiteDeleteDialog({
  site,
  initialEtag,
  onClose,
  onDeleted,
}: SiteDeleteDialogProps) {
  const { t }: { t: ScaleTranslateFn } = useTranslation(["views/system"]);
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
      await deleteSiteConfig(site.site_id, etag);
      toast.success(
        t("scale.management.site.deleteSuccess", {
          ns: "views/system",
          siteId: site.site_id,
        }),
      );
      await onDeleted();
      onClose();
    } catch (caught) {
      setError(ScaleApiError.from(caught));
    } finally {
      setSaving(false);
    }
  };

  const reloadLatest = async () => {
    try {
      const latest = await fetchSite(site.site_id);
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
            {t("scale.management.site.deleteTitle", {
              ns: "views/system",
              siteId: site.site_id,
            })}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {t("scale.management.site.deleteDescription", {
              ns: "views/system",
            })}
          </AlertDialogDescription>
        </AlertDialogHeader>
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
              : t("scale.management.site.deleteButton", {
                  ns: "views/system",
                })}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
