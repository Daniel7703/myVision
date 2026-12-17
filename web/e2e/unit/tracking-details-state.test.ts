import assert from "node:assert/strict";
import { test } from "node:test";
import {
  deriveTrackingConfigState,
  deriveTrackingVideoState,
  getTrackingRequestStatus,
} from "../../src/utils/trackingDetailsState.ts";

const manifestWithClip = {
  sequences: [{ clips: [{ clipFrom: 0 }] }],
};

test("404 non-ongoing manifest is no recording", () => {
  const state = deriveTrackingVideoState({
    vodManifestUrl: "vod/clip/front/start/1/end/2",
    manifest: undefined,
    error: { response: { status: 404 } },
    isOngoing: false,
  });
  assert.deepEqual(state, { state: "no_recording", retryable: false });
});

test("404 ongoing manifest is in progress with retry", () => {
  const state = deriveTrackingVideoState({
    vodManifestUrl: "vod/clip/front/start/1/end/2",
    manifest: undefined,
    error: { status: 404 },
    isOngoing: true,
  });
  assert.deepEqual(state, { state: "in_progress", retryable: true });
});

test("network failure is error and retryable", () => {
  const state = deriveTrackingVideoState({
    vodManifestUrl: "vod/clip/front/start/1/end/2",
    manifest: undefined,
    error: new Error("network down"),
    isOngoing: false,
  });
  assert.deepEqual(state, { state: "error", retryable: true });
});

test("empty clip list is no recording when event ended", () => {
  const state = deriveTrackingVideoState({
    vodManifestUrl: "vod/clip/front/start/1/end/2",
    manifest: { sequences: [{ clips: [] }] },
    error: undefined,
    isOngoing: false,
  });
  assert.deepEqual(state, { state: "no_recording", retryable: false });
});

test("valid manifest is ready", () => {
  const state = deriveTrackingVideoState({
    vodManifestUrl: "vod/clip/front/start/1/end/2",
    manifest: manifestWithClip,
    error: undefined,
    isOngoing: false,
  });
  assert.deepEqual(state, { state: "ready", retryable: false });
});

test("ongoing event waits in progress instead of bare loading", () => {
  const state = deriveTrackingVideoState({
    vodManifestUrl: "vod/clip/front/start/1/end/2",
    manifest: undefined,
    error: undefined,
    isOngoing: true,
  });
  assert.deepEqual(state, { state: "in_progress", retryable: true });
});

test("extracts status from axios-style and status fields", () => {
  assert.equal(getTrackingRequestStatus({ response: { status: 404 } }), 404);
  assert.equal(getTrackingRequestStatus({ status: 503 }), 503);
  assert.equal(getTrackingRequestStatus(new Error("boom")), undefined);
});

test("config state distinguishes loading, ready, and failure", () => {
  assert.equal(
    deriveTrackingConfigState({ config: undefined, error: undefined }),
    "loading",
  );
  assert.equal(
    deriveTrackingConfigState({ config: { cameras: {} }, error: undefined }),
    "ready",
  );
  assert.equal(
    deriveTrackingConfigState({
      config: undefined,
      error: new Error("config failed"),
    }),
    "error",
  );
});
