/**
 * Per-camera notification channel selection -- unit level.
 *
 * The channel column writes the complete camera notifications section through
 * the pending data of the page, so a save must neither turn the other keys of
 * the section into deletions nor write the server-computed
 * `enabled_in_config`. "Select all" removes the `channels` key so the camera
 * follows every enabled channel again.
 *
 * `buildOverrides` is mirrored from `src/utils/configUtil.ts` because that
 * module resolves `@/` paths at runtime and cannot be loaded by
 * `node --experimental-strip-types`.
 */

import assert from "node:assert/strict";
import { test } from "node:test";
import { isDeepStrictEqual } from "node:util";

import {
  buildCameraChannelSection,
  isEveryChannelSelected,
  readChannelSelection,
  selectAllChannels,
  toggleChannelSelection,
} from "../../src/utils/notificationChannels.ts";

type JsonObject = Record<string, unknown>;

const WEB_PUSH = "web_push";
const OPTIONS = [WEB_PUSH, "telegram", "discord"];
/** `discord` is disabled or unavailable, so it may not be selected. */
const SELECTABLE = [WEB_PUSH, "telegram"];

/** Mirrors `isJsonObject` from `src/lib/utils.ts`. */
function isJsonObject(value: unknown): value is JsonObject {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

/** Mirrors `buildOverrides` from `src/utils/configUtil.ts`. */
function buildOverrides(
  current: unknown,
  base: unknown,
  defaults: unknown,
  context?: { key?: string; explicitEmptyArrayKeys?: ReadonlySet<string> },
): unknown {
  if (current === null || current === undefined || current === "") {
    return undefined;
  }

  if (Array.isArray(current)) {
    const isExplicitEmpty =
      context?.key !== undefined &&
      context.explicitEmptyArrayKeys?.has(context.key) === true;
    if (
      current.length === 0 &&
      !isExplicitEmpty &&
      (base === undefined || base === null) &&
      (defaults === undefined || defaults === null)
    ) {
      return undefined;
    }
    if (
      (base === undefined &&
        defaults !== undefined &&
        isDeepStrictEqual(current, defaults)) ||
      isDeepStrictEqual(current, base)
    ) {
      return undefined;
    }

    if (Array.isArray(base) && base.length === current.length) {
      const baseItems = base;
      const defaultItems = Array.isArray(defaults) ? defaults : undefined;
      const unchanged = current.every(
        (item, index) =>
          buildOverrides(item, baseItems[index], defaultItems?.[index]) ===
          undefined,
      );

      if (unchanged) {
        return undefined;
      }
    }

    return current;
  }

  if (isJsonObject(current)) {
    const currentObj = current;
    const baseObj = isJsonObject(base) ? base : undefined;
    const defaultsObj = isJsonObject(defaults) ? defaults : undefined;

    const result: JsonObject = {};
    for (const [key, value] of Object.entries(currentObj)) {
      if (
        (value === undefined || value === null) &&
        baseObj &&
        baseObj[key] !== undefined &&
        baseObj[key] !== null
      ) {
        result[key] = "";
        continue;
      }
      const overrideValue = buildOverrides(
        value,
        baseObj ? baseObj[key] : undefined,
        defaultsObj ? defaultsObj[key] : undefined,
        { ...context, key },
      );
      if (overrideValue !== undefined) {
        result[key] = overrideValue;
      }
    }

    if (baseObj) {
      for (const [key, baseValue] of Object.entries(baseObj)) {
        if (Object.prototype.hasOwnProperty.call(currentObj, key)) {
          continue;
        }
        if (baseValue === undefined) {
          continue;
        }
        result[key] = "";
      }
    }

    return Object.keys(result).length > 0 ? result : undefined;
  }

  if (
    base === undefined &&
    defaults !== undefined &&
    isDeepStrictEqual(current, defaults)
  ) {
    return undefined;
  }

  if (isDeepStrictEqual(current, base)) {
    return undefined;
  }

  return current;
}

/** A camera notifications section as `GET /config` returns it. */
function savedSection(): JsonObject {
  return {
    enabled: false,
    email: null,
    cooldown: 0,
    ttl: "immediate",
    enabled_in_config: false,
  };
}

/** Schema defaults of the camera notifications section. */
function schemaDefaults(): JsonObject {
  return {
    enabled: false,
    email: null,
    cooldown: 0,
    ttl: "immediate",
    enabled_in_config: null,
    channels: null,
  };
}

/**
 * The camera scope hides these fields, so `prepareSectionSavePayload` strips
 * them from the saved section before it becomes the base of the diff.
 */
function savedBase(section: JsonObject): JsonObject {
  const base = { ...section };
  delete base.enabled_in_config;
  delete base.email;
  delete base.ttl;
  return base;
}

/**
 * `prepareSectionSavePayload` compares the notifications section with this
 * context, so an empty `channels` list survives the diff as an explicit
 * "send to no channel" instead of being dropped as "nothing set".
 */
const NOTIFICATIONS_CONTEXT = {
  explicitEmptyArrayKeys: new Set(["channels"]),
};

test("a selection writes the complete camera section without the server computed field", () => {
  const section = buildCameraChannelSection(savedSection(), [
    WEB_PUSH,
    "telegram",
  ]);

  assert.deepEqual(section, {
    enabled: false,
    email: null,
    cooldown: 0,
    ttl: "immediate",
    channels: [WEB_PUSH, "telegram"],
  });
  assert.equal("enabled_in_config" in (section ?? {}), false);
});

test("select all removes the channels key and keeps the rest of the section", () => {
  const saved = { ...savedSection(), channels: [WEB_PUSH, "telegram"] };
  const section = buildCameraChannelSection(saved, selectAllChannels());

  assert.deepEqual(section, {
    enabled: false,
    email: null,
    cooldown: 0,
    ttl: "immediate",
  });
  assert.equal("channels" in (section ?? {}), false);
});

test("the written selection does not share its array with the caller", () => {
  const selection = [WEB_PUSH];
  const section = buildCameraChannelSection(savedSection(), selection);

  (section?.channels as string[]).push("telegram");

  assert.deepEqual(selection, [WEB_PUSH]);
});

test("a channel change is the only override the save payload carries", () => {
  const saved = savedSection();
  const pending = buildCameraChannelSection(saved, [WEB_PUSH]);

  assert.deepEqual(
    buildOverrides(
      pending,
      savedBase(saved),
      schemaDefaults(),
      NOTIFICATIONS_CONTEXT,
    ),
    { channels: [WEB_PUSH] },
  );
});

test("select all deletes a saved selection through the save payload", () => {
  const saved = { ...savedSection(), channels: [WEB_PUSH, "telegram"] };
  const pending = buildCameraChannelSection(saved, selectAllChannels());

  assert.deepEqual(
    buildOverrides(
      pending,
      savedBase(saved),
      schemaDefaults(),
      NOTIFICATIONS_CONTEXT,
    ),
    { channels: "" },
  );
});

test("an unchanged selection produces no overrides", () => {
  const saved = { ...savedSection(), channels: [WEB_PUSH] };
  const pending = buildCameraChannelSection(saved, [WEB_PUSH]);

  assert.equal(
    buildOverrides(
      pending,
      savedBase(saved),
      schemaDefaults(),
      NOTIFICATIONS_CONTEXT,
    ),
    undefined,
  );
});

test("a camera without a selection produces no overrides", () => {
  const saved = savedSection();
  const pending = buildCameraChannelSection(saved, selectAllChannels());

  assert.equal(
    buildOverrides(
      pending,
      savedBase(saved),
      schemaDefaults(),
      NOTIFICATIONS_CONTEXT,
    ),
    undefined,
  );
});

test("an explicit empty selection is written to the save payload", () => {
  // Unset means every enabled channel, so "no channel" is a real choice and
  // must not be dropped as "nothing set".
  const saved = savedSection();
  const pending = buildCameraChannelSection(saved, []);

  assert.deepEqual(
    buildOverrides(
      pending,
      savedBase(saved),
      schemaDefaults(),
      NOTIFICATIONS_CONTEXT,
    ),
    { channels: [] },
  );
});

test("an inherited email or ttl becomes a camera override of the save payload", () => {
  // The camera scope hides both fields, so the complete section carries the
  // values the camera inherits from the global section into the diff.
  const saved = {
    ...savedSection(),
    email: "ops@example.test",
    ttl: "reliable",
  };
  const pending = buildCameraChannelSection(saved, [WEB_PUSH]);

  assert.deepEqual(
    buildOverrides(
      pending,
      savedBase(saved),
      schemaDefaults(),
      NOTIFICATIONS_CONTEXT,
    ),
    {
      email: "ops@example.test",
      ttl: "reliable",
      channels: [WEB_PUSH],
    },
  );
});

test("an absent or null selection reads as every channel", () => {
  assert.equal(readChannelSelection(savedSection()), null);
  assert.equal(
    readChannelSelection({ ...savedSection(), channels: null }),
    null,
  );
  assert.deepEqual(
    readChannelSelection({ channels: [WEB_PUSH, 7, "telegram"] }),
    [WEB_PUSH, "telegram"],
  );
});

test("an unset selection starts from the channels that may be selected", () => {
  assert.deepEqual(
    toggleChannelSelection(null, OPTIONS, SELECTABLE, "telegram", false),
    [WEB_PUSH],
  );
  assert.deepEqual(
    toggleChannelSelection(null, OPTIONS, SELECTABLE, WEB_PUSH, false),
    ["telegram"],
  );
});

test("a saved selection keeps a channel that cannot be selected", () => {
  assert.deepEqual(
    toggleChannelSelection(
      [WEB_PUSH, "discord"],
      OPTIONS,
      SELECTABLE,
      WEB_PUSH,
      false,
    ),
    ["discord"],
  );
});

test("selecting every option removes the field", () => {
  assert.equal(
    toggleChannelSelection(
      [WEB_PUSH],
      [WEB_PUSH, "telegram"],
      [WEB_PUSH, "telegram"],
      "telegram",
      true,
    ),
    null,
  );
});

test("selecting every selectable option stays an explicit list", () => {
  assert.deepEqual(
    toggleChannelSelection([WEB_PUSH], OPTIONS, SELECTABLE, "telegram", true),
    [WEB_PUSH, "telegram"],
  );
});

test("select all is checked for an unset and for a full selection", () => {
  assert.equal(isEveryChannelSelected(null, SELECTABLE), true);
  assert.equal(
    isEveryChannelSelected([WEB_PUSH, "telegram"], SELECTABLE),
    true,
  );
  assert.equal(isEveryChannelSelected([WEB_PUSH], SELECTABLE), false);
});
