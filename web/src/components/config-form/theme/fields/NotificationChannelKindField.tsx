import type { FieldProps } from "@rjsf/utils";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
} from "@/components/ui/select";
import type { ConfigFormContext, JsonObject } from "@/types/configForm";
import type { ChannelKindInfo } from "@/types/notificationChannels";
import { humanizeKey } from "../utils/i18n";
import {
  buildTemplateCredentials,
  buildTemplateDelivery,
  droppedSavedCredentials,
  findChannelKind,
  getChannels,
  getCredentials,
  isJsonObject,
  missingRuntimeComponents,
  resolveChannelName,
  useChannelKinds,
} from "./notificationChannelKinds";

/**
 * The kind of one channel instance. Choosing a kind applies its template:
 * the declared credentials with their defaults and the delivery defaults, so
 * no parameter key has to be added by hand.
 */
export function NotificationChannelKindField(props: FieldProps) {
  const { disabled, readonly, name } = props;
  const formContext = props.registry?.formContext as
    ConfigFormContext | undefined;
  const { t } = useTranslation(["views/settings", "common"]);
  const { data, error, isLoading } = useChannelKinds();

  const formData = formContext?.formData;
  const onFormDataChange = formContext?.onFormDataChange;
  // RJSF 6 reports the field id on fieldPathId, so every channel instance
  // keeps its own unique ids.
  const fieldId = props.fieldPathId?.$id ?? name;
  const channelName = resolveChannelName(
    props.fieldPathId?.path,
    fieldId,
    "kind",
  );

  const kinds = useMemo(() => (Array.isArray(data) ? data : []), [data]);
  const channels = getChannels(formData);
  const channel = channelName ? channels[channelName] : undefined;
  const currentKind =
    isJsonObject(channel) && typeof channel.kind === "string"
      ? channel.kind
      : "";
  const knownKind = findChannelKind(kinds, currentKind);

  const onChange = props.onChange;
  const fieldPath = props.fieldPathId?.path;
  const channelPath =
    Array.isArray(fieldPath) && fieldPath.length >= 2
      ? fieldPath.slice(0, -1)
      : undefined;

  const [discarded, setDiscarded] = useState(false);
  const syncedRef = useRef(false);

  useEffect(() => {
    if (syncedRef.current || kinds.length === 0 || currentKind === "") {
      return;
    }
    if (!Array.isArray(fieldPath) || fieldPath.length === 0) {
      // Without a path RJSF would take the value for the whole form data.
      return;
    }
    // The kinds arrive after the first validation pass, so the section
    // validator could not report the credential problems yet. Writing the
    // unchanged value runs the validation again without changing the data.
    syncedRef.current = true;
    onChange(currentKind, fieldPath);
  }, [currentKind, fieldPath, kinds, onChange]);

  if (!formData || !onFormDataChange || !channelName) {
    return null;
  }

  const kindLabel = (kind: ChannelKindInfo) =>
    t(`notificationChannels.kinds.${kind.name}.label`, {
      defaultValue: humanizeKey(kind.name),
    });
  const kindDescription = (kind: ChannelKindInfo) =>
    t(`notificationChannels.kinds.${kind.name}.description`, {
      defaultValue: kind.description,
    });
  const unavailableReason = (kind: ChannelKindInfo) => {
    const missing = missingRuntimeComponents(kind);
    if (missing.length === 0) {
      return undefined;
    }
    return t("notificationChannels.kinds.unavailable", {
      components: missing
        .map((component) => `${component.name} (${component.install_method})`)
        .join(", "),
      defaultValue: "Missing runtime components: {{components}}",
    });
  };

  const handleKindChange = (nextKind: string) => {
    if (nextKind === currentKind) {
      return;
    }
    const kind = findChannelKind(kinds, nextKind);
    if (!kind) {
      return;
    }
    const previous = getCredentials(channel);
    const nextCredentials = buildTemplateCredentials(kind, previous);
    const dropped = droppedSavedCredentials(previous, nextCredentials);
    const currentChannel: JsonObject = isJsonObject(channel) ? channel : {};
    const nextChannel: JsonObject = {
      ...currentChannel,
      kind: nextKind,
      credentials: nextCredentials,
      ...buildTemplateDelivery(kind),
    };
    if (channelPath) {
      // A field level change is validated and reported, so the save button
      // reacts to the credential problems of the new kind.
      onChange(nextChannel, channelPath);
    } else {
      onFormDataChange({
        ...formData,
        channels: { ...channels, [channelName]: nextChannel },
      });
    }
    setDiscarded(dropped.length > 0);
  };

  const unregisteredLabel = t("notificationChannels.kinds.unregistered", {
    name: currentKind,
    defaultValue: "{{name}} is not a registered channel kind",
  });
  const currentLabel = knownKind
    ? kindLabel(knownKind)
    : currentKind
      ? unregisteredLabel
      : t("notificationChannels.kinds.select", {
          defaultValue: "Select a channel kind",
        });

  return (
    <div className="space-y-2">
      {isLoading ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <ActivityIndicator />
          <span>
            {t("notificationChannels.kinds.loading", {
              defaultValue: "Loading channel kinds...",
            })}
          </span>
        </div>
      ) : error ? (
        <p className="text-sm text-destructive">
          {t("notificationChannels.kinds.loadFailed", {
            defaultValue: "The channel kinds could not be loaded.",
          })}
        </p>
      ) : (
        <Select
          value={currentKind}
          onValueChange={handleKindChange}
          disabled={disabled || readonly}
        >
          <SelectTrigger id={fieldId} className="w-64">
            {currentLabel}
          </SelectTrigger>
          <SelectContent>
            <SelectGroup>
              {kinds.map((kind) => {
                const reason = unavailableReason(kind);
                return (
                  <SelectItem
                    key={kind.name}
                    value={kind.name}
                    disabled={Boolean(reason)}
                  >
                    <span className="flex flex-col">
                      <span>{kindLabel(kind)}</span>
                      <span className="text-xs text-muted-foreground">
                        {kindDescription(kind)}
                      </span>
                      {reason ? (
                        <span className="text-xs text-destructive">
                          {reason}
                        </span>
                      ) : null}
                    </span>
                  </SelectItem>
                );
              })}
              {!knownKind && currentKind ? (
                <SelectItem value={currentKind} disabled>
                  {unregisteredLabel}
                </SelectItem>
              ) : null}
            </SelectGroup>
          </SelectContent>
        </Select>
      )}
      {discarded ? (
        <p className="text-xs text-muted-foreground">
          {t("notificationChannels.credentials.discarded", {
            defaultValue:
              "The saved credentials of the previous channel kind were removed.",
          })}
        </p>
      ) : null}
    </div>
  );
}
