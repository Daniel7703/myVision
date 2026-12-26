/** Pure helpers that compute which frame privacy fields a save must write. */

import type { JsonObject, JsonValue } from "@/types/configForm";

/**
 * Fields the backend replaces as a whole instead of merging key by key.
 * Writing a single key of one of these fields would silently change the
 * other items, so they are always written as the complete current object.
 */
export const FRAME_PRIVACY_WHOLE_OBJECT_FIELDS = [
  "params",
  "surfaces",
] as const;

/** Field whose leaves fall back to the global value one by one. */
export const FRAME_PRIVACY_REGION_FIELD = "regions";

/**
 * Result of comparing the form values with the baseline.
 *
 * `delete` means no field differs, so the caller removes the whole section
 * (the camera page sends `frame_privacy: ""`, the global page sends nothing).
 */
export type FramePrivacyWritePlan =
  { kind: "delete" } | { kind: "write"; fields: JsonObject };

type UnknownRecord = Record<string, unknown>;

const WHOLE_OBJECT_FIELDS: readonly string[] =
  FRAME_PRIVACY_WHOLE_OBJECT_FIELDS;

function isPlainObject(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Collapses empty values so form artifacts (null, empty strings, cleared
 * additional property rows) do not count as changes.
 */
function normalizeValue(value: unknown): unknown {
  if (value === null || value === undefined || value === "") {
    return undefined;
  }

  if (Array.isArray(value)) {
    return value.map((item) => normalizeValue(item));
  }

  if (isPlainObject(value)) {
    const normalized: UnknownRecord = {};

    for (const [key, item] of Object.entries(value)) {
      const normalizedItem = normalizeValue(item);

      if (normalizedItem !== undefined) {
        normalized[key] = normalizedItem;
      }
    }

    return Object.keys(normalized).length > 0 ? normalized : undefined;
  }

  return value;
}

function deepEqual(left: unknown, right: unknown): boolean {
  if (left === right) {
    return true;
  }

  if (
    typeof left === "number" &&
    typeof right === "number" &&
    Number.isNaN(left) &&
    Number.isNaN(right)
  ) {
    return true;
  }

  if (Array.isArray(left) || Array.isArray(right)) {
    if (!Array.isArray(left) || !Array.isArray(right)) {
      return false;
    }

    if (left.length !== right.length) {
      return false;
    }

    return left.every((item, index) => deepEqual(item, right[index]));
  }

  if (isPlainObject(left) && isPlainObject(right)) {
    const leftKeys = Object.keys(left);
    const rightKeys = Object.keys(right);

    if (leftKeys.length !== rightKeys.length) {
      return false;
    }

    return leftKeys.every(
      (key) => key in right && deepEqual(left[key], right[key]),
    );
  }

  return false;
}

function differs(formValue: unknown, baselineValue: unknown): boolean {
  return !deepEqual(normalizeValue(formValue), normalizeValue(baselineValue));
}

/**
 * Copies a form value into a JSON payload. Object entries without a value are
 * dropped and array items without a value become null, which is what the
 * browser would send on the wire anyway.
 */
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

function objectItemsDiffer(
  formObject: UnknownRecord,
  baselineObject: UnknownRecord,
): boolean {
  const keys = new Set([
    ...Object.keys(formObject),
    ...Object.keys(baselineObject),
  ]);

  for (const key of keys) {
    if (differs(formObject[key], baselineObject[key])) {
      return true;
    }
  }

  return false;
}

/**
 * Computes the fields a frame privacy save must write.
 *
 * The baseline is the global effective value for a camera page, or the
 * current global effective value for the global page. Scalars, arrays and
 * every `regions` leaf are written only when they differ from the baseline,
 * so a field that was restored to the global value is not written and keeps
 * following the global default. `params` and `surfaces` are written as the
 * complete current object as soon as one of their items differs, because the
 * backend replaces them as a whole. Unknown fields are passed through so the
 * backend stays the validator and rejects them with a readable reason.
 *
 * @param formData Current form values for the section.
 * @param baseline Effective values the section is compared against.
 * @returns The fields to write, or the marker that removes the whole section.
 */
export function buildFramePrivacyWritePlan(
  formData: unknown,
  baseline: unknown,
): FramePrivacyWritePlan {
  const form = isPlainObject(formData) ? formData : {};
  const base = isPlainObject(baseline) ? baseline : {};
  const fields: JsonObject = {};

  for (const [key, formValue] of Object.entries(form)) {
    if (formValue === undefined) {
      // A cleared value cannot be sent, so the field is not written and
      // follows the global default once the section is rebuilt.
      continue;
    }

    const baseValue = base[key];

    if (WHOLE_OBJECT_FIELDS.includes(key)) {
      if (isPlainObject(formValue)) {
        const baseObject = isPlainObject(baseValue) ? baseValue : {};

        if (objectItemsDiffer(formValue, baseObject)) {
          fields[key] = cloneValue(formValue);
        }
      } else if (differs(formValue, baseValue)) {
        fields[key] = cloneValue(formValue);
      }

      continue;
    }

    if (key === FRAME_PRIVACY_REGION_FIELD) {
      if (isPlainObject(formValue)) {
        const baseRegions = isPlainObject(baseValue) ? baseValue : {};
        const regionFields: JsonObject = {};

        for (const [regionKey, regionValue] of Object.entries(formValue)) {
          if (
            regionValue !== undefined &&
            differs(regionValue, baseRegions[regionKey])
          ) {
            regionFields[regionKey] = cloneValue(regionValue);
          }
        }

        if (Object.keys(regionFields).length > 0) {
          fields[key] = regionFields;
        }
      } else if (differs(formValue, baseValue)) {
        fields[key] = cloneValue(formValue);
      }

      continue;
    }

    if (differs(formValue, baseValue)) {
      fields[key] = cloneValue(formValue);
    }
  }

  return Object.keys(fields).length > 0
    ? { kind: "write", fields }
    : { kind: "delete" };
}
