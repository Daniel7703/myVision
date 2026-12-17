import { useCallback, useContext, useEffect, useRef, useState } from "react";
import { get as getData, set as setData } from "idb-keyval";
import { AuthContext } from "@/context/auth-context";
import { getUserNamespacedKey } from "@/hooks/use-user-persistence";
import {
  HLS_AUDIO_SCENES,
  LEGACY_HLS_MUTED_KEY,
  resolveHlsMutedPreference,
  type HlsAudioScene,
} from "@/utils/hlsAudioPolicy";

/**
 * Load and persist the muted preference for one HLS playback scene.
 * Scene keys are isolated; the legacy shared key is only used for migration.
 */
export function useHlsAudioPreference(scene: HlsAudioScene) {
  const { auth } = useContext(AuthContext);
  const config = HLS_AUDIO_SCENES[scene];
  const username = auth?.user?.username;
  const isAuthenticated = Boolean(
    username && username !== "anonymous" && !auth.isLoading,
  );
  const namespacedKey = isAuthenticated
    ? getUserNamespacedKey(config.preferenceKey, username)
    : config.preferenceKey;
  const legacyNamespacedKey = isAuthenticated
    ? getUserNamespacedKey(LEGACY_HLS_MUTED_KEY, username)
    : LEGACY_HLS_MUTED_KEY;

  const [muted, setMutedState] = useState<boolean>(config.defaultMuted);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const loadedKeyRef = useRef<string | null>(null);
  const pendingMutedRef = useRef<boolean | null>(null);

  useEffect(() => {
    if (auth.isLoading) {
      return;
    }
    if (loadedKeyRef.current === namespacedKey) {
      return;
    }

    let cancelled = false;
    loadedKeyRef.current = null;
    setLoadedKey(null);

    async function load() {
      const sceneValue = await getData<boolean>(namespacedKey);
      let legacyValue: boolean | undefined;
      if (typeof sceneValue === "undefined") {
        legacyValue = await getData<boolean>(legacyNamespacedKey);
        if (typeof legacyValue === "undefined") {
          legacyValue = await getData<boolean>(LEGACY_HLS_MUTED_KEY);
        }
      }
      const resolved = resolveHlsMutedPreference({
        scene,
        sceneValue,
        legacyValue,
      });
      const pendingMuted = pendingMutedRef.current;
      const nextMuted = pendingMuted !== null ? pendingMuted : resolved.muted;

      if (resolved.migrate || pendingMuted !== null) {
        await setData(namespacedKey, nextMuted);
      }
      pendingMutedRef.current = null;

      if (!cancelled) {
        loadedKeyRef.current = namespacedKey;
        setMutedState(nextMuted);
        setLoadedKey(namespacedKey);
      }
    }

    void load();
    return () => {
      cancelled = true;
    };
  }, [auth.isLoading, legacyNamespacedKey, namespacedKey, scene]);

  const setMuted = useCallback(
    (value: boolean) => {
      setMutedState(value);
      if (loadedKeyRef.current === namespacedKey) {
        void setData(namespacedKey, value);
      } else {
        pendingMutedRef.current = value;
      }
    },
    [namespacedKey],
  );

  return [muted, setMuted, loadedKey === namespacedKey] as const;
}
