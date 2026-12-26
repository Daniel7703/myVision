/**
 * Pure helpers for the per-camera notification channel selection.
 *
 * A camera stores its selection in `cameras.<name>.notifications.channels`.
 * An unset field means every channel, so "select all" removes the field
 * instead of writing a list.
 */

import type {
  ConfigSectionData,
  JsonObject,
  JsonValue,
} from "@/types/configForm";

/** Reserved channel name that selects browser push. */
export const WEB_PUSH_CHANNEL = "web_push";

/** Camera notifications field that holds the channel selection. */
export const NOTIFICATION_CHANNELS_FIELD = "channels";

/**
 * Fields the backend computes for every camera. Pending data must not carry
 * them, because a value the form never shows would be saved as a camera
 * override.
 */
export const SERVER_COMPUTED_NOTIFICATION_FIELDS = ["enabled_in_config"];

/** `null` means every channel, which is stored by leaving the field unset. */
export type ChannelSelection = readonly string[] | null;

type UnknownRecord = Record<string, unknown>;

function isPlainObject(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Copies a config value into a JSON payload without sharing references. */
function cloneValue(value: unknown): JsonValue {
  if (Array.isArray(value)) {
    return value.map((item) => (item === undefined ? null : cloneValue(item)));
  }

  if (isPlainObject(value)) {
    const cloned: JsonObject = {};

    for (const [key, item] of Object.entries(value)) {
      if (item !== undefined) {
        cloned[key] = cloneValue(item);
      }
    }

    return cloned;
  }

  return value as JsonValue;
}

/**
 * Reads the selection of a camera notifications section. An absent or null
 * field means every channel.
 */
export function readChannelSelection(section: unknown): ChannelSelection {
  if (!isPlainObject(section)) {
    return null;
  }

  const value = section[NOTIFICATION_CHANNELS_FIELD];

  if (!Array.isArray(value)) {
    return null;
  }

  return value.filter((item): item is string => typeof item === "string");
}

/**
 * Builds the pending camera notifications section for a selection.
 *
 * The whole section is carried over, minus the server-computed fields, so a
 * save writes the selection without deleting the other keys of the section.
 * A `null` selection removes the `channels` field, which is how a camera goes
 * back to following every channel.
 *
 * @param section Saved or pending camera notifications section.
 * @param selection Channels to keep, or `null` for every channel.
 * @returns The complete section to write, or `null` when there is none.
 */
export function buildCameraChannelSection(
  section: unknown,
  selection: ChannelSelection,
): ConfigSectionData | null {
  if (!isPlainObject(section)) {
    return null;
  }

  const next: JsonObject = {};

  for (const [key, value] of Object.entries(section)) {
    if (
      SERVER_COMPUTED_NOTIFICATION_FIELDS.includes(key) ||
      value === undefined
    ) {
      continue;
    }

    next[key] = cloneValue(value);
  }

  if (selection === null) {
    delete next[NOTIFICATION_CHANNELS_FIELD];
  } else {
    next[NOTIFICATION_CHANNELS_FIELD] = [...selection];
  }

  return next;
}

/** True when the selection covers every given option. */
export function isEveryChannelSelected(
  selection: ChannelSelection,
  optionNames: readonly string[],
): boolean {
  if (selection === null) {
    return true;
  }

  return optionNames.every((name) => selection.includes(name));
}

/**
 * Turns a set of selected names into a selection. A selection that covers
 * every option is stored as `null`, so the camera keeps following channels
 * that are added later.
 */
function normalizeSelection(
  selected: Set<string>,
  optionNames: readonly string[],
): ChannelSelection {
  if (
    optionNames.length > 0 &&
    optionNames.every((name) => selected.has(name))
  ) {
    return null;
  }

  return optionNames.filter((name) => selected.has(name));
}

/**
 * Toggles one channel of a selection.
 *
 * An unset selection starts from the channels that may be selected, so a
 * channel that cannot be selected is never added by a toggle. A channel that a
 * saved selection already holds stays in the selection until it is unchecked.
 *
 * @param selection Current selection, `null` for every channel.
 * @param optionNames Every option of the column.
 * @param selectableNames Options that may be selected.
 * @param name Channel to toggle.
 * @param checked Whether the channel is selected afterwards.
 */
export function toggleChannelSelection(
  selection: ChannelSelection,
  optionNames: readonly string[],
  selectableNames: readonly string[],
  name: string,
  checked: boolean,
): ChannelSelection {
  const selected = new Set(selection ?? selectableNames);

  if (checked) {
    selected.add(name);
  } else {
    selected.delete(name);
  }

  return normalizeSelection(selected, optionNames);
}

/**
 * Selects every channel by removing the field, so the camera follows every
 * enabled channel again.
 */
export function selectAllChannels(): ChannelSelection {
  return null;
}
