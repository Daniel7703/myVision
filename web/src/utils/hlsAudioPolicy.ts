export type HlsAudioScene = "event" | "preview";

export type HlsAudioSceneConfig = {
  preferenceKey: string;
  defaultMuted: boolean;
};

export const LEGACY_HLS_MUTED_KEY = "hlsPlayerMuted";

export const HLS_AUDIO_SCENES: Record<HlsAudioScene, HlsAudioSceneConfig> = {
  event: {
    preferenceKey: "hlsPlayerMuted:event",
    defaultMuted: false,
  },
  preview: {
    preferenceKey: "hlsPlayerMuted:preview",
    defaultMuted: true,
  },
};

export type ResolvedHlsMutedPreference = {
  muted: boolean;
  source: "scene" | "legacy" | "default";
  migrate: boolean;
};

export function resolveHlsMutedPreference({
  scene,
  sceneValue,
  legacyValue,
}: {
  scene: HlsAudioScene;
  sceneValue: boolean | undefined;
  legacyValue: boolean | undefined;
}): ResolvedHlsMutedPreference {
  const config = HLS_AUDIO_SCENES[scene];

  if (typeof sceneValue === "boolean") {
    return { muted: sceneValue, source: "scene", migrate: false };
  }

  if (scene === "event") {
    // The old shared preference defaulted to muted. Ignore legacy true so
    // event playback stays audible, while carrying over an explicit unmuted
    // value. Always record a scene value so the legacy key cannot re-apply.
    if (legacyValue === false) {
      return { muted: false, source: "legacy", migrate: true };
    }
    return {
      muted: config.defaultMuted,
      source: "default",
      migrate: typeof legacyValue === "boolean",
    };
  }

  if (typeof legacyValue === "boolean") {
    return { muted: legacyValue, source: "legacy", migrate: true };
  }

  return {
    muted: config.defaultMuted,
    source: "default",
    migrate: false,
  };
}
