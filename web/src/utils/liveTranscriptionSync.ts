import type { LivePlaybackClock } from "@/types/live";

export type TranscriptionMode = "delta" | "cumulative" | "end" | "clear";

export type LiveTranscriptionMessage = {
  version?: number;
  utterance_id: string;
  seq: number;
  mode: TranscriptionMode;
  text: string;
  timestamp?: number;
  audio_timestamp?: number;
  window_seconds?: number;
};

export const LEGACY_TRANSCRIPTION_UTTERANCE_ID = "__legacy__";
export const TRANSCRIPTION_END_HOLD_SECONDS = 1.5;
export const TRANSCRIPTION_MAX_DISPLAY_DELAY_SECONDS = 10;
export const TRANSCRIPTION_PAUSED_HOLD_SECONDS = 0.25;

let playbackConnectionCounter = 0;

export function nextTranscriptionConnectionId(): number {
  playbackConnectionCounter += 1;
  return playbackConnectionCounter;
}

const TRANSCRIPTION_MODES = new Set<TranscriptionMode>([
  "delta",
  "cumulative",
  "end",
  "clear",
]);

function isTranscriptionMode(value: unknown): value is TranscriptionMode {
  return (
    typeof value === "string" &&
    TRANSCRIPTION_MODES.has(value as TranscriptionMode)
  );
}

export function parseLiveTranscriptionPayload(
  payload: unknown,
): LiveTranscriptionMessage | null {
  if (typeof payload === "string") {
    const trimmed = payload.trim();
    if (trimmed.startsWith("{")) {
      try {
        const parsed: unknown = JSON.parse(trimmed);
        const structured = parseLiveTranscriptionPayload(parsed);
        if (structured) {
          return structured;
        }
      } catch {
        // fall through to legacy string handling
      }
    }

    if (payload.trim() === "") {
      return {
        utterance_id: LEGACY_TRANSCRIPTION_UTTERANCE_ID,
        seq: 0,
        mode: "clear",
        text: "",
      };
    }

    return {
      utterance_id: LEGACY_TRANSCRIPTION_UTTERANCE_ID,
      seq: 0,
      mode: "cumulative",
      text: payload,
    };
  }

  if (!payload || typeof payload !== "object") {
    return null;
  }

  const candidate = payload as Record<string, unknown>;
  const utteranceId = candidate.utterance_id;
  const seq = candidate.seq;
  const mode = candidate.mode;
  const text = candidate.text;

  if (
    typeof utteranceId !== "string" ||
    !utteranceId ||
    typeof seq !== "number" ||
    !Number.isFinite(seq) ||
    seq < 0 ||
    !isTranscriptionMode(mode) ||
    typeof text !== "string"
  ) {
    return null;
  }

  return {
    version:
      typeof candidate.version === "number" ? candidate.version : undefined,
    utterance_id: utteranceId,
    seq: Math.floor(seq),
    mode,
    text,
    timestamp:
      typeof candidate.timestamp === "number" &&
      Number.isFinite(candidate.timestamp)
        ? candidate.timestamp
        : undefined,
    audio_timestamp:
      typeof candidate.audio_timestamp === "number" &&
      Number.isFinite(candidate.audio_timestamp)
        ? candidate.audio_timestamp
        : undefined,
    window_seconds:
      typeof candidate.window_seconds === "number" &&
      Number.isFinite(candidate.window_seconds)
        ? candidate.window_seconds
        : undefined,
  };
}

export type TranscriptionOrderState = {
  lastSeq: Record<string, number>;
  legacySeq: number;
  lastLegacyText: string;
};

export function createTranscriptionOrderState(): TranscriptionOrderState {
  return {
    lastSeq: {},
    legacySeq: 0,
    lastLegacyText: "",
  };
}

export function applyTranscriptionOrder(
  state: TranscriptionOrderState,
  message: LiveTranscriptionMessage,
): {
  state: TranscriptionOrderState;
  message: LiveTranscriptionMessage | null;
} {
  if (message.utterance_id === LEGACY_TRANSCRIPTION_UTTERANCE_ID) {
    if (message.mode === "clear" || message.text.trim() === "") {
      const seq = state.legacySeq + 1;
      return {
        state: {
          ...state,
          legacySeq: seq,
          lastLegacyText: "",
        },
        message: {
          ...message,
          seq,
          mode: "clear",
          text: "",
        },
      };
    }

    if (message.text === state.lastLegacyText) {
      return { state, message: null };
    }

    const seq = state.legacySeq + 1;
    return {
      state: {
        ...state,
        legacySeq: seq,
        lastLegacyText: message.text,
      },
      message: {
        ...message,
        seq,
        mode: "cumulative",
      },
    };
  }

  const lastSeq = state.lastSeq[message.utterance_id] ?? -1;
  if (message.seq <= lastSeq) {
    return { state, message: null };
  }

  return {
    state: {
      ...state,
      lastSeq: {
        ...state.lastSeq,
        [message.utterance_id]: message.seq,
      },
    },
    message,
  };
}

type QueueUtterance = {
  text: string;
  ended: boolean;
};

export type TranscriptionQueueEntry = {
  utteranceId: string;
  seq: number;
  mode: TranscriptionMode;
  text: string;
  dueAt: number;
  expiresAt?: number;
};

export type TranscriptionQueueState = {
  utterances: Record<string, QueueUtterance>;
  entries: TranscriptionQueueEntry[];
  connectionId: number | null;
  playbackMode: string | null;
  lastClockTime: number;
  started: boolean;
};

export function createTranscriptionQueueState(): TranscriptionQueueState {
  return {
    utterances: {},
    entries: [],
    connectionId: null,
    playbackMode: null,
    lastClockTime: 0,
    started: false,
  };
}

function resetQueueForClock(
  state: TranscriptionQueueState,
  clock: LivePlaybackClock,
): TranscriptionQueueState {
  const connectionChanged =
    state.connectionId !== null && state.connectionId !== clock.connectionId;
  const modeChanged =
    state.playbackMode !== null && state.playbackMode !== clock.mode;
  const timeMovedBackward = clock.currentTime + 0.5 < state.lastClockTime;

  if (!connectionChanged && !modeChanged && !timeMovedBackward) {
    if (
      state.connectionId === null &&
      (clock.connectionId !== null || state.playbackMode === null)
    ) {
      return {
        ...state,
        connectionId: clock.connectionId ?? state.connectionId,
        playbackMode: clock.mode,
      };
    }
    return state;
  }

  return {
    ...createTranscriptionQueueState(),
    connectionId: clock.connectionId,
    playbackMode: clock.mode,
    lastClockTime: clock.currentTime,
    started: connectionChanged || modeChanged ? clock.playing : state.started,
  };
}

function isClockUnavailable(clock: LivePlaybackClock): boolean {
  return clock.mode === "jsmpeg" || !clock.audioAvailable;
}

function messageDelaySeconds(
  message: LiveTranscriptionMessage,
  clock: LivePlaybackClock,
  nowSeconds: number,
): number {
  const bufferedDelay = Number.isFinite(clock.bufferedDelay)
    ? Math.max(0, clock.bufferedDelay)
    : 0;

  if (typeof message.timestamp !== "number") {
    return Math.min(bufferedDelay, TRANSCRIPTION_MAX_DISPLAY_DELAY_SECONDS);
  }

  const age = Math.max(0, nowSeconds - message.timestamp);
  return Math.min(
    Math.max(0, bufferedDelay - age),
    TRANSCRIPTION_MAX_DISPLAY_DELAY_SECONDS,
  );
}

export function enqueueTranscriptionMessage(
  state: TranscriptionQueueState,
  message: LiveTranscriptionMessage,
  clock: LivePlaybackClock,
  nowSeconds: number = Date.now() / 1000,
): TranscriptionQueueState {
  if (isClockUnavailable(clock)) {
    return {
      ...createTranscriptionQueueState(),
      connectionId: clock.connectionId,
      playbackMode: clock.mode,
      lastClockTime: clock.currentTime,
      started: clock.playing,
    };
  }

  let next = resetQueueForClock(state, clock);

  if (message.mode === "clear") {
    next = {
      ...next,
      utterances: {},
      entries: [],
      lastClockTime: clock.currentTime,
    };
    return next;
  }

  const existing = next.utterances[message.utterance_id];
  let text = existing?.text ?? "";
  let ended = existing?.ended ?? false;

  if (message.mode === "delta") {
    text = text + message.text;
  } else if (message.mode === "cumulative") {
    text = message.text;
  } else if (message.mode === "end") {
    text = message.text || text;
    ended = true;
  }

  const dueAt =
    clock.currentTime +
    messageDelaySeconds(message, clock, nowSeconds) +
    (clock.playing ? 0 : TRANSCRIPTION_PAUSED_HOLD_SECONDS);

  return {
    ...next,
    utterances: {
      ...next.utterances,
      [message.utterance_id]: { text, ended },
    },
    entries: [
      ...next.entries,
      {
        utteranceId: message.utterance_id,
        seq: message.seq,
        mode: message.mode,
        text,
        dueAt,
        expiresAt:
          message.mode === "end"
            ? dueAt + TRANSCRIPTION_END_HOLD_SECONDS
            : undefined,
      },
    ],
    lastClockTime: clock.currentTime,
  };
}

export function selectLiveTranscriptionText(
  state: TranscriptionQueueState,
  clock: LivePlaybackClock,
): { state: TranscriptionQueueState; text: string } {
  if (isClockUnavailable(clock)) {
    return {
      state: {
        ...createTranscriptionQueueState(),
        connectionId: clock.connectionId,
        playbackMode: clock.mode,
        lastClockTime: clock.currentTime,
        started: clock.playing,
      },
      text: "",
    };
  }

  let next = resetQueueForClock(state, clock);
  const started = next.started || clock.playing;
  const currentTime = clock.currentTime;

  const visible = next.entries.filter(
    (entry) =>
      entry.dueAt <= currentTime + 1e-6 &&
      (entry.expiresAt === undefined || currentTime < entry.expiresAt),
  );

  const selected =
    started && visible.length > 0 ? visible[visible.length - 1] : undefined;

  const keptEntries = next.entries.filter((entry) => {
    if (entry.expiresAt !== undefined && currentTime >= entry.expiresAt) {
      return false;
    }
    if (entry === selected) {
      return true;
    }
    return entry.dueAt > currentTime;
  });

  next = {
    ...next,
    entries: keptEntries,
    lastClockTime: currentTime,
    started,
  };

  return {
    state: next,
    text: selected?.text ?? "",
  };
}
