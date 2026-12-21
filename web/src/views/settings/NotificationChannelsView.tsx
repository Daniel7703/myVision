import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import { Badge } from "@/components/ui/badge";
import Heading from "@/components/ui/heading";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { useIsAdmin } from "@/hooks/use-is-admin";
import type {
  ChannelKindInfo,
  ChannelStatus,
} from "@/types/notificationChannels";
import {
  SingleSectionPage,
  type SettingsPageProps,
} from "@/views/settings/SingleSectionPage";

const STATE_LABEL_KEYS: Record<string, string> = {
  queued: "notificationChannels.state.queued",
  sent: "notificationChannels.state.sent",
  retrying: "notificationChannels.state.retrying",
  failed: "notificationChannels.state.failed",
};

const ACTION_LABEL_KEYS: Record<string, string> = {
  send_text: "notificationChannels.action.send_text",
  send_attachment: "notificationChannels.action.send_attachment",
  reply: "notificationChannels.action.reply",
  react: "notificationChannels.action.react",
};

function formatMegabytes(bytes: number): string {
  return (bytes / (1024 * 1024)).toFixed(1);
}

export default function NotificationChannelsView(props: SettingsPageProps) {
  const { t } = useTranslation(["views/settings"]);
  const isAdmin = useIsAdmin();
  const { data: status, isLoading: statusLoading } = useSWR<
    Record<string, ChannelStatus>
  >(isAdmin ? "notification_channels/status" : null, {
    refreshInterval: 5000,
    revalidateOnFocus: false,
  });
  const { data: kinds } = useSWR<ChannelKindInfo[]>(
    isAdmin ? "notification_channels/kinds" : null,
    { revalidateOnFocus: false },
  );

  const channels = useMemo(
    () =>
      Object.values(status ?? {}).sort((left, right) =>
        left.name.localeCompare(right.name),
      ),
    [status],
  );

  // channel configuration, credentials and status are admin only, so a
  // non-admin never sees this block, not even by opening its page directly
  if (!isAdmin) {
    return null;
  }

  return (
    <div className="flex size-full flex-col gap-6 lg:pr-2">
      <div className="flex flex-col gap-2">
        <Heading as="h4">{t("notificationChannels.status.title")}</Heading>
        <div className="text-sm text-muted-foreground">
          {t("notificationChannels.status.description")}
        </div>
      </div>

      {statusLoading && !status ? (
        <ActivityIndicator />
      ) : channels.length === 0 ? (
        <div className="text-sm text-muted-foreground">
          {t("notificationChannels.status.empty")}
        </div>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t("notificationChannels.status.channel")}</TableHead>
              <TableHead>{t("notificationChannels.status.kind")}</TableHead>
              <TableHead>
                {t("notificationChannels.status.availability")}
              </TableHead>
              <TableHead>{t("notificationChannels.status.queue")}</TableHead>
              <TableHead>
                {t("notificationChannels.status.lastDelivery")}
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {channels.map((channel) => (
              <TableRow key={channel.name}>
                <TableCell className="font-medium">{channel.name}</TableCell>
                <TableCell>{channel.kind}</TableCell>
                <TableCell>
                  <div className="flex flex-col gap-1">
                    <div>
                      {!channel.enabled ? (
                        <Badge variant="secondary">
                          {t("notificationChannels.status.disabled")}
                        </Badge>
                      ) : channel.available ? (
                        <Badge>
                          {t("notificationChannels.status.available")}
                        </Badge>
                      ) : (
                        <Badge variant="destructive">
                          {t("notificationChannels.status.unavailable")}
                        </Badge>
                      )}
                    </div>
                    {channel.unavailable_reason && (
                      <div className="text-xs text-muted-foreground">
                        {channel.unavailable_reason}
                      </div>
                    )}
                  </div>
                </TableCell>
                <TableCell>
                  {t("notificationChannels.status.queueValue", {
                    pending: channel.pending,
                    queueSize: channel.queue_size,
                  })}
                </TableCell>
                <TableCell>
                  {channel.last_delivery ? (
                    <div className="flex flex-col gap-1">
                      <div>
                        <Badge
                          variant={
                            channel.last_delivery.state === "failed"
                              ? "destructive"
                              : "secondary"
                          }
                        >
                          {t(
                            STATE_LABEL_KEYS[channel.last_delivery.state] ??
                              channel.last_delivery.state,
                          )}
                        </Badge>
                      </div>
                      <div className="text-xs text-muted-foreground">
                        {t("notificationChannels.status.attempts", {
                          attempts: channel.last_delivery.attempts,
                          maxAttempts: channel.max_attempts,
                        })}
                      </div>
                      {channel.last_delivery.reason && (
                        <div className="text-xs text-muted-foreground">
                          {t("notificationChannels.status.reason", {
                            reason: channel.last_delivery.reason,
                          })}
                        </div>
                      )}
                    </div>
                  ) : (
                    <span className="text-sm text-muted-foreground">
                      {t("notificationChannels.status.noDelivery")}
                    </span>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}

      <div className="flex flex-col gap-2">
        <Heading as="h4">{t("notificationChannels.kinds.title")}</Heading>
        <div className="text-sm text-muted-foreground">
          {t("notificationChannels.kinds.description")}
        </div>
      </div>

      {(kinds ?? []).map((kind) => (
        <div
          key={kind.name}
          className="flex flex-col gap-2 rounded-md border p-4"
        >
          <div className="flex flex-col">
            <span className="font-medium">{kind.name}</span>
            <span className="text-sm text-muted-foreground">
              {kind.description}
            </span>
          </div>
          <div className="text-sm">
            <span className="font-medium">
              {t("notificationChannels.kinds.actions")}
            </span>
            {": "}
            {kind.actions
              .map((action) => t(ACTION_LABEL_KEYS[action] ?? action))
              .join(", ")}
          </div>
          <div className="text-sm">
            <span className="font-medium">
              {t("notificationChannels.kinds.credentials")}
            </span>
            {": "}
            {kind.credential_fields.map((field) => field.name).join(", ")}
          </div>
          <div className="text-sm">
            <span className="font-medium">
              {t("notificationChannels.kinds.components")}
            </span>
            {": "}
            {kind.platform_requirements.required_components.length === 0
              ? t("notificationChannels.kinds.noComponents")
              : kind.platform_requirements.required_components
                  .map((component) => component.name)
                  .join(", ")}
          </div>
          <div className="text-sm">
            <span className="font-medium">
              {t("notificationChannels.kinds.attachmentLimits")}
            </span>
            {": "}
            {t("notificationChannels.kinds.maxSize", {
              size: formatMegabytes(kind.attachment_limits.max_size_bytes),
            })}
            {", "}
            {t("notificationChannels.kinds.formats", {
              formats: kind.attachment_limits.formats.join(", "),
            })}
          </div>
        </div>
      ))}

      <SingleSectionPage
        sectionKey="notification_channels"
        level="global"
        {...props}
      />
    </div>
  );
}
