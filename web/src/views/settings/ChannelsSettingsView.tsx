import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import { SettingsGroupCard } from "@/components/card/SettingsGroupCard";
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
import type { ChannelStatus } from "@/types/notificationChannels";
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

/**
 * Admin-only Channels settings page.
 *
 * Shows the channel status table and the `notification_channels` configuration
 * section. Per-camera notification channel selection stays on the Notifications
 * page.
 */
export default function ChannelsSettingsView(props: SettingsPageProps) {
  const { t } = useTranslation(["views/settings"]);
  const isAdmin = useIsAdmin();
  const { data: status, isLoading: statusLoading } = useSWR<
    Record<string, ChannelStatus>
  >(isAdmin ? "notification_channels/status" : null, {
    refreshInterval: 5000,
    revalidateOnFocus: false,
  });
  const channels = useMemo(
    () =>
      Object.values(status ?? {}).sort((left, right) =>
        left.name.localeCompare(right.name),
      ),
    [status],
  );

  if (!isAdmin) {
    return null;
  }

  return (
    <div
      data-testid="notification-channels-area"
      className="flex size-full flex-col md:pr-2"
    >
      <div className="w-full max-w-5xl space-y-6 pt-2">
        <div className="flex flex-col gap-0">
          <Heading as="h4" className="mb-2">
            {t("notificationChannels.area.title", {
              ns: "views/settings",
              defaultValue: "Channels",
            })}
          </Heading>
          <p className="text-sm text-muted-foreground">
            {t("notificationChannels.area.description", {
              ns: "views/settings",
              defaultValue:
                "Review channel availability and delivery status, and manage channel instances.",
            })}
          </p>
        </div>

        <SettingsGroupCard title={t("notificationChannels.status.title")}>
          <div className="space-y-4">
            <p className="max-w-3xl text-sm text-muted-foreground">
              {t("notificationChannels.status.description")}
            </p>

            {statusLoading && !status ? (
              <div className="flex h-24 items-center justify-center rounded-lg border border-border bg-background_alt">
                <ActivityIndicator />
              </div>
            ) : channels.length === 0 ? (
              <div className="flex h-24 items-center justify-center rounded-lg border border-border bg-background_alt px-4">
                <p className="text-center text-sm text-muted-foreground">
                  {t("notificationChannels.status.empty")}
                </p>
              </div>
            ) : (
              <div className="scrollbar-container overflow-hidden rounded-lg border border-border bg-background_alt">
                <div className="h-full overflow-auto">
                  <Table>
                    <TableHeader className="sticky top-0 bg-muted/50">
                      <TableRow>
                        <TableHead>
                          {t("notificationChannels.status.channel")}
                        </TableHead>
                        <TableHead>
                          {t("notificationChannels.status.kind")}
                        </TableHead>
                        <TableHead>
                          {t("notificationChannels.status.availability")}
                        </TableHead>
                        <TableHead>
                          {t("notificationChannels.status.queue")}
                        </TableHead>
                        <TableHead>
                          {t("notificationChannels.status.lastDelivery")}
                        </TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {channels.map((channel) => (
                        <TableRow key={channel.name} className="group">
                          <TableCell className="font-medium">
                            {channel.name}
                          </TableCell>
                          <TableCell>{channel.kind}</TableCell>
                          <TableCell className="align-top">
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
                                    {t(
                                      "notificationChannels.status.unavailable",
                                    )}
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
                          <TableCell className="align-top">
                            {t("notificationChannels.status.queueValue", {
                              pending: channel.pending,
                              queueSize: channel.queue_size,
                            })}
                          </TableCell>
                          <TableCell className="align-top">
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
                                      STATE_LABEL_KEYS[
                                        channel.last_delivery.state
                                      ] ?? channel.last_delivery.state,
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
                </div>
              </div>
            )}
          </div>
        </SettingsGroupCard>

        <SingleSectionPage
          {...props}
          sectionKey="notification_channels"
          level="global"
          showSaveButton={false}
          showOverrideIndicator={false}
        />
      </div>
    </div>
  );
}
