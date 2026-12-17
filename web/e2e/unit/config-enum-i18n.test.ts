import assert from "node:assert/strict";
import { test } from "node:test";
import { resolveConfigEnumLabel } from "../../src/utils/configEnumI18n.ts";

const translations: Record<string, Record<string, string>> = {
  en: {
    "recordExportChapters.none": "None",
    "recordExportChapters.recording_segments": "Recording segments",
    "recordExportChapters.review_items": "Review items",
  },
  "zh-CN": {
    "recordExportChapters.none": "无",
    "recordExportChapters.recording_segments": "录像片段",
    "recordExportChapters.review_items": "核查项",
  },
};

function translator(currentLanguage: string, available: string[]) {
  return {
    exists: (key: string, opts: { ns: string; lng: string }) =>
      available.includes(`${opts.lng}:${key}`),
    translate: (key: string, opts: { ns: string; lng: string }) =>
      available.includes(`${opts.lng}:${key}`)
        ? (translations[opts.lng]?.[key] ??
          key.split(".").pop()!.replace(/_/g, " "))
        : key.split(".").pop()!.replace(/_/g, " "),
  };
}

test("uses current language enum label", () => {
  const t = translator("zh-CN", [
    "zh-CN:recordExportChapters.review_items",
    "en:recordExportChapters.review_items",
  ]);
  assert.equal(
    resolveConfigEnumLabel({
      prefix: "recordExportChapters",
      value: "review_items",
      label: "review_items",
      currentLanguage: "zh-CN",
      translator: t,
    }),
    "核查项",
  );
});

test("falls back to English baseline when current locale key is missing", () => {
  const t = translator("fr", ["en:recordExportChapters.review_items"]);
  assert.equal(
    resolveConfigEnumLabel({
      prefix: "recordExportChapters",
      value: "review_items",
      label: "review_items",
      currentLanguage: "fr",
      translator: t,
    }),
    "Review items",
  );
});

test("optional user-defined values remain raw when absent everywhere", () => {
  const t = translator("en", []);
  assert.equal(
    resolveConfigEnumLabel({
      prefix: "detectionModels.scenes",
      optional: true,
      value: "custom_scene",
      label: "custom_scene",
      currentLanguage: "en",
      translator: t,
    }),
    "custom_scene",
  );
});

test("explicit opt-out returns raw value", () => {
  const t = translator("en", ["en:technical.value"]);
  assert.equal(
    resolveConfigEnumLabel({
      prefix: "technical",
      optOut: true,
      value: "input_tensor",
      label: "nchw",
      currentLanguage: "en",
      translator: t,
    }),
    "input_tensor",
  );
});

test("missing English baseline stays readable instead of raw snake key", () => {
  const t = translator("en", []);
  assert.equal(
    resolveConfigEnumLabel({
      prefix: "recordExportChapters",
      value: "review_items",
      label: "review_items",
      currentLanguage: "en",
      translator: t,
    }),
    "review items",
  );
});
