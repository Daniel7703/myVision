import { AnalysisField } from "@/components/overlay/AnalysisField";
import { Dialog, DialogContent, DialogTrigger } from "@/components/ui/dialog";
import { Drawer, DrawerContent, DrawerTrigger } from "@/components/ui/drawer";
import { useDateLocale } from "@/hooks/use-date-locale";
import { useTimeFormat } from "@/hooks/use-date-utils";
import { cn } from "@/lib/utils";
import { FrigateConfig } from "@/types/frigateConfig";
import { FastTriageStatus, ReviewSegment } from "@/types/review";
import { formatUnixTimestampToDateTime } from "@/utils/dateUtil";
import { normalizeFastTriageResult } from "@/utils/fastTriage";
import React, { useEffect, useRef, useState } from "react";
import { isDesktop } from "react-device-detect";
import { useTranslation } from "react-i18next";
import { LuShieldAlert } from "react-icons/lu";
import useSWR from "swr";

const REASON_KEYS: Record<string, string> = {
  no_descriptions_model: "reason.noDescriptionsModel",
  insufficient_frames: "reason.insufficientFrames",
  deadline_exceeded: "reason.deadlineExceeded",
  model_error: "reason.modelError",
  invalid_response: "reason.invalidResponse",
};

function statusLabelKey(status: FastTriageStatus): string {
  return `status.${status}`;
}

function StatusBadge({ status }: { status: FastTriageStatus }) {
  const { t } = useTranslation(["views/review"]);

  return (
    <span
      data-testid="fast-triage-status"
      className={cn(
        "rounded-full px-2 py-0.5 text-xs",
        status === "success"
          ? "bg-secondary text-primary"
          : "bg-muted text-muted-foreground",
      )}
    >
      {t(statusLabelKey(status))}
    </span>
  );
}

type FastTriageChipProps = {
  review: ReviewSegment;
  showTitle?: boolean;
};

export function FastTriageChip({
  review,
  showTitle = false,
}: FastTriageChipProps) {
  const { t } = useTranslation(["views/review"]);

  if (!review.data.fast_triage) {
    return null;
  }

  const result = normalizeFastTriageResult(review.data.fast_triage);
  const title =
    result.title ?? (result.titleKey ? t(result.titleKey) : undefined);
  const label =
    result.status === "success"
      ? result.needs_review
        ? showTitle && title
          ? title
          : t("chip.needsReview")
        : t("chip.noBehavior")
      : t(statusLabelKey(result.status));

  return (
    <div
      className="flex min-w-0 items-center gap-1.5 rounded bg-secondary/50 px-1.5 py-0.5 text-xs text-primary"
      data-testid="fast-triage-chip"
      data-status={result.status}
      data-needs-review={result.needs_review}
    >
      <LuShieldAlert className="size-3 shrink-0" />
      <span className="truncate">{label}</span>
    </div>
  );
}

type FastTriageSummaryChipProps = {
  review?: ReviewSegment;
};

/**
 * Fast triage title shown at the top of an alert video.
 *
 * The full GenAI summary title takes priority, so this chip renders only when
 * that title is absent and fast triage found something that needs review.
 */
export function FastTriageSummaryChip({ review }: FastTriageSummaryChipProps) {
  const { t } = useTranslation(["views/review"]);
  const normalized = review?.data.fast_triage
    ? normalizeFastTriageResult(review.data.fast_triage)
    : undefined;
  const hasSummaryTitle = Boolean(review?.data.metadata?.title);

  const title =
    normalized?.title ??
    (normalized?.titleKey ? t(normalized.titleKey) : undefined);

  if (
    !normalized ||
    normalized.status !== "success" ||
    !normalized.needs_review ||
    !title ||
    hasSummaryTitle
  ) {
    return null;
  }

  return (
    <div
      data-testid="fast-triage-video-title"
      className={cn(
        "absolute left-1/2 top-8 z-30 flex max-w-[90vw] -translate-x-[50%] cursor-pointer select-none items-center gap-2 rounded-full p-2 text-sm transition-all duration-500",
        isDesktop
          ? "bg-card text-primary"
          : "bg-secondary-foreground text-white",
      )}
    >
      <LuShieldAlert className="shrink-0" />
      <span className="truncate">{title}</span>
    </div>
  );
}

function FastTriageRiskLevel({ riskLevel }: { riskLevel: number }) {
  const { t } = useTranslation();

  if (riskLevel === 2) {
    return <>{t("riskLevel.serious", { ns: "views/events" })}</>;
  }

  if (riskLevel === 1) {
    return <>{t("riskLevel.suspicious", { ns: "views/events" })}</>;
  }

  return <>{t("riskLevel.none", { ns: "views/events" })}</>;
}

type FastTriageDialogProps = {
  review: ReviewSegment;
  onOpen?: (open: boolean) => void;
  children: React.ReactNode;
};

export function FastTriageDialog({
  review,
  onOpen,
  children,
}: FastTriageDialogProps) {
  const { t } = useTranslation(["views/review", "views/explore"]);
  const { data: config } = useSWR<FrigateConfig>("config");
  const locale = useDateLocale();
  const timeFormat = useTimeFormat(config);
  const [open, setOpen] = useState(false);
  const result = review.data.fast_triage
    ? normalizeFastTriageResult(review.data.fast_triage)
    : undefined;
  const Overlay = isDesktop ? Dialog : Drawer;
  const Trigger = isDesktop ? DialogTrigger : DrawerTrigger;
  const Content = isDesktop ? DialogContent : DrawerContent;

  const onOpenRef = useRef(onOpen);
  onOpenRef.current = onOpen;

  useEffect(() => {
    onOpenRef.current?.(open);
  }, [open]);

  if (!result) {
    return null;
  }

  const reasonKey = result.reason ? REASON_KEYS[result.reason] : undefined;
  const title =
    result.title ?? (result.titleKey ? t(result.titleKey) : undefined);
  const completedAt =
    result.generated_at &&
    Number.isFinite(result.generated_at) &&
    result.generated_at > 0
      ? result.generated_at
      : undefined;

  return (
    <Overlay open={open} onOpenChange={setOpen}>
      <Trigger asChild>
        <div className="min-w-0">{children}</div>
      </Trigger>
      <Content
        data-testid="fast-triage-dialog"
        className={cn(
          "gap-2",
          isDesktop
            ? "sm:rounded-lg md:rounded-2xl"
            : "mx-4 rounded-lg px-4 pb-4 md:rounded-2xl",
        )}
      >
        <div className="text-base font-medium">{t("title")}</div>

        {result.status === "success" ? (
          <>
            <AnalysisField
              label={t("details.title.label", { ns: "views/explore" })}
              testId="fast-triage-title"
            >
              {title ?? t("noBehaviorTitle")}
            </AnalysisField>
            <AnalysisField
              label={t("details.description.label", { ns: "views/explore" })}
              testId="fast-triage-description"
            >
              {result.description ?? t("noBehavior")}
            </AnalysisField>
            <AnalysisField
              label={t("details.score.label", { ns: "views/explore" })}
              testId="fast-triage-score"
            >
              {Math.round(result.score * 100)}%
            </AnalysisField>
            <AnalysisField
              label={t("concerns.label", { ns: "views/explore" })}
              testId="fast-triage-risk-level"
            >
              <FastTriageRiskLevel riskLevel={result.risk_level} />
            </AnalysisField>
          </>
        ) : (
          <>
            <AnalysisField label={t("dialog.status")}>
              <StatusBadge status={result.status} />
            </AnalysisField>
            <AnalysisField
              label={t("dialog.details")}
              testId="fast-triage-details"
            >
              <div className="text-muted-foreground">
                {t(`statusDescription.${result.status}`)}
              </div>
            </AnalysisField>
            {reasonKey && (
              <AnalysisField label={t("dialog.reason")}>
                <div className="text-xs text-muted-foreground">
                  {t(reasonKey)}
                </div>
              </AnalysisField>
            )}
          </>
        )}

        {completedAt && (
          <AnalysisField
            label={t("dialog.completedAt")}
            testId="fast-triage-completed-at"
          >
            {formatUnixTimestampToDateTime(completedAt, {
              timezone: config?.ui.timezone,
              date_style: "medium",
              time_style: "medium",
              time_format: timeFormat,
              locale,
            })}
          </AnalysisField>
        )}

        <div className="text-xs text-muted-foreground">
          {t("metadata", { frames: result.frames })}
        </div>
      </Content>
    </Overlay>
  );
}
