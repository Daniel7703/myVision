import ActivityIndicator from "@/components/indicators/activity-indicator";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Form,
  FormControl,
  FormDescription,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { Switch } from "@/components/ui/switch";
import { StatusBarMessagesContext } from "@/context/statusbar-context";
import { FrigateConfig } from "@/types/frigateConfig";
import { zodResolver } from "@hookform/resolvers/zod";
import axios from "axios";
import {
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useForm } from "react-hook-form";
import { LuCheck, LuChevronDown, LuExternalLink, LuX } from "react-icons/lu";
import { ConfigFieldMessage } from "../ConfigFieldMessage";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import useSWR from "swr";
import { z } from "zod";
import {
  useNotifications,
  useNotificationSuspend,
  useNotificationTest,
  useNotificationTestResult,
} from "@/api/ws";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { formatUnixTimestampToDateTime } from "@/utils/dateUtil";
import { use24HourTime } from "@/hooks/use-date-utils";
import { useTranslation } from "react-i18next";
import { useDateLocale } from "@/hooks/use-date-locale";
import { useDocDomain } from "@/hooks/use-doc-domain";
import { isPWA } from "@/utils/isPWA";
import { isIOS } from "react-device-detect";
import { CameraNameLabel } from "@/components/camera/FriendlyNameLabel";
import CustomSuspensionDialog from "@/components/overlay/dialog/CustomSuspensionDialog";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { cn } from "@/lib/utils";
import cloneDeep from "lodash/cloneDeep";
import isEqual from "lodash/isEqual";
import set from "lodash/set";
import type {
  ConfigFormContext,
  ConfigSectionData,
  JsonObject,
} from "@/types/configForm";
import type { ChannelStatus } from "@/types/notificationChannels";
import {
  WEB_PUSH_CHANNEL,
  buildCameraChannelSection,
  isEveryChannelSelected,
  readChannelSelection,
  selectAllChannels,
  toggleChannelSelection,
  type ChannelSelection,
} from "@/utils/notificationChannels";
import { isReplayCamera } from "@/utils/cameraUtil";
import type { SectionRendererProps } from "./registry";

const NOTIFICATION_SERVICE_WORKER = "/notifications-worker.js";
import {
  SettingsGroupCard,
  SPLIT_ROW_CLASS_NAME,
  CONTROL_COLUMN_CLASS_NAME,
} from "@/components/card/SettingsGroupCard";

/** One selectable entry of the per-camera channel column. */
type ChannelOption = {
  name: string;
  label: string;
  /** Whether the channel may be selected. */
  selectable: boolean;
  /** Label of the state that keeps the channel from being selected. */
  stateLabel?: string;
  /** Readable reason shown while the channel cannot be selected. */
  reason?: string;
};

export default function NotificationsSettingsExtras({
  formContext,
}: SectionRendererProps) {
  const { t } = useTranslation(["views/settings", "common", "config/global"]);
  const { getLocaleDocUrl } = useDocDomain();

  // roles
  const isAdmin = useIsAdmin();

  // status bar
  const { addMessage, removeMessage } = useContext(StatusBarMessagesContext)!;

  // config
  const { data: config } = useSWR<FrigateConfig>("config", {
    revalidateOnFocus: false,
  });

  // channel status is admin only, so a non-admin never requests it
  const { data: channelStatus } = useSWR<Record<string, ChannelStatus>>(
    isAdmin ? "notification_channels/status" : null,
    { refreshInterval: 5000, revalidateOnFocus: false },
  );

  const allCameras = useMemo(() => {
    if (!config) {
      return [];
    }

    return Object.values(config.cameras)
      .sort((aConf, bConf) => aConf.ui.order - bConf.ui.order)
      .filter((c) => c.enabled_in_config && !isReplayCamera(c.name));
  }, [config]);

  const { send: sendTestNotification } = useNotificationTest();
  const { payload: testResult } = useNotificationTestResult();
  const testPendingRef = useRef(false);

  // A test sends a browser push and the text "Test notification" to every
  // channel the notification_test route rules select, so the toast says what
  // was requested and where it should appear.
  const testChannelNames = useMemo(() => {
    const channels = (
      config as
        | (FrigateConfig & {
            notification_channels?: {
              channels?: Record<string, unknown>;
              routes?: { notification_test?: { channel: string }[] };
            };
          })
        | undefined
    )?.notification_channels;
    const configured = Object.keys(channels?.channels ?? {});
    const routed = (channels?.routes?.notification_test ?? [])
      .map((rule) => rule.channel)
      .filter((name) => configured.includes(name));

    return { configured, routed };
  }, [config]);

  const handleTestNotification = useCallback(() => {
    testPendingRef.current = true;
    sendTestNotification("notification_test");

    if (testChannelNames.routed.length > 0) {
      toast.info(
        t("notification.testRequestedWithChannels", {
          channels: testChannelNames.routed.join(", "),
        }),
      );
    } else if (testChannelNames.configured.length > 0) {
      toast.info(t("notification.testRequestedNoRoute"));
    } else {
      toast.info(t("notification.testRequestedNoChannels"));
    }
  }, [sendTestNotification, t, testChannelNames]);

  useEffect(() => {
    if (!testPendingRef.current || !testResult) {
      return;
    }

    if (testResult.status === "queued") {
      return;
    }

    testPendingRef.current = false;

    if (testResult.status === "sent") {
      toast.success(
        t("notification.testPushSent", { devices: testResult.devices }),
      );
    } else if (testResult.status === "failed") {
      toast.error(
        t("notification.testPushFailed", {
          error: testResult.error ?? t("notification.testPushUnknownError"),
        }),
      );
    } else if (testResult.status === "no_devices") {
      toast.warning(t("notification.testPushNoDevices"));
    } else if (testResult.status === "not_configured") {
      toast.warning(t("notification.testPushNotConfigured"));
    }
  }, [t, testResult]);

  // notification state
  const [registration, setRegistration] =
    useState<ServiceWorkerRegistration | null>();

  useEffect(() => {
    if (!("Notification" in window) || !window.isSecureContext) {
      return;
    }
    navigator.serviceWorker
      .getRegistration(NOTIFICATION_SERVICE_WORKER)
      .then((worker) => {
        if (worker) {
          // Trigger a check for an updated service worker script
          worker.update().catch(() => {});
          setRegistration(worker);
        } else {
          setRegistration(null);
        }
      })
      .catch(() => {
        setRegistration(null);
      });
  }, []);

  // form
  const formSchema = z.object({
    allEnabled: z.boolean(),
    email: z.string(),
  });

  const pendingDataBySection = useMemo(
    () => formContext?.pendingDataBySection ?? {},
    [formContext?.pendingDataBySection],
  );

  const defaultValues = useMemo(() => {
    const formData = formContext?.formData as JsonObject | undefined;
    const enabledValue =
      typeof formData?.enabled === "boolean"
        ? formData.enabled
        : (config?.notifications.enabled ?? false);
    const emailValue =
      typeof formData?.email === "string"
        ? formData.email
        : (config?.notifications.email ?? "");

    return {
      allEnabled: Boolean(enabledValue),
      email: typeof emailValue === "string" ? emailValue : "",
    };
  }, [
    config?.notifications.email,
    config?.notifications.enabled,
    formContext?.formData,
  ]);

  const form = useForm<z.infer<typeof formSchema>>({
    resolver: zodResolver(formSchema),
    mode: "onChange",
    defaultValues,
  });

  const watchAllEnabled = form.watch("allEnabled");
  const watchEmail = form.watch("email");

  const resetFormState = useCallback(
    (values: z.infer<typeof formSchema>) => {
      form.reset(values);
    },
    [form],
  );

  // pending changes sync (Undo All / Save All)
  const hasPendingNotifications = useMemo(
    () =>
      Object.keys(pendingDataBySection).some(
        (key) => key === "notifications" || key.endsWith("::notifications"),
      ),
    [pendingDataBySection],
  );
  const hasPendingNotificationsRef = useRef(hasPendingNotifications);

  useEffect(() => {
    if (!config || form.formState.isDirty || hasPendingNotifications) {
      return;
    }
    resetFormState(defaultValues);
  }, [
    config,
    defaultValues,
    form.formState.isDirty,
    hasPendingNotifications,
    resetFormState,
  ]);

  useEffect(() => {
    const hadPending = hasPendingNotificationsRef.current;
    hasPendingNotificationsRef.current = hasPendingNotifications;

    if (hadPending && !hasPendingNotifications) {
      resetFormState(defaultValues);
    }
  }, [hasPendingNotifications, defaultValues, resetFormState]);

  // This card only writes the global notifications section. Camera level
  // settings stay on the camera page.
  useEffect(() => {
    if (!formContext?.onFormDataChange) {
      return;
    }
    const baseData =
      (formContext.formData as JsonObject | undefined) ??
      (config?.notifications as JsonObject | undefined);
    if (!baseData) {
      return;
    }
    const nextData = cloneDeep(baseData);
    const normalizedEmail = watchEmail?.trim() ? watchEmail : null;
    set(nextData, "enabled", Boolean(watchAllEnabled));
    set(nextData, "email", normalizedEmail);
    formContext.onFormDataChange(nextData as ConfigSectionData);
  }, [config, formContext, watchAllEnabled, watchEmail]);

  const anyCameraNotificationsEnabled = useMemo(
    () =>
      config &&
      Object.values(config.cameras).some(
        (c) =>
          c.enabled_in_config &&
          !isReplayCamera(c.name) &&
          c.notifications &&
          c.notifications.enabled_in_config,
      ),
    [config],
  );

  const shouldFetchPubKey = Boolean(
    config &&
    (config.notifications?.enabled || anyCameraNotificationsEnabled) &&
    (watchAllEnabled || anyCameraNotificationsEnabled),
  );

  const { data: publicKey } = useSWR(
    shouldFetchPubKey ? "notifications/pubkey" : null,
    { revalidateOnFocus: false },
  );

  const subscribeToNotifications = useCallback(
    (workerRegistration: ServiceWorkerRegistration) => {
      if (!workerRegistration) {
        return;
      }

      addMessage(
        "notification_settings",
        t("notification.unsavedRegistrations"),
        undefined,
        "registration",
      );

      workerRegistration.pushManager
        .subscribe({
          userVisibleOnly: true,
          applicationServerKey: publicKey,
        })
        .then((pushSubscription) => {
          axios
            .post("notifications/register", {
              sub: pushSubscription,
            })
            .then(() => {
              toast.success(t("notification.toast.success.registered"), {
                position: "top-center",
              });
            })
            .catch(() => {
              toast.error(t("notification.toast.error.registerFailed"), {
                position: "top-center",
              });
              pushSubscription.unsubscribe();
              workerRegistration.unregister();
              setRegistration(null);
              removeMessage("notification_settings", "registration");
            });
        })
        .catch(() => {
          toast.error(t("notification.toast.error.registerFailed"), {
            position: "top-center",
          });
          workerRegistration.unregister();
          setRegistration(null);
          removeMessage("notification_settings", "registration");
        });
    },
    [addMessage, removeMessage, publicKey, t],
  );

  useEffect(() => {
    document.title = t("documentTitle.notifications");
  }, [t]);

  const channelOptions = useMemo<ChannelOption[]>(() => {
    const options: ChannelOption[] = [
      {
        name: WEB_PUSH_CHANNEL,
        label: t("notification.channelSelection.webPush", {
          ns: "views/settings",
          defaultValue: "Web Push",
        }),
        selectable: true,
      },
    ];

    Object.values(channelStatus ?? {})
      .sort((left, right) => left.name.localeCompare(right.name))
      .forEach((channel) => {
        if (!channel.enabled) {
          options.push({
            name: channel.name,
            label: channel.name,
            selectable: false,
            stateLabel: t("notificationChannels.status.disabled"),
            reason:
              channel.unavailable_reason ??
              t("notification.channelSelection.disabledReason", {
                ns: "views/settings",
                defaultValue:
                  "This channel is disabled, so it cannot be selected.",
              }),
          });
          return;
        }

        if (!channel.available) {
          options.push({
            name: channel.name,
            label: channel.name,
            selectable: false,
            stateLabel: t("notificationChannels.status.unavailable"),
            reason:
              channel.unavailable_reason ??
              t("notification.channelSelection.unavailableReason", {
                ns: "views/settings",
                defaultValue:
                  "This channel is unavailable, so it cannot be selected.",
              }),
          });
          return;
        }

        options.push({
          name: channel.name,
          label: channel.name,
          selectable: true,
        });
      });

    return options;
  }, [channelStatus, t]);

  if (formContext?.level && formContext.level !== "global") {
    return null;
  }

  if (!config) {
    return <ActivityIndicator />;
  }

  if (!("Notification" in window) || !window.isSecureContext) {
    // iOS only exposes web push to apps installed to the Home Screen, so a
    // secure-context iOS browser tab that isn't an installed PWA has no
    // Notification API. Android supports web push in a normal tab, so it never
    // reaches this case and keeps the generic secure-context message.
    const requiresPwaInstall = isIOS && window.isSecureContext && !isPWA;

    return (
      <div className="scrollbar-container order-last mb-2 mt-2 flex h-full w-full flex-col overflow-y-auto pb-2 md:order-none">
        <div className="w-full max-w-5xl">
          <SettingsGroupCard
            title={t("notification.notificationSettings.title")}
          >
            <div className="space-y-4">
              <div className="flex flex-col gap-2 text-sm text-primary-variant">
                <p>{t("notification.notificationSettings.desc")}</p>
                <div className="flex items-center text-primary">
                  <Link
                    to={getLocaleDocUrl("configuration/notifications")}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline"
                  >
                    {t("readTheDocumentation", { ns: "common" })}
                    <LuExternalLink className="ml-2 inline-flex size-3" />
                  </Link>
                </div>
              </div>

              <ConfigFieldMessage
                messageKey={
                  requiresPwaInstall
                    ? "notification.notificationUnavailable.descPwa"
                    : "notification.notificationUnavailable.desc"
                }
                severity="warning"
                docLink={
                  requiresPwaInstall
                    ? "configuration/notifications"
                    : "configuration/authentication"
                }
              />
            </div>
          </SettingsGroupCard>
        </div>
      </div>
    );
  }

  return (
    <div className="flex size-full flex-col md:flex-row">
      <div className="scrollbar-container order-last mb-2 mt-2 flex h-full w-full flex-col overflow-y-auto md:order-none">
        <div className={cn("w-full max-w-5xl space-y-6")}>
          {isAdmin && (
            <SettingsGroupCard
              title={t("notification.notificationSettings.title")}
            >
              <div className="space-y-6">
                <Form {...form}>
                  <div className="space-y-6">
                    <FormField
                      control={form.control}
                      name="allEnabled"
                      render={({ field }) => (
                        <FormItem className={SPLIT_ROW_CLASS_NAME}>
                          <div className="space-y-1.5">
                            <FormLabel htmlFor="notification-enabled">
                              {t("notifications.enabled.label", {
                                ns: "config/global",
                              })}
                            </FormLabel>
                            <FormDescription className="hidden md:block">
                              {t("notifications.enabled.description", {
                                ns: "config/global",
                              })}
                            </FormDescription>
                          </div>

                          <div
                            className={`${CONTROL_COLUMN_CLASS_NAME} space-y-1.5`}
                          >
                            <FormControl>
                              <Switch
                                id="notification-enabled"
                                checked={field.value}
                                onCheckedChange={field.onChange}
                              />
                            </FormControl>
                            <FormDescription className="md:hidden">
                              {t("notifications.enabled.description", {
                                ns: "config/global",
                              })}
                            </FormDescription>
                            <FormMessage />
                          </div>
                        </FormItem>
                      )}
                    />

                    <FormField
                      control={form.control}
                      name="email"
                      render={({ field }) => (
                        <FormItem className={SPLIT_ROW_CLASS_NAME}>
                          <div className="space-y-1.5">
                            <FormLabel htmlFor="notification-email">
                              {t("notification.email.title")}
                            </FormLabel>
                            <FormDescription className="hidden md:block">
                              {t("notification.email.desc")}
                            </FormDescription>
                          </div>

                          <div
                            className={`${CONTROL_COLUMN_CLASS_NAME} space-y-1.5`}
                          >
                            <FormControl>
                              <Input
                                id="notification-email"
                                className="w-full border border-input bg-background p-2 hover:bg-accent hover:text-accent-foreground dark:[color-scheme:dark] md:w-72"
                                placeholder={t(
                                  "notification.email.placeholder",
                                )}
                                {...field}
                              />
                            </FormControl>
                            <FormDescription className="md:hidden">
                              {t("notification.email.desc")}
                            </FormDescription>
                            <FormMessage />
                          </div>
                        </FormItem>
                      )}
                    />
                  </div>
                </Form>
              </div>
            </SettingsGroupCard>
          )}

          <div className="space-y-6">
            <SettingsGroupCard title={t("notification.webPushSettings")}>
              <div className="flex flex-col gap-2 md:flex-row md:items-center md:justify-between md:gap-4">
                <Button
                  aria-label={
                    registration != null
                      ? t("notification.unregisterDevice")
                      : t("notification.registerDevice")
                  }
                  className="w-full md:w-auto"
                  disabled={!shouldFetchPubKey || publicKey == undefined}
                  onClick={() => {
                    if (registration == null) {
                      Notification.requestPermission().then((permission) => {
                        if (permission === "granted") {
                          navigator.serviceWorker
                            .register(NOTIFICATION_SERVICE_WORKER, {
                              updateViaCache: "none",
                            })
                            .then((workerRegistration) => {
                              setRegistration(workerRegistration);

                              if (workerRegistration.active) {
                                subscribeToNotifications(workerRegistration);
                              } else {
                                setTimeout(
                                  () =>
                                    subscribeToNotifications(
                                      workerRegistration,
                                    ),
                                  1000,
                                );
                              }
                            });
                        }
                      });
                    } else {
                      registration.pushManager
                        .getSubscription()
                        .then((pushSubscription) => {
                          pushSubscription?.unsubscribe();
                          registration.unregister();
                          setRegistration(null);
                          removeMessage(
                            "notification_settings",
                            "registration",
                          );
                        });
                    }
                  }}
                >
                  {registration != null
                    ? t("notification.unregisterDevice")
                    : t("notification.registerDevice")}
                </Button>
                {isAdmin && registration != null && registration.active && (
                  <Button
                    className="w-full md:w-auto"
                    aria-label={t("notification.sendTest")}
                    onClick={handleTestNotification}
                  >
                    {t("notification.sendTest")}
                  </Button>
                )}
              </div>
            </SettingsGroupCard>

            {isAdmin && allCameras.length > 0 && (
              <SettingsGroupCard title={t("notification.globalSettings.title")}>
                <div className="space-y-4">
                  <div className="flex max-w-xl flex-col gap-2 text-sm text-primary-variant">
                    <p>{t("notification.globalSettings.desc")}</p>
                    <p>
                      {t("notification.channelSelection.desc", {
                        ns: "views/settings",
                        defaultValue:
                          "Select the channels a camera sends its notifications to. Every enabled channel is used while nothing is set.",
                      })}
                    </p>
                  </div>
                  <div className="w-full rounded-lg bg-secondary p-5">
                    <div className="grid gap-6">
                      {allCameras.map((item) => (
                        <div
                          key={item.name}
                          data-testid={`notification-camera-${item.name}`}
                          className="grid gap-4 md:grid-cols-2 md:items-start"
                        >
                          <CameraNotificationSwitch
                            config={config}
                            camera={item.name}
                            enabled={
                              item.notifications?.enabled ??
                              config.notifications.enabled
                            }
                          />
                          <CameraChannelSelector
                            camera={item.name}
                            config={config}
                            formContext={formContext}
                            options={channelOptions}
                            statusLoaded={channelStatus !== undefined}
                          />
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              </SettingsGroupCard>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

type CameraNotificationSwitchProps = {
  config?: FrigateConfig;
  camera: string;
  /** Effective notifications state of the camera, read only. */
  enabled: boolean;
};

export function CameraNotificationSwitch({
  config,
  camera,
  enabled,
}: CameraNotificationSwitchProps) {
  const { t } = useTranslation(["views/settings"]);
  const { payload: notificationState, send: sendNotification } =
    useNotifications(camera);
  const { payload: notificationSuspendUntil, send: sendNotificationSuspend } =
    useNotificationSuspend(camera);
  const isSuspended =
    notificationSuspendUntil !== "0" || notificationState === "OFF";

  const [customDialogOpen, setCustomDialogOpen] = useState(false);

  const handleSuspend = (duration: string) => {
    if (duration == "off") {
      sendNotification("OFF");
    } else {
      sendNotificationSuspend(parseInt(duration));
    }
  };

  const handleCustomSuspend = (totalMinutes: number) => {
    sendNotificationSuspend(totalMinutes);
  };

  const handleCancelSuspension = () => {
    sendNotification("ON");
    sendNotificationSuspend(0);
  };

  const locale = useDateLocale();
  const is24Hour = use24HourTime(config);

  const formatSuspendedUntil = (timestamp: string) => {
    if (timestamp === "0") return t("time.untilForRestart", { ns: "common" });

    const time = formatUnixTimestampToDateTime(parseInt(timestamp), {
      time_style: "medium",
      date_style: "medium",
      timezone: config?.ui.timezone,
      date_format: is24Hour
        ? t("time.formattedTimestampMonthDayHourMinute.24hour", {
            ns: "common",
          })
        : t("time.formattedTimestampMonthDayHourMinute.12hour", {
            ns: "common",
          }),
      locale: locale,
    });
    return t("time.untilForTime", { ns: "common", time });
  };

  // The camera level switch lives on the camera page, so a camera whose
  // notifications are off is only reported here.
  if (!enabled) {
    return (
      <div className="flex items-center gap-3">
        <LuX className="size-6 text-danger" />
        <div className="flex flex-col">
          <CameraNameLabel
            className="text-primary smart-capitalize"
            htmlFor="camera"
            camera={camera}
          />
          <div className="flex flex-row items-center gap-2 text-sm text-danger">
            {t("notification.disabled", {
              ns: "views/settings",
              defaultValue: "Notifications disabled",
            })}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex items-center justify-between gap-2">
      <div className="flex flex-col items-start justify-start">
        <div className="flex flex-row items-center justify-start gap-3">
          {!isSuspended ? (
            <LuCheck className="size-6 text-success" />
          ) : (
            <LuX className="size-6 text-danger" />
          )}
          <div className="flex flex-col">
            <CameraNameLabel
              className="cursor-pointer text-primary smart-capitalize"
              htmlFor="camera"
              camera={camera}
            />

            {!isSuspended ? (
              <div className="flex flex-row items-center gap-2 text-sm text-success">
                {t("notification.active")}
              </div>
            ) : (
              <div className="flex flex-row items-center gap-2 text-sm text-danger">
                {t("notification.suspended", {
                  time: formatSuspendedUntil(notificationSuspendUntil),
                })}
              </div>
            )}
          </div>
        </div>
      </div>

      {!isSuspended ? (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button size="sm" variant="outline" className="flex gap-2">
              {t("notification.suspendTime.suspend")}
              <LuChevronDown className="h-4 w-4 opacity-50" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent>
            <DropdownMenuItem onClick={() => handleSuspend("5")}>
              {t("notification.suspendTime.5minutes")}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={() => handleSuspend("10")}>
              {t("notification.suspendTime.10minutes")}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={() => handleSuspend("30")}>
              {t("notification.suspendTime.30minutes")}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={() => handleSuspend("60")}>
              {t("notification.suspendTime.1hour")}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={() => handleSuspend("840")}>
              {t("notification.suspendTime.12hours")}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={() => handleSuspend("1440")}>
              {t("notification.suspendTime.24hours")}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={() => handleSuspend("off")}>
              {t("notification.suspendTime.untilRestart")}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={() => setCustomDialogOpen(true)}>
              {t("notification.suspendTime.custom")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      ) : (
        <Button
          variant="destructive"
          size="sm"
          onClick={handleCancelSuspension}
        >
          {t("notification.cancelSuspension")}
        </Button>
      )}

      <CustomSuspensionDialog
        open={customDialogOpen}
        onOpenChange={setCustomDialogOpen}
        onConfirm={handleCustomSuspend}
      />
    </div>
  );
}

type CameraChannelSelectorProps = {
  camera: string;
  config: FrigateConfig;
  formContext?: ConfigFormContext;
  options: ChannelOption[];
  /** Whether the channel status has been loaded. */
  statusLoaded: boolean;
};

function CameraChannelSelector({
  camera,
  config,
  formContext,
  options,
  statusLoaded,
}: CameraChannelSelectorProps) {
  const { t } = useTranslation(["views/settings"]);
  const savedSection = config.cameras[camera]?.notifications;
  const pendingSection =
    formContext?.pendingDataBySection?.[`${camera}::notifications`];
  // An unsaved camera edit must survive a channel change, so the pending
  // section is the base whenever there is one.
  const baseSection = pendingSection ?? savedSection;
  const selection = readChannelSelection(baseSection);
  const optionNames = useMemo(
    () => options.map((option) => option.name),
    [options],
  );
  const selectableNames = useMemo(
    () => options.filter((option) => option.selectable).map((o) => o.name),
    [options],
  );

  const isSelected = useCallback(
    (name: string) =>
      selection === null
        ? selectableNames.includes(name)
        : selection.includes(name),
    [selectableNames, selection],
  );

  // The section a save would write while the selection is the saved one. A
  // pending entry that matches it carries nothing worth saving.
  const savedSectionBaseline = useMemo(
    () =>
      buildCameraChannelSection(
        savedSection,
        readChannelSelection(savedSection),
      ),
    [savedSection],
  );

  const writeSelection = useCallback(
    (next: ChannelSelection) => {
      const onPendingDataChange = formContext?.onPendingDataChange;

      if (!onPendingDataChange || isEqual(next, selection)) {
        return;
      }

      const nextSection = buildCameraChannelSection(baseSection, next);

      if (!nextSection) {
        return;
      }

      // A section that is back to the saved one must not keep a pending entry
      // alive. Other unsaved edits of the pending section keep it, and so does
      // a selection that still differs from the saved one.
      if (savedSectionBaseline && isEqual(nextSection, savedSectionBaseline)) {
        onPendingDataChange("notifications", camera, null);
        return;
      }

      onPendingDataChange("notifications", camera, nextSection);
    },
    [
      baseSection,
      camera,
      formContext?.onPendingDataChange,
      savedSectionBaseline,
      selection,
    ],
  );

  const title = t("notification.channelSelection.title", {
    ns: "views/settings",
    defaultValue: "Notification channels",
  });
  const selectedLabels = options
    .filter((option) => isSelected(option.name))
    .map((option) => option.label);
  const summary =
    selection === null
      ? t("notification.channelSelection.allChannels", {
          ns: "views/settings",
          defaultValue: "All channels",
        })
      : selectedLabels.length === 0
        ? t("notification.channelSelection.noneSelected", {
            ns: "views/settings",
            defaultValue: "No channels selected",
          })
        : selectedLabels.join(
            t("notification.channelSelection.listSeparator", {
              ns: "views/settings",
              defaultValue: ", ",
            }),
          );

  return (
    <div className="flex md:justify-end">
      {!statusLoaded ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <ActivityIndicator />
          <span>{title}</span>
        </div>
      ) : (
        <Popover>
          <PopoverTrigger asChild>
            <button
              type="button"
              data-testid={`notification-channel-selector-${camera}`}
              aria-label={`${title}: ${summary}`}
              className="inline-flex h-8 max-w-full cursor-pointer items-center gap-1.5 rounded-full border-2 border-selected bg-secondary px-3 text-xs font-semibold text-secondary-foreground transition-colors hover:bg-secondary/80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 md:max-w-[22rem]"
            >
              <span className="shrink-0 text-primary-variant">{title}</span>
              <span className="shrink-0 text-muted-foreground">·</span>
              <span className="truncate font-medium">{summary}</span>
              <LuChevronDown className="ml-0.5 size-3 shrink-0 opacity-70" />
            </button>
          </PopoverTrigger>
          <PopoverContent
            align="end"
            className="w-80 max-w-[calc(100vw-2rem)] p-0"
          >
            <div className="flex items-center justify-between gap-2 border-b border-border/60 px-4 py-3">
              <div className="text-sm font-semibold text-primary-variant">
                {title}
              </div>
              <div className="truncate text-xs text-muted-foreground">
                {summary}
              </div>
            </div>
            <div className="max-h-72 overflow-y-auto px-4 py-3">
              <div className="flex flex-col gap-3">
                {options.map((option, index) => {
                  const checked = isSelected(option.name);
                  const checkboxId = `notification-channel-${camera}-${index}`;

                  return (
                    <div key={option.name} className="flex flex-col gap-1">
                      <div className="flex items-center gap-2">
                        <Checkbox
                          id={checkboxId}
                          data-testid={`notification-channel-${camera}-${option.name}`}
                          checked={checked}
                          disabled={!option.selectable}
                          onCheckedChange={(value) =>
                            writeSelection(
                              toggleChannelSelection(
                                selection,
                                optionNames,
                                selectableNames,
                                option.name,
                                value === true,
                              ),
                            )
                          }
                        />
                        <Label
                          htmlFor={checkboxId}
                          className={cn(
                            "text-sm",
                            !option.selectable && "text-muted-foreground",
                          )}
                        >
                          {option.label}
                        </Label>
                        {option.stateLabel && (
                          <Badge
                            variant="secondary"
                            data-testid={`notification-channel-state-${camera}-${option.name}`}
                          >
                            {option.stateLabel}
                          </Badge>
                        )}
                      </div>
                      {!option.selectable && (
                        <div
                          data-testid={`notification-channel-reason-${camera}-${option.name}`}
                          className="pl-6 text-xs text-muted-foreground"
                        >
                          {option.reason}
                          {checked && (
                            <span
                              data-testid={`notification-channel-kept-${camera}-${option.name}`}
                            >
                              {" "}
                              {t(
                                "notification.channelSelection.savedUnavailable",
                                {
                                  ns: "views/settings",
                                  defaultValue:
                                    "Kept from the saved selection.",
                                },
                              )}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
            <div className="border-t border-border/60 px-4 py-3">
              <div className="flex items-center gap-2">
                <Checkbox
                  id={`notification-channel-${camera}-all`}
                  data-testid={`notification-channel-select-all-${camera}`}
                  checked={isEveryChannelSelected(selection, selectableNames)}
                  onCheckedChange={() => writeSelection(selectAllChannels())}
                />
                <Label
                  htmlFor={`notification-channel-${camera}-all`}
                  className="cursor-pointer text-sm"
                >
                  {t("notification.channelSelection.selectAll", {
                    ns: "views/settings",
                    defaultValue: "Select all",
                  })}
                </Label>
              </div>
            </div>
          </PopoverContent>
        </Popover>
      )}
    </div>
  );
}
