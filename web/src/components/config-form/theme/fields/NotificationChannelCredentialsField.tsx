import type { FieldProps } from "@rjsf/utils";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuEye, LuEyeOff } from "react-icons/lu";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import RestartRequiredIndicator from "@/components/indicators/RestartRequiredIndicator";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { REDACTED_CREDENTIAL_SENTINEL } from "@/lib/const";
import type { ConfigFormContext, JsonObject } from "@/types/configForm";
import type { ChannelCredentialField } from "@/types/notificationChannels";
import { requiresRestartForFieldPath } from "@/utils/configUtil";
import { humanizeKey } from "../utils/i18n";
import {
  findChannelKind,
  getChannels,
  getCredentials,
  isJsonObject,
  resolveChannelName,
  useChannelKinds,
} from "./notificationChannelKinds";

type CredentialErrors = Record<string, { __errors?: string[] } | undefined>;

type CredentialInputProps = {
  field: ChannelCredentialField;
  inputId: string;
  value: unknown;
  disabled: boolean;
  onCommit: (raw: string) => void;
};

function CredentialInput({
  field,
  inputId,
  value,
  disabled,
  onCommit,
}: CredentialInputProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const isRedacted = value === REDACTED_CREDENTIAL_SENTINEL;
  const [text, setText] = useState(isRedacted ? "" : String(value ?? ""));
  const [revealed, setRevealed] = useState(false);
  const [invalid, setInvalid] = useState<string | null>(null);
  const focusedRef = useRef(false);

  useEffect(() => {
    if (focusedRef.current) {
      return;
    }
    setText(value === REDACTED_CREDENTIAL_SENTINEL ? "" : String(value ?? ""));
  }, [value]);

  if (field.type === "boolean") {
    return (
      <Switch
        id={inputId}
        checked={value === true}
        disabled={disabled || isRedacted}
        onCheckedChange={(checked) => onCommit(checked ? "true" : "false")}
      />
    );
  }

  return (
    <div className="space-y-1">
      <div className="relative">
        <Input
          id={inputId}
          type={field.sensitive && !revealed ? "password" : "text"}
          value={text}
          disabled={disabled}
          placeholder={
            isRedacted
              ? t("notificationChannels.credentials.savedPlaceholder", {
                  defaultValue: "Saved, leave blank to keep",
                })
              : undefined
          }
          className={field.sensitive ? "pr-10" : undefined}
          onChange={(event) => {
            const raw = event.target.value;
            setText(raw);
            if (
              field.type === "integer" &&
              raw !== "" &&
              !/^-?\d+$/.test(raw)
            ) {
              setInvalid(
                t("notificationChannels.credentials.integerInvalid", {
                  defaultValue: "Enter a whole number.",
                }),
              );
              return;
            }
            setInvalid(null);
            onCommit(raw);
          }}
          onFocus={() => {
            focusedRef.current = true;
          }}
          onBlur={() => {
            focusedRef.current = false;
            setInvalid(null);
            setText(
              value === REDACTED_CREDENTIAL_SENTINEL ? "" : String(value ?? ""),
            );
          }}
        />
        {field.sensitive ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="absolute inset-y-0 right-0 px-3"
            disabled={disabled || isRedacted}
            onClick={() => setRevealed((current) => !current)}
            aria-label={
              revealed
                ? t("notificationChannels.credentials.hideValue", {
                    defaultValue: "Hide value",
                  })
                : t("notificationChannels.credentials.showValue", {
                    defaultValue: "Show value",
                  })
            }
          >
            {revealed ? (
              <LuEyeOff className="size-4" />
            ) : (
              <LuEye className="size-4" />
            )}
          </Button>
        ) : null}
      </div>
      {invalid ? <p className="text-xs text-destructive">{invalid}</p> : null}
    </div>
  );
}

/**
 * The credentials of one channel instance, rendered from the declaration of
 * its kind. A saved secret is never shown: it stays in the form data as the
 * redacted sentinel and an empty input keeps it.
 */
export function NotificationChannelCredentialsField(props: FieldProps) {
  const { disabled, readonly, name } = props;
  const formContext = props.registry?.formContext as
    ConfigFormContext | undefined;
  const { t } = useTranslation(["views/settings", "common"]);
  const { data, error, isLoading } = useChannelKinds();

  const formData = formContext?.formData;
  const onFormDataChange = formContext?.onFormDataChange;
  // RJSF 6 reports the field id on fieldPathId, so every channel instance
  // keeps its own unique ids.
  const baseId = props.fieldPathId?.$id ?? name;
  const channelName = resolveChannelName(
    props.fieldPathId?.path,
    baseId,
    "credentials",
  );
  const channels = getChannels(formData);
  const channel = channelName ? channels[channelName] : undefined;
  const credentials = getCredentials(channel);
  const kindName =
    isJsonObject(channel) && typeof channel.kind === "string"
      ? channel.kind
      : "";
  const kinds = Array.isArray(data) ? data : [];
  const kind = findChannelKind(kinds, kindName);
  const baselineChannels = getChannels(formContext?.baselineFormData);
  const baselineCredentials = getCredentials(
    channelName ? baselineChannels[channelName] : undefined,
  );
  const errorSchema = props.errorSchema as unknown as
    CredentialErrors | undefined;
  const onChange = props.onChange;
  const fieldPath = props.fieldPathId?.path;

  if (!formData || !onFormDataChange || !channelName) {
    return null;
  }

  const writeCredentials = (next: JsonObject) => {
    if (Array.isArray(fieldPath) && fieldPath.length >= 3) {
      // A field level change is validated and reported, so a missing required
      // credential disables the save button.
      onChange(next, fieldPath);
      return;
    }
    const currentChannel: JsonObject = isJsonObject(channel) ? channel : {};
    onFormDataChange({
      ...formData,
      channels: {
        ...channels,
        [channelName]: { ...currentChannel, credentials: next },
      },
    });
  };

  const commitValue = (field: ChannelCredentialField, raw: string) => {
    const next = { ...credentials };
    if (raw === "") {
      // An empty input keeps a saved secret; without one the key is removed.
      if (baselineCredentials[field.name] === REDACTED_CREDENTIAL_SENTINEL) {
        next[field.name] = REDACTED_CREDENTIAL_SENTINEL;
      } else {
        delete next[field.name];
      }
    } else if (field.type === "integer") {
      next[field.name] = Number(raw);
    } else if (field.type === "boolean") {
      next[field.name] = raw === "true";
    } else {
      next[field.name] = raw;
    }
    writeCredentials(next);
  };

  const removeKey = (key: string) => {
    const next = { ...credentials };
    delete next[key];
    writeCredentials(next);
  };

  const restartRequired = requiresRestartForFieldPath(
    ["credentials"],
    formContext?.restartRequired,
    formContext?.requiresRestart ?? true,
  );
  const fieldLabel = (field: ChannelCredentialField) =>
    t(`notificationChannels.credentials.fields.${field.name}.label`, {
      defaultValue: humanizeKey(field.name),
    });
  const fieldDescription = (field: ChannelCredentialField) =>
    t(`notificationChannels.credentials.fields.${field.name}.description`, {
      defaultValue: field.description,
    });
  const fieldErrors = (key: string) => errorSchema?.[key]?.__errors ?? [];

  const declared = new Set(
    (kind?.credential_fields ?? []).map((field) => field.name),
  );
  const undeclared = kind
    ? Object.keys(credentials).filter((key) => !declared.has(key))
    : [];
  const savedPlaceholder = t(
    "notificationChannels.credentials.savedPlaceholder",
    { defaultValue: "Saved, leave blank to keep" },
  );

  return (
    <div className="space-y-3" data-credential-group={channelName}>
      <div className="flex items-center gap-2">
        <h4 className="text-sm font-semibold">
          {t("notificationChannels.credentials.title", {
            defaultValue: "Credentials",
          })}
        </h4>
        {restartRequired ? <RestartRequiredIndicator /> : null}
      </div>
      <p className="text-xs text-muted-foreground">
        {t("notificationChannels.credentials.description", {
          defaultValue:
            "Credential fields declared by the channel kind. Saved values are never shown; leave a saved field empty to keep it.",
        })}
      </p>
      {isLoading ? <ActivityIndicator /> : null}
      {error ? (
        <p className="text-sm text-destructive">
          {t("notificationChannels.kinds.loadFailed", {
            defaultValue: "The channel kinds could not be loaded.",
          })}
        </p>
      ) : null}
      {!kindName ? (
        <p className="text-sm text-muted-foreground">
          {t("notificationChannels.credentials.selectKindFirst", {
            defaultValue:
              "Select a channel kind first to see its credential fields.",
          })}
        </p>
      ) : !kind ? (
        <p className="text-sm text-destructive">
          {t("notificationChannels.credentials.unknownKind", {
            name: kindName,
            defaultValue:
              "The channel kind {{name}} is not registered, so its credential fields are unknown.",
          })}
        </p>
      ) : (
        <div className="space-y-3">
          {(kind.credential_fields ?? []).map((field) => {
            const value = credentials[field.name];
            const isRedacted = value === REDACTED_CREDENTIAL_SENTINEL;
            const errors = fieldErrors(field.name);
            const inputId = `${baseId}_${field.name}`;
            return (
              <div
                key={field.name}
                className="space-y-1.5"
                data-credential-field={field.name}
                data-credential-required={field.required ? "true" : "false"}
                data-credential-sensitive={field.sensitive ? "true" : "false"}
                data-credential-saved={isRedacted ? "true" : "false"}
              >
                <Label htmlFor={inputId} className="flex items-center gap-1">
                  <span>{fieldLabel(field)}</span>
                  {field.required ? (
                    <span className="text-destructive">*</span>
                  ) : null}
                  {field.sensitive ? (
                    <span className="text-xs text-muted-foreground">
                      {t("notificationChannels.credentials.sensitive", {
                        defaultValue: "sensitive",
                      })}
                    </span>
                  ) : null}
                </Label>
                <p className="text-xs text-muted-foreground">
                  {fieldDescription(field)}
                </p>
                {field.type === "boolean" && isRedacted ? (
                  <p className="text-xs text-muted-foreground">
                    {savedPlaceholder}
                  </p>
                ) : (
                  <CredentialInput
                    field={field}
                    inputId={inputId}
                    value={value}
                    disabled={Boolean(disabled || readonly)}
                    onCommit={(raw) => commitValue(field, raw)}
                  />
                )}
                {isRedacted && !field.required ? (
                  <Button
                    type="button"
                    variant="link"
                    size="sm"
                    className="h-auto p-0"
                    disabled={disabled || readonly}
                    onClick={() => removeKey(field.name)}
                  >
                    {t("notificationChannels.credentials.remove", {
                      defaultValue: "Remove saved value",
                    })}
                  </Button>
                ) : null}
                {errors.map((message) => (
                  <p key={message} className="text-sm text-destructive">
                    {message}
                  </p>
                ))}
              </div>
            );
          })}
          {undeclared.length > 0 ? (
            <div className="space-y-1 rounded-md border border-destructive/40 p-2">
              <p className="text-sm font-medium">
                {t("notificationChannels.credentials.undeclaredTitle", {
                  defaultValue: "Credentials the channel kind does not declare",
                })}
              </p>
              <p className="text-xs text-muted-foreground">
                {t("notificationChannels.credentials.undeclaredDescription", {
                  defaultValue:
                    "These keys are not declared by the channel kind and are rejected when the configuration is validated.",
                })}
              </p>
              {undeclared.map((key) => (
                <div
                  key={key}
                  className="flex items-center justify-between gap-2"
                >
                  <span className="text-sm">
                    {t("notificationChannels.credentials.undeclaredItem", {
                      name: key,
                      defaultValue:
                        "{{name}} is not declared by this channel kind",
                    })}
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={disabled || readonly}
                    onClick={() => removeKey(key)}
                  >
                    {t("notificationChannels.credentials.removeUndeclared", {
                      defaultValue: "Remove",
                    })}
                  </Button>
                </div>
              ))}
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}
