import {
  ADDITIONAL_PROPERTY_FLAG,
  FormContextType,
  getUiOptions,
  RJSFSchema,
  StrictRJSFSchema,
  WrapIfAdditionalTemplateProps,
} from "@rjsf/utils";
import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type FocusEvent,
} from "react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";
import { useTranslation } from "react-i18next";
import { LuTrash2 } from "react-icons/lu";
import type { ConfigFormContext } from "@/types/configForm";
import { AdditionalPropertyRowContext } from "./additionalPropertyRowContext";

const KEY_SIZE_CLASSES = {
  sm: { key: "md:col-span-2", value: "md:col-span-9" },
  md: { key: "md:col-span-4", value: "md:col-span-7" },
  lg: { key: "md:col-span-7", value: "md:col-span-4" },
} as const;

type AdditionalPropertyKeySize = keyof typeof KEY_SIZE_CLASSES;

export function WrapIfAdditionalTemplate<
  T = unknown,
  S extends StrictRJSFSchema = RJSFSchema,
  F extends FormContextType = FormContextType,
>(props: WrapIfAdditionalTemplateProps<T, S, F>) {
  const {
    classNames,
    style,
    children,
    disabled,
    id,
    label,
    displayLabel,
    onRemoveProperty,
    onKeyRenameBlur,
    readonly,
    required,
    registry,
    schema,
    uiSchema,
  } = props;

  const { t } = useTranslation(["views/settings"]);

  const additional = ADDITIONAL_PROPERTY_FLAG in schema;

  const uiOptions = getUiOptions(uiSchema);
  const keyIsReadonly = uiOptions.additionalPropertyKeyReadonly === true;

  const keyLabelKey =
    typeof uiOptions.additionalPropertyKeyLabel === "string"
      ? uiOptions.additionalPropertyKeyLabel
      : undefined;
  const keyPlaceholderKey =
    typeof uiOptions.additionalPropertyKeyPlaceholder === "string"
      ? uiOptions.additionalPropertyKeyPlaceholder
      : undefined;
  const valueLabelKey =
    typeof uiOptions.additionalPropertyValueLabel === "string"
      ? uiOptions.additionalPropertyValueLabel
      : undefined;
  const keyPattern =
    typeof uiOptions.additionalPropertyKeyPattern === "string"
      ? uiOptions.additionalPropertyKeyPattern
      : undefined;
  const preventKeyRename = uiOptions.preventKeyRename === true;
  const stackedLayout = uiOptions.additionalPropertyLayout === "stacked";

  const keySize =
    typeof uiOptions.additionalPropertyKeySize === "string" &&
    uiOptions.additionalPropertyKeySize in KEY_SIZE_CLASSES
      ? (uiOptions.additionalPropertyKeySize as AdditionalPropertyKeySize)
      : "sm";
  const keySpanClass = KEY_SIZE_CLASSES[keySize].key;
  const valueSpanClass = KEY_SIZE_CLASSES[keySize].value;

  const formContext = registry?.formContext as ConfigFormContext | undefined;

  // optionally, lock the key once it's been saved
  const baseline = formContext?.baselineFormData;
  const keyLocked =
    preventKeyRename &&
    typeof label === "string" &&
    !!baseline &&
    Object.prototype.hasOwnProperty.call(baseline, label);

  // controlled key value so we can validate live and block invalid renames.
  const [keyValue, setKeyValue] = useState<string>(label ?? "");
  useEffect(() => {
    setKeyValue(label ?? "");
  }, [label]);

  // True while the value is a collapsed card. See AdditionalPropertyRowContext.
  const [valueCardCollapsed, setValueCardCollapsed] = useState(false);
  const registerValueCard = useCallback(
    (cardCollapsed: boolean | undefined) =>
      setValueCardCollapsed(cardCollapsed === true),
    [],
  );

  const keyRegex = useMemo(
    () => (keyPattern ? new RegExp(keyPattern) : undefined),
    [keyPattern],
  );
  const keyError = useMemo(() => {
    if (!keyRegex || keyLocked) return null;
    if (!keyRegex.test(keyValue)) {
      return t("configForm.additionalProperties.keyPatternError", {
        ns: "views/settings",
        defaultValue:
          "Use only letters, numbers, hyphens, and underscores (no spaces)",
      });
    }
    return null;
  }, [keyRegex, keyLocked, keyValue, t]);

  if (!additional) {
    return (
      <div className={classNames} style={style}>
        {children}
      </div>
    );
  }

  const keyId = `${id}-key`;
  const keyLabel = keyLabelKey
    ? t(keyLabelKey, { ns: "views/settings" })
    : t("configForm.additionalProperties.keyLabel", { ns: "views/settings" });
  const valueLabel = valueLabelKey
    ? t(valueLabelKey, { ns: "views/settings" })
    : t("configForm.additionalProperties.valueLabel", {
        ns: "views/settings",
      });
  const keyPlaceholder = keyPlaceholderKey
    ? t(keyPlaceholderKey, { ns: "views/settings" })
    : t("configForm.additionalProperties.keyPlaceholder", {
        ns: "views/settings",
      });
  const removeLabel = t("configForm.additionalProperties.remove", {
    ns: "views/settings",
  });

  const commitKeyRename = (e: FocusEvent<HTMLInputElement>) => {
    if (readonly) return;
    if (keyError) return;
    onKeyRenameBlur?.(e);
  };

  const renderKeyBlock = (className: string) => (
    <div className={className}>
      {displayLabel && <Label htmlFor={keyId}>{keyLabel}</Label>}
      {keyLocked ? (
        <div
          id={keyId}
          className="flex items-center break-all text-sm text-primary-variant"
        >
          {label}
        </div>
      ) : (
        <>
          <Input
            id={keyId}
            name={keyId}
            required={required}
            value={keyValue}
            placeholder={keyPlaceholder}
            disabled={disabled || readonly}
            onChange={(e) => setKeyValue(e.target.value)}
            onBlur={!readonly ? commitKeyRename : undefined}
            aria-invalid={keyError ? true : undefined}
            // Fills the key block when the row stretches it to the height of
            // a collapsed value card
            className="grow"
          />
          {keyError && <p className="text-xs text-destructive">{keyError}</p>}
        </>
      )}
    </div>
  );

  const renderValueBlock = (className: string) => (
    <div className={className}>
      {!keyIsReadonly && displayLabel && (
        <Label htmlFor={id}>{valueLabel}</Label>
      )}
      <div className="min-w-0">{children}</div>
    </div>
  );

  const removeButton = (
    <Button
      type="button"
      variant="ghost"
      size="icon"
      onClick={onRemoveProperty}
      disabled={disabled || readonly}
      aria-label={removeLabel}
      title={removeLabel}
    >
      <LuTrash2 className="h-4 w-4" />
    </Button>
  );

  // The key input and a collapsed value card get the same height. Both
  // blocks become flex columns so their labels have the same height and
  // the tops line up; the key input then grows to fill its block. Only the
  // two column layout needs this.
  const stretchKey = valueCardCollapsed && !keyIsReadonly;

  if (stackedLayout) {
    return (
      <AdditionalPropertyRowContext.Provider value={registerValueCard}>
        <div
          className={cn("space-y-3 rounded-lg bg-secondary p-4", classNames)}
          style={style}
        >
          <div className="flex items-start justify-between gap-2">
            {!keyIsReadonly && renderKeyBlock("min-w-0 flex-1 space-y-2")}
            {!keyIsReadonly && <div className="shrink-0">{removeButton}</div>}
          </div>
          {renderValueBlock("space-y-2")}
        </div>
      </AdditionalPropertyRowContext.Provider>
    );
  }

  return (
    <AdditionalPropertyRowContext.Provider value={registerValueCard}>
      <div
        className={cn(
          "grid grid-cols-12 items-start gap-2",
          stretchKey && "md:items-stretch",
          classNames,
        )}
        style={style}
      >
        {!keyIsReadonly &&
          renderKeyBlock(
            cn(
              "col-span-12 space-y-2",
              stretchKey && "md:flex md:flex-col",
              keySpanClass,
            ),
          )}
        {renderValueBlock(
          cn(
            "col-span-12 space-y-2",
            stretchKey && "md:flex md:flex-col",
            !keyIsReadonly && valueSpanClass,
          ),
        )}
        {!keyIsReadonly && (
          <div className="col-span-12 flex items-center self-start md:col-span-1 md:justify-center">
            {removeButton}
          </div>
        )}
      </div>
    </AdditionalPropertyRowContext.Provider>
  );
}

export default WrapIfAdditionalTemplate;
