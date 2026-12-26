import { useCallback } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import Heading from "@/components/ui/heading";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import type { FramePrivacyStatus as FramePrivacyStatusPayload } from "@/types/framePrivacy";
import type { SectionRendererProps } from "./registry";

// Reason sentences the backend sends with an untransformable path, mapped to
// their translation keys. A reason that is not listed here is shown as the
// backend wrote it.
const REASON_KEYS: Record<string, string> = {
  "the restream is served by go2rtc and does not pass through in-process frame processing":
    "framePrivacy.reason.go2rtcRestream",
  "a share delivers a link to the recording player, which is served from recordings and does not pass through in-process frame processing":
    "framePrivacy.reason.sharedLink",
  "the birdseye frame is composed in the output process from the raw camera frames and never passes the transform stage":
    "framePrivacy.reason.birdseyeLatestFrame",
  "the low frame rate preview recorder writes its own still frames and encodes the preview clips from them, so they never pass the transform stage":
    "framePrivacy.reason.previewRecorder",
  "the event thumbnail is made from the frame cached for the tracked object and stored with the event, so it never passes the transform stage":
    "framePrivacy.reason.eventThumbnail",
  "the review thumbnail is written to disk by the review maintainer and served from stored media, so it never passes the transform stage":
    "framePrivacy.reason.reviewThumbnail",
  "the snapshot is extracted from a stored recording file, so the endpoint never passes the transform stage":
    "framePrivacy.reason.recordingsSnapshot",
};

/**
 * Status area of the frame privacy section.
 *
 * The global page lists the output paths that never pass the transform stage.
 * Neither page shows per-camera status cards.
 */
export default function FramePrivacyStatus({
  formContext,
}: SectionRendererProps) {
  const level = formContext?.level;
  const configNamespace =
    formContext?.i18nNamespace ??
    (level === "camera" ? "config/cameras" : "config/global");
  const { t } = useTranslation(["views/settings", "common", configNamespace]);
  const { data, isLoading, error } = useSWR<FramePrivacyStatusPayload>(
    level !== "camera" ? "frame_privacy" : null,
    { refreshInterval: 10000 },
  );

  const reasonText = useCallback(
    (reason: string) => {
      const key = REASON_KEYS[reason];
      return key ? t(key, { defaultValue: reason }) : reason;
    },
    [t],
  );

  if (level === "camera") {
    return null;
  }

  if (isLoading) {
    return (
      <div className="flex h-40 items-center justify-center">
        <ActivityIndicator />
      </div>
    );
  }

  if (error || !data) {
    return (
      <p className="text-sm text-destructive">
        {t("framePrivacy.statusUnavailable")}
      </p>
    );
  }

  return (
    <div
      className="flex w-full flex-col space-y-4"
      data-frame-privacy-status={level ?? "global"}
    >
      <Card>
        <CardContent className="space-y-3 p-4">
          <Heading as="h3">
            {t("framePrivacy.untransformablePaths.title")}
          </Heading>
          <p className="text-sm text-muted-foreground">
            {t("framePrivacy.untransformablePaths.hint")}
          </p>
          {(data.untransformable_paths ?? []).map((entry) => (
            <div key={entry.path} className="space-y-1">
              <div className="flex items-center gap-2">
                <span className="font-medium">
                  {t(`framePrivacy.untransformablePath.${entry.path}`)}
                </span>
                <Badge variant="destructive">
                  {t("framePrivacy.state.untransformable")}
                </Badge>
              </div>
              <p className="pl-4 text-sm text-muted-foreground">
                {reasonText(entry.reason)}
              </p>
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
