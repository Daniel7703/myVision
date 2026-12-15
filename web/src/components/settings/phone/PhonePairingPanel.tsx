import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { LuCopy, LuExternalLink } from "react-icons/lu";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { formatUnixTimestampToDateTime } from "@/utils/dateUtil";
import type {
  PhoneCameraPairingResponse,
  PhoneCameraPairingUrlOption,
} from "@/types/phoneCamera";
import PhoneCameraLimits from "./PhoneCameraLimits";
import {
  baseUrlFromPairingUrl,
  isLoopbackHostname,
  isSecurePairingUrl,
  pairingLink,
} from "./phoneUtils";

type PhonePairingPanelProps = {
  pairing: PhoneCameraPairingResponse;
  onDone: () => void;
  onManage?: () => void;
  doneLabel?: string;
  manageLabel?: string;
  showLimits?: boolean;
};

function PairingAddressLabel({
  source,
}: {
  source: PhoneCameraPairingUrlOption["source"];
}) {
  const { t } = useTranslation(["views/settings"]);

  switch (source) {
    case "public_url":
      return t("phoneCamera.pairingAddress.source.public_url");
    case "request":
      return t("phoneCamera.pairingAddress.source.request");
    case "interface":
      return t("phoneCamera.pairingAddress.source.interface");
    default:
      return source;
  }
}

export default function PhonePairingPanel({
  pairing,
  onDone,
  onManage,
  doneLabel,
  manageLabel,
  showLimits = true,
}: PhonePairingPanelProps) {
  const { t } = useTranslation(["views/settings"]);
  const [selectedUrl, setSelectedUrl] = useState<string | null>(null);
  const [manualBase, setManualBase] = useState("");
  const [manualError, setManualError] = useState("");
  const [usingManual, setUsingManual] = useState(false);

  const handleCopy = useCallback(
    async (text: string) => {
      try {
        await navigator.clipboard.writeText(text);
        toast.success(t("phoneCamera.copied"));
      } catch {
        toast.error(t("phoneCamera.copyError"));
      }
    },
    [t],
  );

  const options = pairing.pairing_url_options ?? [];
  const hasUrlMetadata =
    pairing.pairing_url_status !== undefined ||
    pairing.pairing_url_options !== undefined;
  const currentHostIsLoopback = isLoopbackHostname(window.location.hostname);
  const selectedOption =
    options.find((option) => option.url === selectedUrl) ??
    options.find((option) => option.url === pairing.pairing_url) ??
    options[0];
  const activeUrl = selectedUrl
    ? options.find((option) => option.url === selectedUrl)?.url
    : (pairing.pairing_url ?? selectedOption?.url);
  const initialBase = activeUrl ? baseUrlFromPairingUrl(activeUrl) : "";
  const manualBaseValue = manualBase || initialBase || "";
  const hasCandidate = usingManual || Boolean(activeUrl) || !hasUrlMetadata;
  const link = !hasCandidate
    ? ""
    : usingManual
      ? pairingLink(
          pairing.camera.camera,
          pairing.pairing_code,
          manualBaseValue,
        )
      : (activeUrl ?? pairingLink(pairing.camera.camera, pairing.pairing_code));
  const linkIsSecure = isSecurePairingUrl(link);
  const linkHasLoopbackHost = (() => {
    try {
      return isLoopbackHostname(new URL(link).hostname);
    } catch {
      return true;
    }
  })();
  const canUseLink = linkIsSecure && !linkHasLoopbackHost;
  const showManualAddress = usingManual || !hasUrlMetadata || !canUseLink;
  const showAddressPicker = options.length > 1;
  const showNoUsableOption = !link;

  const handleApplyManual = useCallback(() => {
    const value = manualBaseValue.trim();
    try {
      const parsed = new URL(value);
      if (parsed.protocol !== "https:" || isLoopbackHostname(parsed.hostname)) {
        throw new Error("invalid pairing base URL");
      }
      setUsingManual(true);
      setManualError("");
    } catch {
      setManualError(t("phoneCamera.pairingAddress.manualInvalid"));
    }
  }, [manualBaseValue, t]);

  const hint = (() => {
    if (usingManual && canUseLink) {
      return t("phoneCamera.pairingAddress.readyHint");
    }
    if (!hasUrlMetadata) {
      return currentHostIsLoopback
        ? t("phoneCamera.pairingAddress.legacyHint")
        : "";
    }
    if (!link) {
      return t("phoneCamera.pairingAddress.unavailableHint");
    }
    if (!linkIsSecure) {
      return `${t("phoneCamera.pairingAddress.insecureHint")} ${t(
        "phoneCamera.pairingAddress.detectedHint",
      )}`;
    }
    return t("phoneCamera.pairingAddress.readyHint");
  })();

  return (
    <div className="space-y-4" data-testid="phone-pairing-panel">
      <div>
        <h3 className="font-medium">{t("phoneCamera.pairingTitle")}</h3>
        <p className="text-sm text-muted-foreground">
          {t("phoneCamera.pairingDescription")}
        </p>
      </div>

      <div className="space-y-2 rounded-lg bg-secondary p-4">
        <p className="text-sm text-muted-foreground">
          {t("phoneCamera.pairingCode")}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <code className="text-2xl font-semibold tracking-[0.2em]">
            {pairing.pairing_code}
          </code>
          <Button
            size="sm"
            variant="outline"
            className="flex items-center gap-1"
            onClick={() => handleCopy(pairing.pairing_code)}
          >
            <LuCopy className="h-4 w-4" />
            {t("phoneCamera.copyCode")}
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">
          {t("phoneCamera.pairingCodeExpires", {
            time: formatUnixTimestampToDateTime(pairing.pairing_expires_at),
          })}
        </p>
      </div>

      <div className="space-y-2">
        <p className="text-sm text-muted-foreground">
          {t("phoneCamera.pairingLink")}
        </p>

        {showAddressPicker && (
          <div className="space-y-1">
            <label
              className="text-sm text-muted-foreground"
              htmlFor="phone-pairing-address"
            >
              {t("phoneCamera.pairingAddress.label")}
            </label>
            <select
              id="phone-pairing-address"
              className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
              value={selectedOption?.url ?? ""}
              onChange={(event) => {
                setSelectedUrl(event.target.value);
                setManualBase("");
                setUsingManual(false);
                setManualError("");
              }}
            >
              {options.map((option) => (
                <option key={option.url} value={option.url}>
                  <PairingAddressLabel source={option.source} /> - {option.url}
                </option>
              ))}
            </select>
          </div>
        )}

        {showNoUsableOption ? (
          <p className="text-sm text-muted-foreground">
            {t("phoneCamera.pairingAddress.noUsableOption")}
          </p>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <code className="min-w-0 flex-1 break-all rounded bg-secondary p-2 text-xs">
              {link}
            </code>
            <Button
              size="sm"
              variant="outline"
              className="flex items-center gap-1"
              disabled={!canUseLink}
              onClick={() => handleCopy(link)}
            >
              <LuCopy className="h-4 w-4" />
              {t("phoneCamera.copyLink")}
            </Button>
          </div>
        )}

        {hint && (
          <p
            className={
              canUseLink
                ? "text-xs text-muted-foreground"
                : "text-xs text-amber-600 dark:text-amber-500"
            }
          >
            {hint}
          </p>
        )}

        {showManualAddress && (
          <div className="space-y-1">
            <label
              className="text-sm text-muted-foreground"
              htmlFor="phone-pairing-base-url"
            >
              {t("phoneCamera.pairingAddress.manualLabel")}
            </label>
            <div className="flex flex-wrap items-center gap-2">
              <Input
                id="phone-pairing-base-url"
                type="url"
                className="min-w-0 flex-1"
                placeholder={t("phoneCamera.pairingAddress.manualPlaceholder")}
                value={manualBaseValue}
                aria-invalid={manualError ? "true" : undefined}
                onChange={(event) => {
                  setManualBase(event.target.value);
                  setUsingManual(false);
                  setManualError("");
                }}
              />
              <Button size="sm" variant="outline" onClick={handleApplyManual}>
                {t("phoneCamera.pairingAddress.manualApply")}
              </Button>
            </div>
            {manualError && (
              <p className="text-xs text-destructive">{manualError}</p>
            )}
          </div>
        )}
      </div>

      <Button
        variant="select"
        className="flex items-center gap-2"
        disabled={!canUseLink}
        onClick={() => window.open(link, "_blank", "noopener,noreferrer")}
      >
        <LuExternalLink className="h-4 w-4" />
        {t("phoneCamera.openPairingPage")}
      </Button>

      {showLimits && <PhoneCameraLimits />}

      <div className="flex justify-end gap-2">
        {onManage && (
          <Button variant="ghost" onClick={onManage}>
            {manageLabel ?? t("phoneCamera.manage")}
          </Button>
        )}
        <Button variant="select" onClick={onDone}>
          {doneLabel ?? t("phoneCamera.done")}
        </Button>
      </div>
    </div>
  );
}
