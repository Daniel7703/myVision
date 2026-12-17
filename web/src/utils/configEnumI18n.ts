export type ConfigEnumTranslator = {
  exists: (key: string, options: { ns: string; lng: string }) => boolean;
  translate: (key: string, options: { ns: string; lng: string }) => string;
};

export function resolveConfigEnumLabel({
  prefix,
  optional,
  optOut,
  value,
  label,
  currentLanguage,
  translator,
}: {
  prefix?: string;
  optional?: boolean;
  optOut?: boolean;
  value: unknown;
  label: string;
  currentLanguage: string;
  translator: ConfigEnumTranslator;
}): string {
  if (optOut) {
    return String(value ?? label ?? "");
  }

  if (!prefix) {
    return label;
  }

  const key = `${prefix}.${value}`;
  const ns = "views/settings";
  const language = currentLanguage || "en";

  const hasCurrent = translator.exists(key, { ns, lng: language });
  const hasEnglish = translator.exists(key, { ns, lng: "en" });

  if (optional && !hasCurrent && !hasEnglish) {
    return String(value ?? label ?? "");
  }

  if (hasCurrent) {
    return translator.translate(key, { ns, lng: language });
  }
  if (hasEnglish) {
    return translator.translate(key, { ns, lng: "en" });
  }

  // Missing English baseline is reported by check-config-enum-i18n. Keep the
  // UI readable instead of exposing the raw enum identifier.
  return translator.translate(key, { ns, lng: "en" });
}
