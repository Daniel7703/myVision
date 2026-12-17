// Select Widget - maps to shadcn/ui Select
import type { WidgetProps } from "@rjsf/utils";
import { useTranslation } from "react-i18next";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { getSizedFieldClassName } from "../utils";
import { resolveConfigEnumLabel } from "@/utils/configEnumI18n";

export function SelectWidget(props: WidgetProps) {
  const {
    id,
    options,
    value,
    disabled,
    readonly,
    onChange,
    placeholder,
    schema,
  } = props;

  const { t, i18n } = useTranslation(["views/settings"]);
  const { enumOptions = [] } = options;
  const enumI18nPrefix = options["enumI18nPrefix"] as string | undefined;
  const enumI18nOptional = options["enumI18nOptional"] === true;
  const enumI18nRaw = options["enumI18nRaw"] === true;
  const fieldClassName = getSizedFieldClassName(options, "sm");
  const currentLanguage = i18n.resolvedLanguage || i18n.language || "en";

  const getLabel = (option: { value: unknown; label: string }) =>
    resolveConfigEnumLabel({
      prefix: enumI18nPrefix,
      optional: enumI18nOptional,
      optOut: enumI18nRaw,
      value: option.value,
      label: option.label,
      currentLanguage,
      translator: {
        exists: (key, opts) => i18n.exists(key, { ns: opts.ns, lng: opts.lng }),
        translate: (key, opts) => t(key, { ns: opts.ns, lng: opts.lng }),
      },
    });

  return (
    <Select
      value={value?.toString() ?? ""}
      onValueChange={(val) => {
        // Convert back to original type if needed
        const enumVal = enumOptions.find(
          (opt: { value: unknown }) => opt.value?.toString() === val,
        );
        onChange(enumVal ? enumVal.value : val);
      }}
      disabled={disabled || readonly}
    >
      <SelectTrigger id={id} className={fieldClassName}>
        <SelectValue placeholder={placeholder || schema.title || "Select..."} />
      </SelectTrigger>
      <SelectContent>
        {enumOptions.map((option: { value: unknown; label: string }) => (
          <SelectItem key={String(option.value)} value={String(option.value)}>
            {getLabel(option)}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
