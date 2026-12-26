// Frame Privacy Kind Field - renders the transform kind and the parameters it
// declares from the runtime registry, mounted on the `params` property
import type { FieldProps } from "@rjsf/utils";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
} from "@/components/ui/select";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import RestartRequiredIndicator from "@/components/indicators/RestartRequiredIndicator";
import { requiresRestartForFieldPath } from "@/utils/configUtil";
import type { ConfigFormContext, JsonValue } from "@/types/configForm";
import type { FramePrivacyKind, FramePrivacyParam } from "@/types/framePrivacy";
import { FieldOverrideMarker } from "../templates/FieldOverrideMarker";

type FramePrivacyKindsResponse = {
  kinds?: FramePrivacyKind[];
};

function readParams(
  formData: ConfigFormContext["formData"],
): Record<string, number> {
  const raw = formData?.params;
  const params: Record<string, number> = {};

  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    for (const [name, value] of Object.entries(raw)) {
      if (typeof value === "number") {
        params[name] = value;
      }
    }
  }

  return params;
}

function overrideAttribute(isOverridden: boolean | undefined) {
  if (isOverridden === undefined) {
    return undefined;
  }

  return isOverridden ? "overridden" : "inherited";
}

function parseParam(param: FramePrivacyParam, raw: string) {
  const parsed = param.integer ? parseInt(raw, 10) : parseFloat(raw);

  return raw.trim() === "" || Number.isNaN(parsed) ? undefined : parsed;
}

type ParamInputProps = {
  id: string;
  param: FramePrivacyParam;
  value: number;
  disabled: boolean;
  onCommit: (value: number) => void;
};

function ParamInput({ id, param, value, disabled, onCommit }: ParamInputProps) {
  const [text, setText] = useState(String(value));
  const focusedRef = useRef(false);

  // Only sync from external changes, not from the text being typed, so a
  // decimal can be entered one keystroke at a time.
  useEffect(() => {
    if (!focusedRef.current) {
      setText(String(value));
    }
  }, [value]);

  return (
    <Input
      id={id}
      className="w-40"
      type="number"
      min={param.minimum}
      max={param.maximum}
      step={param.integer ? 1 : 0.1}
      value={text}
      disabled={disabled}
      onFocus={() => {
        focusedRef.current = true;
      }}
      onChange={(event) => {
        const raw = event.target.value;
        setText(raw);

        const parsed = parseParam(param, raw);
        if (parsed !== undefined && parsed !== value) {
          onCommit(parsed);
        }
      }}
      onBlur={() => {
        focusedRef.current = false;
        const parsed = parseParam(param, text);

        if (parsed === undefined) {
          // An emptied input falls back to the declared default so params
          // never ends up as an empty object.
          if (param.default !== value) {
            onCommit(param.default);
          }
          setText(String(param.default));
        } else {
          setText(String(parsed));
        }
      }}
    />
  );
}

export function FramePrivacyKindField(props: FieldProps) {
  const { disabled, readonly, idSchema, name } = props;
  const formContext = props.registry?.formContext as
    ConfigFormContext | undefined;
  const { t } = useTranslation(["views/settings", "common"]);
  const { data, isLoading, error } = useSWR<FramePrivacyKindsResponse>(
    "frame_privacy",
    { revalidateOnFocus: false },
  );

  const formData = formContext?.formData;
  const onFormDataChange = formContext?.onFormDataChange;
  const fieldOverride = formContext?.fieldOverride;

  const kinds = data?.kinds;
  const kindName = typeof formData?.kind === "string" ? formData.kind : "";
  const params = useMemo(() => readParams(formData), [formData]);
  const selectedKind = useMemo(
    () => kinds?.find((kind) => kind.name === kindName),
    [kinds, kindName],
  );

  const updateSection = useCallback(
    (kind: string, nextParams: Record<string, number>) => {
      if (!formData || !onFormDataChange) {
        return;
      }

      onFormDataChange({ ...formData, kind, params: nextParams });
    },
    [formData, onFormDataChange],
  );

  const handleKindChange = useCallback(
    (next: string) => {
      const nextKind = kinds?.find((kind) => kind.name === next);

      if (!nextKind) {
        return;
      }

      // Switching kinds replaces params with the defaults the new kind
      // declares, so no parameter of the previous kind is submitted.
      const nextParams: Record<string, number> = {};
      for (const param of nextKind.params) {
        nextParams[param.name] = param.default;
      }

      updateSection(next, nextParams);
    },
    [kinds, updateSection],
  );

  const handleParamCommit = useCallback(
    (param: FramePrivacyParam, value: number) => {
      updateSection(kindName, { ...params, [param.name]: value });
    },
    [kindName, params, updateSection],
  );

  // The kind and its parameters are only valid together, so restoring the
  // kind brings back the global parameters as well. A single restore call
  // would leave the parameters of the previous kind behind.
  const restoreKind = useCallback(() => {
    if (!fieldOverride || !formData || !onFormDataChange) {
      return;
    }

    const next = { ...formData };
    const globalKind = fieldOverride.getStatus(["kind"]).globalValue;
    const globalParams = fieldOverride.getStatus(["params"]).globalValue;

    if (globalKind === undefined) {
      delete next.kind;
    } else {
      next.kind = globalKind;
    }

    if (globalParams === undefined) {
      delete next.params;
    } else {
      next.params = globalParams as JsonValue;
    }

    onFormDataChange(next);
  }, [fieldOverride, formData, onFormDataChange]);

  if (!formData || !onFormDataChange) {
    return null;
  }

  if (isLoading) {
    return <ActivityIndicator />;
  }

  if (error || !kinds) {
    return (
      <p className="text-sm text-destructive">
        {t("framePrivacy.kindsUnavailable")}
      </p>
    );
  }

  const baseId = idSchema?.$id ?? name;
  const kindId = `${baseId}_kind`;
  const restartRequired = formContext?.restartRequired;
  const defaultRequiresRestart = formContext?.requiresRestart ?? true;
  const kindRequiresRestart = requiresRestartForFieldPath(
    ["kind"],
    restartRequired,
    defaultRequiresRestart,
  );
  const paramsRequireRestart = requiresRestartForFieldPath(
    ["params"],
    restartRequired,
    defaultRequiresRestart,
  );
  const kindStatus = fieldOverride?.getStatus(["kind"]);
  const isDisabled = Boolean(disabled || readonly);

  return (
    <div className="flex flex-col gap-4">
      <div
        className="space-y-1.5"
        data-field-id="kind"
        data-field-override={overrideAttribute(kindStatus?.isOverridden)}
      >
        <div className="flex flex-wrap items-center gap-2">
          <Label htmlFor={kindId} className="text-sm font-medium">
            {t("framePrivacy.kind")}
            {kindRequiresRestart && (
              <RestartRequiredIndicator className="ml-2" />
            )}
          </Label>
          {kindStatus && (
            <FieldOverrideMarker
              status={kindStatus}
              onRestore={restoreKind}
              disabled={isDisabled}
            />
          )}
        </div>
        <Select
          value={kindName}
          onValueChange={handleKindChange}
          disabled={isDisabled}
        >
          <SelectTrigger id={kindId} className="w-64">
            {selectedKind
              ? t(`framePrivacy.kinds.${selectedKind.name}.label`, {
                  defaultValue: selectedKind.name,
                })
              : kindName}
          </SelectTrigger>
          <SelectContent>
            <SelectGroup>
              {kinds.map((kind) => (
                <SelectItem key={kind.name} value={kind.name}>
                  {t(`framePrivacy.kinds.${kind.name}.label`, {
                    defaultValue: kind.name,
                  })}
                </SelectItem>
              ))}
            </SelectGroup>
          </SelectContent>
        </Select>
        {selectedKind && (
          <p className="text-xs text-muted-foreground">
            {t(`framePrivacy.kinds.${selectedKind.name}.description`, {
              defaultValue: selectedKind.description,
            })}
          </p>
        )}
      </div>
      {selectedKind?.params.map((param) => {
        const paramId = `${baseId}_${param.name}`;
        const paramStatus = fieldOverride?.getStatus(["params", param.name]);

        return (
          <div
            key={param.name}
            className="space-y-1.5"
            data-field-id={`params.${param.name}`}
            data-field-override={overrideAttribute(paramStatus?.isOverridden)}
          >
            <div className="flex flex-wrap items-center gap-2">
              <Label htmlFor={paramId} className="text-sm font-medium">
                {t(
                  `framePrivacy.kinds.${selectedKind.name}.params.${param.name}.label`,
                  { defaultValue: param.name },
                )}{" "}
                ({param.minimum} - {param.maximum})
                {paramsRequireRestart && (
                  <RestartRequiredIndicator className="ml-2" />
                )}
              </Label>
              {paramStatus && (
                <FieldOverrideMarker
                  status={paramStatus}
                  onRestore={() =>
                    fieldOverride?.restore(["params", param.name])
                  }
                  disabled={isDisabled}
                />
              )}
            </div>
            <ParamInput
              id={paramId}
              param={param}
              value={params[param.name] ?? param.default}
              disabled={isDisabled}
              onCommit={(value) => handleParamCommit(param, value)}
            />
            <p className="text-xs text-muted-foreground">
              {t(
                `framePrivacy.kinds.${selectedKind.name}.params.${param.name}.description`,
                { defaultValue: param.description },
              )}
            </p>
          </div>
        );
      })}
    </div>
  );
}
