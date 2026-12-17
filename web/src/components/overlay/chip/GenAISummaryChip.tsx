import { AnalysisField } from "@/components/overlay/AnalysisField";
import { Dialog, DialogContent, DialogTrigger } from "@/components/ui/dialog";
import { Drawer, DrawerContent, DrawerTrigger } from "@/components/ui/drawer";
import { useDateLocale } from "@/hooks/use-date-locale";
import { useTimeFormat } from "@/hooks/use-date-utils";
import { cn } from "@/lib/utils";
import { FrigateConfig } from "@/types/frigateConfig";
import {
  ReviewSegment,
  ThreatLevel,
  THREAT_LEVEL_LABELS,
} from "@/types/review";
import { formatUnixTimestampToDateTime } from "@/utils/dateUtil";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { isDesktop } from "react-device-detect";
import { useTranslation } from "react-i18next";
import { MdAutoAwesome } from "react-icons/md";
import useSWR from "swr";

type GenAISummaryChipProps = {
  review?: ReviewSegment;
};
export function GenAISummaryChip({ review }: GenAISummaryChipProps) {
  const [isVisible, setIsVisible] = useState(false);

  useEffect(() => {
    setIsVisible(review?.data?.metadata != undefined);
  }, [review]);

  return (
    <div
      className={cn(
        "absolute left-1/2 top-8 z-30 flex max-w-[90vw] -translate-x-[50%] cursor-pointer select-none items-center gap-2 rounded-full p-2 text-sm transition-all duration-500",
        isVisible ? "translate-y-0 opacity-100" : "-translate-y-4 opacity-0",
        isDesktop
          ? "bg-card text-primary"
          : "bg-secondary-foreground text-white",
      )}
    >
      <MdAutoAwesome className="shrink-0" />
      <span className="truncate">{review?.data.metadata?.title}</span>
    </div>
  );
}

type GenAISummaryDialogProps = {
  review?: ReviewSegment;
  onOpen?: (open: boolean) => void;
  children: React.ReactNode;
};
export function GenAISummaryDialog({
  review,
  onOpen,
  children,
}: GenAISummaryDialogProps) {
  const { t } = useTranslation(["views/explore"]);
  const { data: config } = useSWR<FrigateConfig>("config");
  const locale = useDateLocale();
  const timeFormat = useTimeFormat(config);

  // data

  const aiAnalysis = useMemo(() => review?.data?.metadata, [review]);
  const completedAt =
    aiAnalysis?.generated_at &&
    Number.isFinite(aiAnalysis.generated_at) &&
    aiAnalysis.generated_at > 0
      ? aiAnalysis.generated_at
      : undefined;
  const aiThreatLevel = useMemo(() => {
    if (
      !aiAnalysis ||
      (!aiAnalysis.potential_threat_level && !aiAnalysis.other_concerns)
    ) {
      return t("riskLevel.none", { ns: "views/events" });
    }

    let concerns = "";
    const threatLevel = aiAnalysis.potential_threat_level ?? 0;

    if (threatLevel > 0) {
      let label: string;

      switch (threatLevel) {
        case ThreatLevel.NEEDS_REVIEW:
          label = t("riskLevel.suspicious", { ns: "views/events" });
          break;
        case ThreatLevel.SECURITY_CONCERN:
          label = t("riskLevel.serious", { ns: "views/events" });
          break;
        default:
          label =
            THREAT_LEVEL_LABELS[threatLevel as ThreatLevel] ||
            t("details.unknown", { ns: "views/classificationModel" });
      }
      concerns = `• ${label}\n`;
    }

    (aiAnalysis.other_concerns ?? []).forEach((c) => {
      concerns += `• ${c}\n`;
    });

    return concerns || t("riskLevel.none", { ns: "views/events" });
  }, [aiAnalysis, t]);

  // layout

  const [open, setOpen] = useState(false);
  const Overlay = isDesktop ? Dialog : Drawer;
  const Trigger = isDesktop ? DialogTrigger : DrawerTrigger;
  const Content = isDesktop ? DialogContent : DrawerContent;

  const onOpenRef = useRef(onOpen);
  onOpenRef.current = onOpen;

  useEffect(() => {
    onOpenRef.current?.(open);
  }, [open]);

  if (!aiAnalysis) {
    return null;
  }

  return (
    <Overlay open={open} onOpenChange={setOpen}>
      <Trigger asChild>
        <div className="min-w-0">{children}</div>
      </Trigger>
      <Content
        className={cn(
          "gap-2",
          isDesktop
            ? "sm:rounded-lg md:rounded-2xl"
            : "mx-4 rounded-lg px-4 pb-4 md:rounded-2xl",
        )}
      >
        <div className="text-base font-medium">{t("aiAnalysis.title")}</div>
        <AnalysisField label={t("details.title.label")}>
          {aiAnalysis.title}
        </AnalysisField>
        <AnalysisField label={t("details.description.label")}>
          {aiAnalysis.scene}
        </AnalysisField>
        <AnalysisField label={t("details.score.label")}>
          {aiAnalysis.confidence * 100}%
        </AnalysisField>
        <AnalysisField label={t("concerns.label")}>
          {aiThreatLevel}
        </AnalysisField>
        {completedAt && (
          <AnalysisField
            label={t("aiAnalysis.completedAt")}
            testId="genai-summary-completed-at"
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
      </Content>
    </Overlay>
  );
}
