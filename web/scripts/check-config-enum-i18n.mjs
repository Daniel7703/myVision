import { readFileSync, readdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = dirname(fileURLToPath(import.meta.url));
const webRoot = resolve(scriptDir, "..");
const localesRoot =
  process.env.FRIGATE_CONFIG_ENUM_LOCALES_ROOT ||
  resolve(webRoot, "public/locales");
const sectionConfigsDir = resolve(
  webRoot,
  "src/components/config-form/section-configs",
);
const schemaPath = resolve(
  webRoot,
  "e2e/fixtures/mock-data/config-schema.json",
);
const allowlistArgIndex = process.argv.indexOf("--allowlist");
const allowlistPath =
  allowlistArgIndex >= 0 && process.argv[allowlistArgIndex + 1]
    ? resolve(process.argv[allowlistArgIndex + 1])
    : resolve(scriptDir, "config-enum-i18n-allowlist.json");

const schema = JSON.parse(readFileSync(schemaPath, "utf8"));
const defs = schema.$defs ?? {};
const allowlist = JSON.parse(readFileSync(allowlistPath, "utf8"));
const allowedFallbackLocales = new Set(allowlist.allowedFallbackLocales ?? []);

// Schema enum fields that are rendered in the config form with a locale
// prefix. Each prefix must be present in section-configs and in en/zh-CN.
const PREFIX_RULES = {
  "AudioTranscriptionConfig.device": "device",
  "AudioTranscriptionConfig.model_size": "modelSize",
  "ChannelRouteRule.action": "notificationChannels.action",
  "FaceRecognitionConfig.model_size": "modelSize",
  "FramePrivacyConfig.regions.mode": "framePrivacy.regions",
  "FramePrivacyConfig.regions.no_region_fallback": "framePrivacy.fallback",
  "GenAIConfig.provider": "genaiProvider",
  "GenAIConfig.transcription_protocol": "transcriptionProtocol",
  "GenAIReviewConfig.image_source": "review.imageSource",
  "GenAIReviewConfig.frame_mode": "review.frameMode",
  "GenAIReviewConfig.response_style": "review.responseStyle",
  "LicensePlateRecognitionConfig.model_size": "modelSize",
  "LoggerConfig.default": "logger.logLevel",
  "NotificationConfig.ttl": "notificationTtl",
  "PtzAutotrackConfig.zooming": "onvif.autotracking.zooming",
  "RecordExportConfig.chapters": "recordExportChapters",
  "RecordPreviewConfig.quality": "previewQuality",
  "ReviewRetainConfig.mode": "retainMode",
  "SemanticSearchConfig.model_size": "modelSize",
  "TimestampStyleConfig.position": "timestampPosition",
  "UIConfig.time_format": "ui.timeFormat",
  "UIConfig.unit_system": "ui.unitSystem",
};

// Fields intentionally displayed as raw technical identifiers or handled by a
// custom widget / outside the section config form.
const RAW_OR_EXEMPT_RULES = {
  "CameraConfig.type": "camera type is not editable in the config form",
  "ChatHarnessConfig.agent": "chat harness is not part of section config form",
  "ChatHarnessConfig.mode": "chat harness is not part of section config form",
  "CustomClassificationObjectConfig.classification_type":
    "custom classification object schema is hidden",
  "FlowLineConfig.anchor": "rendered by FlowLinesField widget",
  "ModelConfig.input_tensor": "technical model identifier (enumI18nRaw)",
  "ModelConfig.input_pixel_format": "technical model identifier (enumI18nRaw)",
  "ModelConfig.input_dtype": "technical model identifier (enumI18nRaw)",
  "ModelConfig.model_type": "technical model identifier (enumI18nRaw)",
  "TriggerConfig.type": "trigger type is not rendered in config form",
};

// Dynamic providers/choices whose keys are not schema enum values.
const DYNAMIC_PREFIXES = [
  "review.activityContext",
  "review.preferredLanguage",
  "detectionModels.scenes",
  "detectionModels.governance.tiers",
];

const errors = [];

function getPath(obj, path) {
  return path.split(".").reduce((value, key) => {
    if (!value || typeof value !== "object") {
      return undefined;
    }
    return value[key];
  }, obj);
}

function localeSettings(locale) {
  return JSON.parse(
    readFileSync(resolve(localesRoot, locale, "views/settings.json"), "utf8"),
  );
}

const en = localeSettings("en");
const zh = localeSettings("zh-CN");

// Discover enum fields from the schema. Enum fields nested in inline objects
// are reported with their dotted path (for example
// "FramePrivacyConfig.regions.mode"). Referenced definitions are visited on
// their own, so a field is never reported twice.
const schemaEnumFields = new Map();

function enumValuesOf(fieldSchema) {
  if (Array.isArray(fieldSchema.enum)) {
    return fieldSchema.enum;
  }
  const ref = fieldSchema.$ref;
  if (typeof ref === "string") {
    const refName = ref.split("/").pop();
    return defs[refName]?.enum;
  }
  return undefined;
}

function collectEnumFields(defName, properties, pathPrefix) {
  for (const [fieldName, fieldSchema] of Object.entries(properties ?? {})) {
    if (!fieldSchema || typeof fieldSchema !== "object") {
      continue;
    }
    const fieldPath = pathPrefix ? `${pathPrefix}.${fieldName}` : fieldName;
    const enumValues = enumValuesOf(fieldSchema);
    if (Array.isArray(enumValues)) {
      schemaEnumFields.set(`${defName}.${fieldPath}`, enumValues.map(String));
    }
    if (!fieldSchema.$ref && fieldSchema.properties) {
      collectEnumFields(defName, fieldSchema.properties, fieldPath);
    }
  }
}

for (const [defName, def] of Object.entries(defs)) {
  collectEnumFields(defName, def.properties, "");
}

for (const fieldKey of schemaEnumFields.keys()) {
  if (!(fieldKey in PREFIX_RULES) && !(fieldKey in RAW_OR_EXEMPT_RULES)) {
    errors.push(
      `Schema enum field ${fieldKey} has no localization rule (add enumI18nPrefix or explicit opt-out)`,
    );
  }
}
for (const fieldKey of [
  ...Object.keys(PREFIX_RULES),
  ...Object.keys(RAW_OR_EXEMPT_RULES),
]) {
  if (!schemaEnumFields.has(fieldKey)) {
    errors.push(
      `Localization rule references unknown schema field ${fieldKey}`,
    );
  }
}

// Read section config source files.
const sectionFiles = readdirSync(sectionConfigsDir)
  .filter((name) => name.endsWith(".ts") && name !== "types.ts")
  .map((name) => ({
    name,
    text: readFileSync(resolve(sectionConfigsDir, name), "utf8"),
  }));
const sectionText = sectionFiles.map((file) => file.text).join("\n");

const declaredPrefixes = new Set();
for (const file of sectionFiles) {
  for (const match of file.text.matchAll(
    /enumI18nPrefix\s*:\s*["']([^"']+)["']/g,
  )) {
    declaredPrefixes.add(match[1]);
  }
}

for (const [fieldKey, prefix] of Object.entries(PREFIX_RULES)) {
  if (!declaredPrefixes.has(prefix)) {
    errors.push(
      `Schema enum field ${fieldKey} requires prefix "${prefix}" in section configs`,
    );
  }
}

for (const fieldKey of Object.keys(RAW_OR_EXEMPT_RULES)) {
  const fieldName = fieldKey.split(".").pop();
  if (!sectionText.includes(fieldName)) {
    // Some exempt fields belong to sections not rendered by section configs.
    if (
      [
        "CameraConfig.type",
        "ChatHarnessConfig.agent",
        "ChatHarnessConfig.mode",
        "TriggerConfig.type",
        "CustomClassificationObjectConfig.classification_type",
        "FlowLineConfig.anchor",
      ].includes(fieldKey)
    ) {
      continue;
    }
    errors.push(
      `Opt-out schema field ${fieldKey} not found in section configs`,
    );
  }
}

const rawOptOutCount = (sectionText.match(/enumI18nRaw\s*:\s*true/g) ?? [])
  .length;
if (rawOptOutCount < 4) {
  errors.push(
    `Expected at least 4 enumI18nRaw technical fields in section configs, found ${rawOptOutCount}`,
  );
}

function checkPrefixObject(
  prefix,
  { exactKeys = null, allowSameValue = false } = {},
) {
  const enObj = getPath(en, prefix);
  const zhObj = getPath(zh, prefix);
  if (!enObj || typeof enObj !== "object" || Array.isArray(enObj)) {
    errors.push(`English settings missing enum prefix "${prefix}"`);
    return;
  }
  if (!zhObj || typeof zhObj !== "object" || Array.isArray(zhObj)) {
    errors.push(`zh-CN settings missing enum prefix "${prefix}"`);
    return;
  }

  const enKeys = Object.keys(enObj).sort();
  const zhKeys = Object.keys(zhObj).sort();
  if (JSON.stringify(enKeys) !== JSON.stringify(zhKeys)) {
    errors.push(
      `zh-CN keys for "${prefix}" (${zhKeys.join(", ")}) do not match English (${enKeys.join(", ")})`,
    );
  }
  if (exactKeys) {
    const expected = [...exactKeys].sort();
    if (JSON.stringify(enKeys) !== JSON.stringify(expected)) {
      errors.push(
        `English keys for "${prefix}" are [${enKeys.join(", ")}], expected schema enum values [${expected.join(", ")}]`,
      );
    }
  }
  for (const [key, value] of Object.entries(enObj)) {
    if (typeof value !== "string" || !value.trim()) {
      errors.push(
        `English enum label ${prefix}.${key} must be a non-empty string`,
      );
    } else if (
      !allowSameValue &&
      value.trim() === key &&
      key === key.toLowerCase()
    ) {
      errors.push(
        `English enum label ${prefix}.${key} still displays the raw value`,
      );
    }
  }
  for (const [key, value] of Object.entries(zhObj)) {
    if (typeof value !== "string" || !value.trim()) {
      errors.push(
        `zh-CN enum label ${prefix}.${key} must be a non-empty string`,
      );
    } else if (
      !allowSameValue &&
      value.trim() === key &&
      key !== key.toUpperCase()
    ) {
      errors.push(
        `zh-CN enum label ${prefix}.${key} still displays the raw value`,
      );
    }
  }
}

for (const [fieldKey, prefix] of Object.entries(PREFIX_RULES)) {
  const values = schemaEnumFields.get(fieldKey) ?? [];
  checkPrefixObject(prefix, { exactKeys: values });
}
for (const prefix of DYNAMIC_PREFIXES) {
  if (!declaredPrefixes.has(prefix)) {
    errors.push(
      `Dynamic enum prefix "${prefix}" not declared in section configs`,
    );
  }
  checkPrefixObject(prefix);
}
for (const prefix of declaredPrefixes) {
  if (PREFIX_RULESHasValue(prefix) || DYNAMIC_PREFIXES.includes(prefix)) {
    continue;
  }
  errors.push(`Unknown enumI18nPrefix "${prefix}" in section configs`);
}

function PREFIX_RULESHasValue(prefix) {
  return Object.values(PREFIX_RULES).includes(prefix);
}

// Check other locales: translated keys must not be stale/mismatched, and
// missing keys are allowed only for explicitly allowlisted fallback locales.
const locales = readdirSync(localesRoot, { withFileTypes: true })
  .filter((entry) => entry.isDirectory())
  .map((entry) => entry.name)
  .sort();

for (const locale of locales) {
  if (locale === "en" || locale === "zh-CN") {
    continue;
  }
  let data;
  try {
    data = localeSettings(locale);
  } catch {
    // A locale without settings.json is not relevant to config enums.
    continue;
  }
  let missing = 0;
  for (const prefix of declaredPrefixes) {
    const enObj = getPath(en, prefix);
    if (!enObj || typeof enObj !== "object") continue;
    const localObj = getPath(data, prefix);
    if (localObj === undefined) {
      missing += 1;
      continue;
    }
    if (typeof localObj !== "object" || Array.isArray(localObj)) {
      errors.push(`${locale}: enum prefix "${prefix}" must be an object`);
      continue;
    }
    const expectedKeys = new Set(Object.keys(enObj));
    for (const key of Object.keys(localObj)) {
      if (!expectedKeys.has(key)) {
        errors.push(
          `${locale}: stale enum key "${prefix}.${key}" (reported by ${locale}/views/settings.json)`,
        );
      }
    }
    for (const key of expectedKeys) {
      if (!(key in localObj)) {
        missing += 1;
      } else if (
        typeof localObj[key] !== "string" ||
        !localObj[key].trim() ||
        (localObj[key].trim() === key && key === key.toLowerCase())
      ) {
        errors.push(
          `${locale}: enum label "${prefix}.${key}" must be a localized non-raw string`,
        );
      }
    }
  }
  if (missing > 0 && !allowedFallbackLocales.has(locale)) {
    errors.push(
      `${locale}: ${missing} config enum label(s) missing and locale is not in the allowed fallback list`,
    );
  }
}

if (errors.length > 0) {
  console.error("Config enum i18n check failed:");
  for (const error of errors) {
    console.error(` - ${error}`);
  }
  process.exit(1);
}

console.log(
  `Config enum i18n check passed: ${Object.keys(PREFIX_RULES).length} schema enum fields, ${declaredPrefixes.size} prefixes, ${locales.length} locales (${allowedFallbackLocales.size} allowlisted for English fallback).`,
);
