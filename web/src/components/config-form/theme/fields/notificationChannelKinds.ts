/**
 * Channel kind helpers shared by the notification channel kind field, the
 * credential field and the section validator.
 *
 * The kind declarations come from `GET /notification_channels/kinds`, so the
 * credential fields, their types and the delivery defaults are never hard
 * coded in the frontend.
 */

import { useEffect } from "react";
import useSWR from "swr";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { REDACTED_CREDENTIAL_SENTINEL } from "@/lib/const";
import type { JsonObject } from "@/types/configForm";
import type {
  ChannelCredentialField,
  ChannelKindInfo,
  ChannelRuntimeComponent,
} from "@/types/notificationChannels";

export const KINDS_ENDPOINT = "notification_channels/kinds";

/** Delivery parameters every channel kind declares defaults for. */
export const DELIVERY_FIELDS = [
  "max_attempts",
  "queue_size",
  "retry_backoff_seconds",
  "max_backoff_seconds",
  "reference_cache_size",
] as const;

export type ChannelCredentialProblemKind =
  "unknownKind" | "missing" | "undeclared" | "wrongType";

export type ChannelCredentialProblem = {
  channel: string;
  field: string;
  problem: ChannelCredentialProblemKind;
  expected?: string;
};

let cachedKinds: ChannelKindInfo[] = [];

/** The kinds loaded most recently, readable synchronously by the validator. */
export function getCachedChannelKinds(): ChannelKindInfo[] {
  return cachedKinds;
}

export function useChannelKinds() {
  const isAdmin = useIsAdmin();
  const swr = useSWR<ChannelKindInfo[]>(isAdmin ? KINDS_ENDPOINT : null, {
    revalidateOnFocus: false,
  });

  useEffect(() => {
    if (Array.isArray(swr.data) && swr.data.length > 0) {
      cachedKinds = swr.data;
    }
  }, [swr.data]);

  return swr;
}

export function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function getChannels(formData: unknown): JsonObject {
  if (!isJsonObject(formData)) {
    return {};
  }
  const channels = formData.channels;
  return isJsonObject(channels) ? channels : {};
}

export function getCredentials(channel: unknown): JsonObject {
  if (!isJsonObject(channel)) {
    return {};
  }
  const credentials = channel.credentials;
  return isJsonObject(credentials) ? credentials : {};
}

export function findChannelKind(
  kinds: ChannelKindInfo[],
  name: unknown,
): ChannelKindInfo | undefined {
  if (typeof name !== "string" || name === "") {
    return undefined;
  }
  return kinds.find((kind) => kind.name === name);
}

/** The declared runtime components that are not available on this system. */
export function missingRuntimeComponents(
  kind: ChannelKindInfo,
): ChannelRuntimeComponent[] {
  const components = kind.platform_requirements?.required_components ?? [];
  return components.filter((component) => component.available === false);
}

/** Mirrors the backend type check; a saved value is never type checked here. */
export function matchesCredentialType(
  field: ChannelCredentialField,
  value: unknown,
): boolean {
  if (value === REDACTED_CREDENTIAL_SENTINEL) {
    return true;
  }
  if (field.type === "string") {
    return typeof value === "string";
  }
  if (field.type === "integer") {
    return typeof value === "number" && Number.isInteger(value);
  }
  if (field.type === "boolean") {
    return typeof value === "boolean";
  }
  return true;
}

/** A required credential counts as missing when it is absent or empty. */
export function isCredentialMissing(
  credentials: JsonObject,
  field: ChannelCredentialField,
): boolean {
  const value = credentials[field.name];
  return value === undefined || value === null || value === "";
}

/**
 * The credentials of a newly selected kind: every key the kind does not
 * declare is dropped, a saved secret of the previous kind is never carried
 * over and the declared defaults fill the rest.
 */
export function buildTemplateCredentials(
  kind: ChannelKindInfo,
  previous: JsonObject = {},
): JsonObject {
  const next: JsonObject = {};
  for (const field of kind.credential_fields ?? []) {
    const value = previous[field.name];
    const keep =
      value !== undefined &&
      value !== null &&
      value !== "" &&
      value !== REDACTED_CREDENTIAL_SENTINEL &&
      matchesCredentialType(field, value);
    if (keep) {
      next[field.name] = value;
      continue;
    }
    if (field.default !== undefined && field.default !== null) {
      next[field.name] = field.default;
    }
  }
  return next;
}

/** The delivery parameters a newly selected kind declares as defaults. */
export function buildTemplateDelivery(kind: ChannelKindInfo): JsonObject {
  const defaults = kind.delivery_defaults ?? {};
  const delivery: JsonObject = {};
  for (const key of DELIVERY_FIELDS) {
    const value = defaults[key];
    if (typeof value === "number" && Number.isFinite(value)) {
      delivery[key] = value;
    }
  }
  return delivery;
}

/** Saved secrets that are no longer part of the credentials. */
export function droppedSavedCredentials(
  previous: JsonObject,
  next: JsonObject,
): string[] {
  return Object.keys(previous).filter(
    (key) =>
      previous[key] === REDACTED_CREDENTIAL_SENTINEL &&
      next[key] !== REDACTED_CREDENTIAL_SENTINEL,
  );
}

/**
 * Every credential problem of the configured channels, using the same rules
 * as the backend. Nothing is reported while the kinds are unknown or before a
 * channel has a kind.
 */
export function findChannelCredentialProblems(
  formData: unknown,
  kinds: ChannelKindInfo[],
): ChannelCredentialProblem[] {
  const problems: ChannelCredentialProblem[] = [];
  if (!Array.isArray(kinds) || kinds.length === 0) {
    return problems;
  }

  for (const [name, channel] of Object.entries(getChannels(formData))) {
    if (!isJsonObject(channel)) {
      continue;
    }
    const kindName = channel.kind;
    if (typeof kindName !== "string" || kindName === "") {
      continue;
    }
    const kind = findChannelKind(kinds, kindName);
    if (!kind) {
      problems.push({
        channel: name,
        field: "kind",
        problem: "unknownKind",
        expected: kindName,
      });
      continue;
    }

    const credentials = getCredentials(channel);
    const declared = new Set(
      (kind.credential_fields ?? []).map((field) => field.name),
    );
    for (const field of kind.credential_fields ?? []) {
      if (isCredentialMissing(credentials, field)) {
        if (field.required) {
          problems.push({
            channel: name,
            field: field.name,
            problem: "missing",
            expected: field.type,
          });
        }
        continue;
      }
      if (!matchesCredentialType(field, credentials[field.name])) {
        problems.push({
          channel: name,
          field: field.name,
          problem: "wrongType",
          expected: field.type,
        });
      }
    }
    for (const key of Object.keys(credentials)) {
      if (!declared.has(key)) {
        problems.push({ channel: name, field: key, problem: "undeclared" });
      }
    }
  }

  return problems;
}

/**
 * The channel instance a field belongs to. The field path is authoritative;
 * the DOM id is the fallback for a path the field did not receive.
 */
export function resolveChannelName(
  path: unknown,
  id: unknown,
  fieldName: string,
): string | undefined {
  if (
    Array.isArray(path) &&
    path.length >= 2 &&
    path[0] === "channels" &&
    typeof path[1] === "string"
  ) {
    return path[1];
  }
  if (typeof id !== "string") {
    return undefined;
  }
  const match = id.match(
    new RegExp(
      `(?:^|_)channels_(.+)_${fieldName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`,
    ),
  );
  return match ? match[1] : undefined;
}
