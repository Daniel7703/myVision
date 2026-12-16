import type { ReviewFilter, ReviewSeverity } from "@/types/review";
import type { TimelineType } from "@/types/timeline";
import { parseRecordingReviewLink } from "@/utils/recordingReviewUrl";

const TIMELINE_TYPES: readonly TimelineType[] = [
  "timeline",
  "events",
  "detail",
];
const REVIEW_SEVERITIES: readonly ReviewSeverity[] = [
  "alert",
  "detection",
  "significant_motion",
];

export const REVIEW_SESSION_SNAPSHOT_KEY = "myVision.reviewSession";
export const REVIEW_SESSION_SNAPSHOT_VERSION = 1;

export interface ReviewSessionSnapshot {
  version: number;
  camera?: string;
  reviewId?: string;
  timestamp?: number;
  playing?: boolean;
  timelineType?: TimelineType;
}

export interface ReviewUrlSession {
  reviewId?: string;
  camera?: string;
  timestamp?: number;
  timelineType?: TimelineType;
  filter?: ReviewFilter;
  group?: string;
  severity?: ReviewSeverity;
}

export interface ReviewSessionSearchUpdate {
  reviewId?: string | null;
  cameraTimestamp?: { camera: string; timestamp: number } | null;
  timelineType?: TimelineType | null;
  filter?: ReviewFilter | null;
  group?: string | null;
  severity?: ReviewSeverity | null;
}

export interface ReviewSessionUpdate {
  camera?: string;
  reviewId?: string | null;
  timestamp?: number;
  playing?: boolean;
  timelineType?: TimelineType;
}

function parseOptionalList(value: string | null): string[] | undefined {
  if (!value) {
    return undefined;
  }

  const items = value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);

  return items.length > 0 ? items : undefined;
}

function parsePositiveNumber(value: string | null): number | undefined {
  if (!value) {
    return undefined;
  }

  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    return undefined;
  }

  return parsed;
}

function parseBoolean(value: string | null): boolean | undefined {
  if (value === "true") {
    return true;
  }
  if (value === "false") {
    return false;
  }
  return undefined;
}

export function parseReviewSessionParams(
  params: URLSearchParams,
): ReviewUrlSession {
  const session: ReviewUrlSession = {};

  const reviewId = params.get("id")?.trim();
  if (reviewId) {
    session.reviewId = reviewId;
  }

  const timestampParam = params.get("timestamp");
  if (timestampParam) {
    const link = parseRecordingReviewLink(timestampParam);
    if (link) {
      session.camera = link.camera;
      session.timestamp = link.timestamp;
    }
  }

  const tab = params.get("tab");
  if (tab && TIMELINE_TYPES.includes(tab as TimelineType)) {
    session.timelineType = tab as TimelineType;
  }

  const filter: ReviewFilter = {};
  const cameras = parseOptionalList(params.get("cameras"));
  if (cameras) {
    filter.cameras = cameras;
  }

  const labels = parseOptionalList(params.get("labels"));
  if (labels) {
    filter.labels = labels;
  }

  const zones = parseOptionalList(params.get("zones"));
  if (zones) {
    filter.zones = zones;
  }

  const after = parsePositiveNumber(params.get("after"));
  const before = parsePositiveNumber(params.get("before"));
  if (after !== undefined && before !== undefined) {
    if (after < before) {
      filter.after = after;
      filter.before = before;
    }
  } else {
    if (after !== undefined) {
      filter.after = after;
    }
    if (before !== undefined) {
      filter.before = before;
    }
  }

  const showAll = parseBoolean(params.get("showAll"));
  if (showAll !== undefined) {
    filter.showAll = showAll;
  }

  if (Object.keys(filter).length > 0) {
    session.filter = filter;
  }

  const group = params.get("group")?.trim();
  if (group) {
    session.group = group;
  }

  const severity = params.get("severity");
  if (severity && REVIEW_SEVERITIES.includes(severity as ReviewSeverity)) {
    session.severity = severity as ReviewSeverity;
  }

  return session;
}

function setFilterParams(params: URLSearchParams, filter?: ReviewFilter) {
  if (!filter) {
    params.delete("cameras");
    params.delete("labels");
    params.delete("zones");
    params.delete("after");
    params.delete("before");
    params.delete("showAll");
    return;
  }

  if (filter.cameras?.length) {
    params.set("cameras", filter.cameras.join(","));
  } else {
    params.delete("cameras");
  }

  if (filter.labels?.length) {
    params.set("labels", filter.labels.join(","));
  } else {
    params.delete("labels");
  }

  if (filter.zones?.length) {
    params.set("zones", filter.zones.join(","));
  } else {
    params.delete("zones");
  }

  if (filter.after !== undefined && Number.isFinite(filter.after)) {
    params.set("after", String(Math.floor(filter.after)));
  } else {
    params.delete("after");
  }

  if (filter.before !== undefined && Number.isFinite(filter.before)) {
    params.set("before", String(Math.ceil(filter.before)));
  } else {
    params.delete("before");
  }

  if (filter.showAll !== undefined) {
    params.set("showAll", String(filter.showAll));
  } else {
    params.delete("showAll");
  }
}

export function updateReviewSessionSearch(
  currentSearch: string,
  update: ReviewSessionSearchUpdate,
): string {
  const params = new URLSearchParams(currentSearch);

  if ("reviewId" in update) {
    if (update.reviewId) {
      params.set("id", update.reviewId);
    } else {
      params.delete("id");
    }
  }

  if ("cameraTimestamp" in update) {
    if (update.cameraTimestamp) {
      params.set(
        "timestamp",
        `${update.cameraTimestamp.camera}_${Math.floor(update.cameraTimestamp.timestamp)}`,
      );
    } else {
      params.delete("timestamp");
    }
  }

  if ("timelineType" in update) {
    if (update.timelineType) {
      params.set("tab", update.timelineType);
    } else {
      params.delete("tab");
    }
  }

  if ("filter" in update) {
    setFilterParams(params, update.filter ?? undefined);
  }

  if ("group" in update) {
    if (update.group) {
      params.set("group", update.group);
    } else {
      params.delete("group");
    }
  }

  if ("severity" in update) {
    if (update.severity) {
      params.set("severity", update.severity);
    } else {
      params.delete("severity");
    }
  }

  return params.toString();
}

export function readReviewSessionSnapshot(): ReviewSessionSnapshot | null {
  try {
    const raw = sessionStorage.getItem(REVIEW_SESSION_SNAPSHOT_KEY);
    if (!raw) {
      return null;
    }

    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return null;
    }

    const record = parsed as Record<string, unknown>;
    const snapshot: ReviewSessionSnapshot = {
      version: REVIEW_SESSION_SNAPSHOT_VERSION,
    };

    if (typeof record.camera === "string" && record.camera.trim()) {
      snapshot.camera = record.camera;
    }

    if (typeof record.reviewId === "string" && record.reviewId.trim()) {
      snapshot.reviewId = record.reviewId;
    }

    if (
      typeof record.timestamp === "number" &&
      Number.isFinite(record.timestamp) &&
      record.timestamp > 0
    ) {
      snapshot.timestamp = record.timestamp;
    }

    if (typeof record.playing === "boolean") {
      snapshot.playing = record.playing;
    }

    if (
      typeof record.timelineType === "string" &&
      TIMELINE_TYPES.includes(record.timelineType as TimelineType)
    ) {
      snapshot.timelineType = record.timelineType as TimelineType;
    }

    return snapshot;
  } catch {
    return null;
  }
}

export function writeReviewSessionSnapshot(
  snapshot: ReviewSessionSnapshot,
): void {
  try {
    sessionStorage.setItem(
      REVIEW_SESSION_SNAPSHOT_KEY,
      JSON.stringify({
        ...snapshot,
        version: REVIEW_SESSION_SNAPSHOT_VERSION,
      }),
    );
  } catch {
    // Storage can be unavailable or full; URL state remains the source of truth.
  }
}
