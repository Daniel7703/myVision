import { useCallback, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuX } from "react-icons/lu";
import {
  ScaleApiError,
  isScaleRetryableError,
  type NodeCapabilities,
} from "@/api/scale";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

export type ScaleTranslateFn = ReturnType<typeof useTranslation>["t"];

export function useDialogFocusRestore() {
  const openerRef = useRef<HTMLElement | null>(null);
  const capturedRef = useRef(false);
  if (!capturedRef.current && typeof document !== "undefined") {
    capturedRef.current = true;
    openerRef.current =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
  }
  return useCallback((event: Event) => {
    const opener = openerRef.current;
    if (opener && opener.isConnected && !opener.hasAttribute("disabled")) {
      event.preventDefault();
      opener.focus();
    }
  }, []);
}

export function validationMessage(t: ScaleTranslateFn, code: string): string {
  switch (code) {
    case "required":
      return t("scale.validation.required", { ns: "views/system" });
    case "identifier":
      return t("scale.validation.identifier", { ns: "views/system" });
    case "positive_integer":
      return t("scale.validation.positiveInteger", { ns: "views/system" });
    case "non_negative_integer":
      return t("scale.validation.nonNegativeInteger", {
        ns: "views/system",
      });
    case "non_negative_number":
      return t("scale.validation.nonNegativeNumber", {
        ns: "views/system",
      });
    case "ratio":
      return t("scale.validation.ratio", { ns: "views/system" });
    case "ratio_inclusive":
      return t("scale.validation.ratioInclusive", {
        ns: "views/system",
      });
    case "invalid_number":
      return t("scale.validation.invalidNumber", { ns: "views/system" });
    case "unknown_site":
      return t("scale.validation.unknownSite", { ns: "views/system" });
    case "invalid_capabilities":
      return t("scale.validation.invalidCapabilities", {
        ns: "views/system",
      });
    case "version_too_long":
      return t("scale.validation.versionTooLong", { ns: "views/system" });
    case "site_exists":
      return t("scale.validation.siteExists", { ns: "views/system" });
    case "node_exists":
      return t("scale.validation.nodeExists", { ns: "views/system" });
    case "port":
      return t("scale.validation.port", { ns: "views/system" });
    case "deployment_host":
      return t("scale.validation.deploymentHost", { ns: "views/system" });
    case "deployment_username":
      return t("scale.validation.deploymentUsername", { ns: "views/system" });
    case "deployment_identity_file":
      return t("scale.validation.deploymentIdentityFile", {
        ns: "views/system",
      });
    case "deployment_password":
      return t("scale.validation.deploymentPassword", {
        ns: "views/system",
      });
    case "deployment_remote_dir":
      return t("scale.validation.deploymentRemoteDir", {
        ns: "views/system",
      });
    case "deployment_image":
      return t("scale.validation.deploymentImage", { ns: "views/system" });
    case "deployment_control_plane_url":
      return t("scale.validation.deploymentControlPlaneUrl", {
        ns: "views/system",
      });
    case "deployment_public_base_url":
      return t("scale.validation.deploymentPublicBaseUrl", {
        ns: "views/system",
      });
    default:
      return t("scale.validation.invalid", { ns: "views/system" });
  }
}

export function nodeCapabilitiesSummary(
  capabilities: NodeCapabilities | undefined,
): string {
  if (!capabilities) {
    return "-";
  }
  const parts = [
    `gpu:${Boolean(capabilities.gpu)}`,
    `features:${JSON.stringify(capabilities.features ?? [])}`,
    `npu:${Boolean(capabilities.npu)}`,
  ];
  if ((capabilities.embedding_models ?? []).length > 0) {
    parts.push(
      `embedding_models:${JSON.stringify(capabilities.embedding_models ?? [])}`,
    );
  }
  if ((capabilities.stream_capacity ?? 0) > 0) {
    parts.push(`stream_capacity:${capabilities.stream_capacity}`);
  }
  if ((capabilities.cpu_cores ?? 0) > 0) {
    parts.push(`cpu_cores:${capabilities.cpu_cores}`);
  }
  if ((capabilities.memory_bytes ?? 0) > 0) {
    parts.push(`memory_bytes:${capabilities.memory_bytes}`);
  }
  if ((capabilities.disk_bytes ?? 0) > 0) {
    parts.push(`disk_bytes:${capabilities.disk_bytes}`);
  }
  if ((capabilities.network_mbps ?? 0) > 0) {
    parts.push(`network_mbps:${capabilities.network_mbps}`);
  }
  return parts.join(" ");
}

export function placementReasonText(
  t: ScaleTranslateFn,
  reason: string | undefined,
): string {
  if (!reason) {
    return "";
  }
  const keys = [
    "no_candidates",
    "no_eligible_node",
    "capacity_exceeded",
    "site_capacity_exceeded",
    "required_node_unavailable",
    "required_node_missing",
    "camera_not_found",
    "lease_not_active",
  ];
  if (keys.includes(reason)) {
    return t(`scale.errors.reasons.${reason}`, { ns: "views/system" });
  }
  return reason;
}

export function blockedDimensionText(
  t: ScaleTranslateFn,
  dimension: string,
): string {
  const keys = [
    "cameras",
    "event_rate",
    "embedding_rate",
    "storage_bytes",
    "accelerator_slots",
    "healthy",
    "capabilities",
    "cordoned",
    "draining",
    "site",
    "required_node_missing",
    "reserved_headroom",
  ];
  if (keys.includes(dimension)) {
    return t(`scale.errors.dimensions.${dimension}`, {
      ns: "views/system",
    });
  }
  return dimension;
}

export function fieldError(errors: Record<string, string>, path: string) {
  return errors[path] ?? errors[path.replace(/\./g, "_")] ?? "";
}

export function FormField({
  id,
  label,
  help,
  error,
  t,
  children,
}: {
  id: string;
  label: string;
  help?: string;
  error?: string;
  t: ScaleTranslateFn;
  children: React.ReactNode;
}) {
  return (
    <div className="grid gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      {children}
      {help && (
        <p id={`${id}-help`} className="text-xs text-muted-foreground">
          {help}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} role="alert" className="text-xs text-destructive">
          {validationMessage(t, error)}
        </p>
      )}
    </div>
  );
}

export function TagField({
  id,
  label,
  help,
  placeholder,
  addLabel,
  removeLabel,
  tags,
  onChange,
  error,
  t,
}: {
  id: string;
  label: string;
  help?: string;
  placeholder: string;
  addLabel: string;
  removeLabel: (tag: string) => string;
  tags: string[];
  onChange: (tags: string[]) => void;
  error?: string;
  t: ScaleTranslateFn;
}) {
  const [draft, setDraft] = useState("");

  const addDraft = () => {
    const raw = draft
      .split(/[,\n]+/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (!raw.length) {
      return;
    }
    const next = [...tags];
    for (const item of raw) {
      if (!next.includes(item)) {
        next.push(item);
      }
    }
    onChange(next);
    setDraft("");
  };

  return (
    <FormField id={id} label={label} help={help} error={error} t={t}>
      <div className="flex gap-2">
        <Input
          id={id}
          value={draft}
          placeholder={placeholder}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              addDraft();
            }
          }}
          aria-describedby={help ? `${id}-help` : undefined}
        />
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={addDraft}
          disabled={!draft.trim()}
          className="shrink-0"
        >
          {addLabel}
        </Button>
      </div>
      {tags.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {tags.map((tag) => (
            <span
              key={tag}
              className="inline-flex items-center gap-1 rounded-full bg-secondary px-2 py-0.5 text-xs text-secondary-foreground"
            >
              {tag}
              <button
                type="button"
                className="rounded-full p-0.5 hover:bg-background/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                aria-label={removeLabel(tag)}
                onClick={() => onChange(tags.filter((item) => item !== tag))}
              >
                <LuX className="size-3" />
              </button>
            </span>
          ))}
        </div>
      )}
    </FormField>
  );
}

export function ScaleErrorAlert({
  error,
  t,
  onReload,
}: {
  error: unknown;
  t: ScaleTranslateFn;
  onReload?: () => void;
}) {
  if (!error) {
    return null;
  }
  const scaleError = ScaleApiError.from(error);
  let message: string;
  if (scaleError.status === 401) {
    message = t("scale.errors.auth", { ns: "views/system" });
  } else if (
    scaleError.status === 403 ||
    scaleError.code === "permission_denied"
  ) {
    message = t("scale.errors.permission", { ns: "views/system" });
  } else if (scaleError.code === "version_conflict") {
    message = t("scale.errors.versionConflict", { ns: "views/system" });
  } else if (scaleError.code === "reference_conflict") {
    message = t("scale.errors.referenceConflict", { ns: "views/system" });
  } else if (scaleError.code === "node_in_use") {
    message = t("scale.errors.nodeInUse", { ns: "views/system" });
  } else if (scaleError.code === "placement_conflict") {
    message = t("scale.errors.placementConflict", { ns: "views/system" });
  } else if (scaleError.code === "placement_unavailable") {
    message = t("scale.errors.placementUnavailable", {
      ns: "views/system",
    });
  } else if (scaleError.code === "placement_apply_failed") {
    message = t("scale.errors.placementApplyFailed", {
      ns: "views/system",
    });
  } else if (scaleError.code === "lease_conflict") {
    message = t("scale.errors.leaseConflict", { ns: "views/system" });
  } else if (scaleError.code === "placement_unavailable_service") {
    message = t("scale.errors.placementServiceUnavailable", {
      ns: "views/system",
    });
  } else if (scaleError.code === "control_plane_required") {
    message = t("scale.errors.controlPlaneRequired", { ns: "views/system" });
  } else if (scaleError.code === "deployment_not_configured") {
    message = t("scale.errors.deploymentNotConfigured", {
      ns: "views/system",
    });
  } else if (scaleError.code === "deployment_in_progress") {
    message = t("scale.errors.deploymentInProgress", { ns: "views/system" });
  } else if (scaleError.code === "signing_key_required") {
    message = t("scale.errors.signingKeyRequired", { ns: "views/system" });
  } else if (scaleError.code === "control_plane_url_required") {
    message = t("scale.errors.controlPlaneUrlRequired", {
      ns: "views/system",
    });
  } else if (scaleError.code === "generated_config_invalid") {
    message = t("scale.errors.generatedConfigInvalid", {
      ns: "views/system",
    });
  } else if (scaleError.code === "ssh_authentication_failed") {
    message = t("scale.errors.sshAuthenticationFailed", {
      ns: "views/system",
    });
  } else if (scaleError.code === "remote_command_failed") {
    message = t("scale.errors.remoteCommandFailed", { ns: "views/system" });
  } else if (scaleError.code === "deployment_command_failed") {
    message = t("scale.errors.deploymentCommandFailed", {
      ns: "views/system",
    });
  } else if (scaleError.code === "deployment_timeout") {
    message = t("scale.errors.deploymentTimeout", { ns: "views/system" });
  } else if (scaleError.status === 404 || scaleError.code === "not_found") {
    message = t("scale.errors.notFound", { ns: "views/system" });
  } else if (isScaleRetryableError(scaleError)) {
    message = t("scale.errors.retryLater", { ns: "views/system" });
  } else if (
    scaleError.code === "validation_error" ||
    scaleError.code === "empty_update"
  ) {
    message = t("scale.errors.validation", { ns: "views/system" });
  } else {
    message = t("scale.errors.default", { ns: "views/system" });
  }

  const references: string[] = [];
  const cameras = scaleError.references?.cameras ?? [];
  const edgeNodes = scaleError.references?.edge_nodes ?? [];
  if (cameras.length > 0) {
    references.push(
      t("scale.errors.referencedCameras", {
        ns: "views/system",
        items: cameras.join(", "),
      }),
    );
  }
  if (edgeNodes.length > 0) {
    references.push(
      t("scale.errors.referencedEdgeNodes", {
        ns: "views/system",
        items: edgeNodes.join(", "),
      }),
    );
  }

  return (
    <Alert variant="destructive" className="mt-3">
      <AlertTitle>{t("scale.errors.title", { ns: "views/system" })}</AlertTitle>
      <AlertDescription className="grid gap-1.5">
        <p>{message}</p>
        {scaleError.code === "version_conflict" &&
          scaleError.currentVersion !== undefined && (
            <p>
              {t("scale.errors.currentVersion", {
                ns: "views/system",
                version: scaleError.currentVersion,
              })}
            </p>
          )}
        {scaleError.reason &&
          (scaleError.code === "placement_unavailable" ||
            scaleError.code === "lease_conflict" ||
            scaleError.code === "placement_conflict") && (
            <p>
              {t("scale.errors.reason", {
                ns: "views/system",
                reason: placementReasonText(t, scaleError.reason),
              })}
            </p>
          )}
        {scaleError.blockedDimensions.length > 0 && (
          <p>
            {t("scale.errors.blockedDimensions", {
              ns: "views/system",
              items: scaleError.blockedDimensions
                .map((item) => blockedDimensionText(t, item))
                .join(", "),
            })}
          </p>
        )}
        {scaleError.code === "lease_conflict" &&
          scaleError.currentEpoch !== undefined &&
          scaleError.currentEpoch !== null && (
            <p>
              {t("scale.errors.currentEpoch", {
                ns: "views/system",
                epoch: scaleError.currentEpoch,
              })}
            </p>
          )}
        {scaleError.requiredNodeId &&
          (scaleError.code === "placement_unavailable" ||
            scaleError.code === "placement_conflict") && (
            <p>
              {t("scale.errors.requiredNode", {
                ns: "views/system",
                nodeId: scaleError.requiredNodeId,
              })}
            </p>
          )}
        {scaleError.preferredNodeId &&
          (scaleError.code === "placement_unavailable" ||
            scaleError.code === "placement_conflict") && (
            <p>
              {t("scale.errors.preferredNode", {
                ns: "views/system",
                nodeId: scaleError.preferredNodeId,
              })}
            </p>
          )}
        {references.length > 0 && (
          <div className="grid gap-0.5">
            {references.map((item) => (
              <p key={item}>{item}</p>
            ))}
          </div>
        )}
        {(scaleError.code === "ssh_authentication_failed" ||
          scaleError.code === "remote_command_failed" ||
          scaleError.code === "deployment_command_failed" ||
          scaleError.code === "deployment_timeout") &&
          scaleError.message && (
            <p className="break-words text-xs">{scaleError.message}</p>
          )}
        {scaleError.code === "node_in_use" &&
          (scaleError.draining || scaleError.activeCameras.length > 0) && (
            <div className="grid gap-0.5">
              {scaleError.draining && (
                <p>{t("scale.errors.nodeDraining", { ns: "views/system" })}</p>
              )}
              {scaleError.activeCameras.length > 0 && (
                <p>
                  {t("scale.errors.activeCameras", {
                    ns: "views/system",
                    items: scaleError.activeCameras.join(", "),
                  })}
                </p>
              )}
            </div>
          )}
        {onReload && scaleError.code === "version_conflict" && (
          <div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className={cn("mt-1")}
              onClick={onReload}
            >
              {t("scale.management.reload", { ns: "views/system" })}
            </Button>
          </div>
        )}
      </AlertDescription>
    </Alert>
  );
}

export function backendFieldErrors(error: unknown): Record<string, string> {
  if (!(error instanceof ScaleApiError)) {
    return {};
  }
  const result: Record<string, string> = {};
  for (const item of error.fieldErrors) {
    result[item.path] = "invalid";
  }
  if (error.fieldPath && !result[error.fieldPath]) {
    result[error.fieldPath] = "invalid";
  }
  return result;
}
