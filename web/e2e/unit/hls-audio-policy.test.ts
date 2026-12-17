import assert from "node:assert/strict";
import { test } from "node:test";
import {
  HLS_AUDIO_SCENES,
  LEGACY_HLS_MUTED_KEY,
  resolveHlsMutedPreference,
} from "../../src/utils/hlsAudioPolicy.ts";

test("event and preview use distinct preference keys and defaults", () => {
  assert.equal(HLS_AUDIO_SCENES.event.preferenceKey, "hlsPlayerMuted:event");
  assert.equal(HLS_AUDIO_SCENES.event.defaultMuted, false);
  assert.equal(
    HLS_AUDIO_SCENES.preview.preferenceKey,
    "hlsPlayerMuted:preview",
  );
  assert.equal(HLS_AUDIO_SCENES.preview.defaultMuted, true);
  assert.equal(LEGACY_HLS_MUTED_KEY, "hlsPlayerMuted");
});

test("scene preference wins over legacy global value", () => {
  assert.deepEqual(
    resolveHlsMutedPreference({
      scene: "event",
      sceneValue: true,
      legacyValue: false,
    }),
    { muted: true, source: "scene", migrate: false },
  );
  assert.deepEqual(
    resolveHlsMutedPreference({
      scene: "preview",
      sceneValue: false,
      legacyValue: true,
    }),
    { muted: false, source: "scene", migrate: false },
  );
});

test("legacy default muted is ignored for event and migrated for preview", () => {
  assert.deepEqual(
    resolveHlsMutedPreference({
      scene: "event",
      sceneValue: undefined,
      legacyValue: true,
    }),
    { muted: false, source: "default", migrate: true },
  );
  assert.deepEqual(
    resolveHlsMutedPreference({
      scene: "event",
      sceneValue: undefined,
      legacyValue: false,
    }),
    { muted: false, source: "legacy", migrate: true },
  );
  assert.deepEqual(
    resolveHlsMutedPreference({
      scene: "preview",
      sceneValue: undefined,
      legacyValue: false,
    }),
    { muted: false, source: "legacy", migrate: true },
  );
});

test("preview defaults to muted without any preference", () => {
  assert.deepEqual(
    resolveHlsMutedPreference({
      scene: "preview",
      sceneValue: undefined,
      legacyValue: undefined,
    }),
    { muted: true, source: "default", migrate: false },
  );
});
