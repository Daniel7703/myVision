export type WsSubscriptionScope = {
  cameras?: string[];
  sites?: string[];
  topics?: string[];
};

export type WsSubscribeRequest = {
  subscription_id: string;
  scope: WsSubscriptionScope;
  cursor?: number;
};

export type WsSubscriptionFrameType =
  "snapshot" | "delta" | "error" | "unsubscribed";

export type WsSubscriptionFrame = {
  type: WsSubscriptionFrameType;
  subscription_id?: string | null;
  cursor?: number;
  topic?: string;
  payload?: unknown;
  code?: string;
  message?: string;
  sequence?: number;
  camera_id?: string | null;
  site_id?: string | null;
  replayed?: boolean;
  version?: number;
  scope?: WsSubscriptionScope;
  data?: unknown;
  replay_gap?: boolean;
};

const SUBSCRIPTION_FRAME_TYPES = new Set<string>([
  "snapshot",
  "delta",
  "error",
  "unsubscribed",
]);

export const CAMERA_STATUS_TOPICS = [
  "camera_activity",
  "camera_activity/*",
  "*/+/state",
];

export function isSubscriptionFrame(
  value: unknown,
): value is WsSubscriptionFrame {
  if (!value || typeof value !== "object") {
    return false;
  }
  const frameType = (value as { type?: unknown }).type;
  return (
    typeof frameType === "string" && SUBSCRIPTION_FRAME_TYPES.has(frameType)
  );
}

export function buildCameraStatusSubscription(
  cameras: string[],
  subscriptionId?: string,
): WsSubscribeRequest {
  const names = [...new Set(cameras)]
    .map((name) => name.trim())
    .filter((name) => name.length > 0)
    .sort();
  const id = subscriptionId ?? `camera-status:${names.join(",")}`;
  return {
    subscription_id: id,
    scope: {
      cameras: names,
      topics: [...CAMERA_STATUS_TOPICS],
    },
  };
}

export function nextSubscriptionCursor(
  frame: WsSubscriptionFrame,
): number | undefined {
  const cursor = frame.cursor;
  if (
    typeof cursor === "number" &&
    Number.isFinite(cursor) &&
    Number.isInteger(cursor) &&
    cursor >= 0
  ) {
    return cursor;
  }
  return undefined;
}
