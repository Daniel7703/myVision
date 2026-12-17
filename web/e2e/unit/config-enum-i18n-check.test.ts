import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const webRoot = resolve(__dirname, "../..");
const script = resolve(webRoot, "scripts/check-config-enum-i18n.mjs");
const enSettings = resolve(webRoot, "public/locales/en/views/settings.json");
const zhSettings = resolve(webRoot, "public/locales/zh-CN/views/settings.json");
const allowlistPath = resolve(
  webRoot,
  "scripts/config-enum-i18n-allowlist.json",
);

function prepareLocalesRoot() {
  const root = mkdtempSync(resolve(tmpdir(), "config-enum-i18n-"));
  for (const [locale, source] of [
    ["en", enSettings],
    ["zh-CN", zhSettings],
  ] as const) {
    const targetDir = resolve(root, locale, "views");
    mkdirSync(targetDir, { recursive: true });
    copyFileSync(source, resolve(targetDir, "settings.json"));
  }
  return root;
}

function runCheck(localesRoot: string, allowlist = allowlistPath) {
  return spawnSync(process.execPath, [script, "--allowlist", allowlist], {
    encoding: "utf-8",
    env: {
      ...process.env,
      FRIGATE_CONFIG_ENUM_LOCALES_ROOT: localesRoot,
    },
  });
}

test("reports missing enum keys for a locale outside the fallback allowlist", () => {
  const localesRoot = prepareLocalesRoot();
  try {
    const localeDir = resolve(localesRoot, "xx", "views");
    mkdirSync(localeDir, { recursive: true });
    writeFileSync(resolve(localeDir, "settings.json"), "{}");

    const result = runCheck(localesRoot);
    assert.notEqual(result.status, 0);
    assert.match(
      result.stderr,
      /xx: .* config enum label\(s\) missing and locale is not in the allowed fallback list/,
    );
  } finally {
    rmSync(localesRoot, { recursive: true, force: true });
  }
});

test("reports missing English baseline enum prefix", () => {
  const localesRoot = prepareLocalesRoot();
  try {
    const enPath = resolve(localesRoot, "en", "views", "settings.json");
    const enData = JSON.parse(readFileSync(enPath, "utf-8")) as Record<
      string,
      unknown
    >;
    delete enData.recordExportChapters;
    writeFileSync(enPath, JSON.stringify(enData));

    const result = runCheck(localesRoot);
    assert.notEqual(result.status, 0);
    assert.match(
      result.stderr,
      /English settings missing enum prefix "recordExportChapters"/,
    );
  } finally {
    rmSync(localesRoot, { recursive: true, force: true });
  }
});
