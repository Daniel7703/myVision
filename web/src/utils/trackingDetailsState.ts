import type { VodManifest } from "@/types/playback";

export type TrackingVideoViewState =
  "loading" | "ready" | "no_recording" | "in_progress" | "error";

export type TrackingVideoState = {
  state: TrackingVideoViewState;
  retryable: boolean;
};

export type TrackingConfigViewState = "loading" | "ready" | "error";

export function deriveTrackingConfigState({
  config,
  error,
}: {
  config: unknown;
  error: unknown;
}): TrackingConfigViewState {
  if (config) {
    return "ready";
  }
  return error ? "error" : "loading";
}

export function getTrackingRequestStatus(error: unknown): number | undefined {
  if (!error || typeof error !== "object") {
    return undefined;
  }
  const candidate = error as {
    status?: unknown;
    statusCode?: unknown;
    response?: { status?: unknown };
  };
  if (typeof candidate.status === "number") {
    return candidate.status;
  }
  if (typeof candidate.statusCode === "number") {
    return candidate.statusCode;
  }
  if (typeof candidate.response?.status === "number") {
    return candidate.response.status;
  }
  return undefined;
}

export function deriveTrackingVideoState({
  vodManifestUrl,
  manifest,
  error,
  isOngoing,
}: {
  vodManifestUrl: string | null;
  manifest: VodManifest | undefined;
  error: unknown;
  isOngoing: boolean;
}): TrackingVideoState {
  if (!vodManifestUrl) {
    return { state: "no_recording", retryable: false };
  }

  if (error) {
    if (getTrackingRequestStatus(error) === 404) {
      return isOngoing
        ? { state: "in_progress", retryable: true }
        : { state: "no_recording", retryable: false };
    }
    return { state: "error", retryable: true };
  }

  if (manifest === undefined) {
    return isOngoing
      ? { state: "in_progress", retryable: true }
      : { state: "loading", retryable: false };
  }

  const hasClips = Boolean(manifest.sequences?.[0]?.clips?.length);
  if (!hasClips) {
    return isOngoing
      ? { state: "in_progress", retryable: true }
      : { state: "no_recording", retryable: false };
  }

  return { state: "ready", retryable: false };
}
