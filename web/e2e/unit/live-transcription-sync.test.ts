import assert from "node:assert/strict";
import { test } from "node:test";
import type { LivePlaybackClock } from "../../src/types/live.ts";
import {
  applyTranscriptionOrder,
  createTranscriptionOrderState,
  createTranscriptionQueueState,
  enqueueTranscriptionMessage,
  parseLiveTranscriptionPayload,
  selectLiveTranscriptionText,
  type LiveTranscriptionMessage,
} from "../../src/utils/liveTranscriptionSync.ts";

function clock(overrides: Partial<LivePlaybackClock> = {}): LivePlaybackClock {
  return {
    mode: "mse",
    currentTime: 10,
    bufferedDelay: 2,
    playbackRate: 1,
    playing: true,
    connectionId: 1,
    audioAvailable: true,
    ...overrides,
  };
}

function message(
  overrides: Partial<LiveTranscriptionMessage> = {},
): LiveTranscriptionMessage {
  return {
    version: 1,
    utterance_id: "u1",
    seq: 0,
    mode: "cumulative",
    text: "hello",
    ...overrides,
  };
}

test("parses structured object, JSON string, and legacy plain text", () => {
  const structured = parseLiveTranscriptionPayload({
    utterance_id: "u1",
    seq: 2,
    mode: "delta",
    text: " world",
    timestamp: 123,
  });
  assert.equal(structured?.seq, 2);
  assert.equal(structured?.mode, "delta");
  assert.equal(structured?.text, " world");

  const json = parseLiveTranscriptionPayload(
    JSON.stringify({
      utterance_id: "u1",
      seq: 3,
      mode: "end",
      text: "hello world",
    }),
  );
  assert.equal(json?.mode, "end");

  const legacy = parseLiveTranscriptionPayload("legacy text");
  assert.equal(legacy?.mode, "cumulative");
  assert.equal(legacy?.text, "legacy text");

  const cleared = parseLiveTranscriptionPayload("");
  assert.equal(cleared?.mode, "clear");
});

test("drops duplicate and outdated sequence numbers", () => {
  let state = createTranscriptionOrderState();
  const first = applyTranscriptionOrder(state, message({ seq: 1 }));
  assert.equal(first.message?.seq, 1);
  state = first.state;

  const duplicate = applyTranscriptionOrder(state, message({ seq: 1 }));
  assert.equal(duplicate.message, null);

  const outdated = applyTranscriptionOrder(state, message({ seq: 0 }));
  assert.equal(outdated.message, null);

  const next = applyTranscriptionOrder(state, message({ seq: 2 }));
  assert.equal(next.message?.seq, 2);
});

test("queues captions until playback reaches their due time", () => {
  const timing = clock();
  let state = enqueueTranscriptionMessage(
    createTranscriptionQueueState(),
    message({ timestamp: 1000 }),
    timing,
    1000,
  );

  let selected = selectLiveTranscriptionText(state, clock({ currentTime: 11 }));
  assert.equal(selected.text, "");
  state = selected.state;

  selected = selectLiveTranscriptionText(state, clock({ currentTime: 12 }));
  assert.equal(selected.text, "hello");
});

test("uses stale message timestamps to show already-due captions", () => {
  const timing = clock({ bufferedDelay: 2, currentTime: 10 });
  const state = enqueueTranscriptionMessage(
    createTranscriptionQueueState(),
    message({ timestamp: 995 }),
    timing,
    1000,
  );
  const selected = selectLiveTranscriptionText(state, timing);
  assert.equal(selected.text, "hello");
});

test("merges delta updates and clears on clear mode", () => {
  const timing = clock({ bufferedDelay: 0 });
  let state = enqueueTranscriptionMessage(
    createTranscriptionQueueState(),
    message({ mode: "cumulative", text: "hello", timestamp: 1000 }),
    timing,
    1000,
  );
  state = enqueueTranscriptionMessage(
    state,
    message({
      seq: 1,
      mode: "delta",
      text: " world",
      timestamp: 1000,
    }),
    timing,
    1000,
  );
  let selected = selectLiveTranscriptionText(state, timing);
  assert.equal(selected.text, "hello world");
  state = selected.state;

  state = enqueueTranscriptionMessage(
    state,
    message({ seq: 2, mode: "clear", text: "", timestamp: 1000 }),
    timing,
    1000,
  );
  selected = selectLiveTranscriptionText(state, timing);
  assert.equal(selected.text, "");
});

test("end captions expire and connection changes clear the queue", () => {
  const timing = clock({ bufferedDelay: 0 });
  let state = enqueueTranscriptionMessage(
    createTranscriptionQueueState(),
    message({ mode: "end", text: "final", timestamp: 1000 }),
    timing,
    1000,
  );
  let selected = selectLiveTranscriptionText(state, timing);
  assert.equal(selected.text, "final");
  state = selected.state;

  selected = selectLiveTranscriptionText(
    state,
    clock({ bufferedDelay: 0, currentTime: 12 }),
  );
  assert.equal(selected.text, "");
  state = selected.state;

  state = enqueueTranscriptionMessage(
    state,
    message({
      utterance_id: "u2",
      mode: "end",
      text: "next",
      timestamp: 1000,
    }),
    clock({ bufferedDelay: 0, currentTime: 10 }),
    1000,
  );
  selected = selectLiveTranscriptionText(
    state,
    clock({ bufferedDelay: 0, currentTime: 10 }),
  );
  assert.equal(selected.text, "next");

  selected = selectLiveTranscriptionText(
    selected.state,
    clock({
      bufferedDelay: 0,
      currentTime: 0,
      connectionId: 2,
    }),
  );
  assert.equal(selected.text, "");
});

test("paused playback holds queued captions until currentTime advances", () => {
  const timing = clock({ bufferedDelay: 0 });
  let state = enqueueTranscriptionMessage(
    createTranscriptionQueueState(),
    message({ text: "first", timestamp: 1000 }),
    timing,
    1000,
  );
  let selected = selectLiveTranscriptionText(state, timing);
  assert.equal(selected.text, "first");
  state = selected.state;

  const paused = clock({
    bufferedDelay: 0,
    currentTime: 10,
    playing: false,
  });
  state = enqueueTranscriptionMessage(
    state,
    message({ seq: 1, text: "second", timestamp: 1000 }),
    paused,
    1000,
  );
  selected = selectLiveTranscriptionText(state, paused);
  assert.equal(selected.text, "first");

  selected = selectLiveTranscriptionText(
    selected.state,
    clock({ bufferedDelay: 0, currentTime: 11, playing: true }),
  );
  assert.equal(selected.text, "second");
});

test("jsmpeg and audio-less playback never display captions", () => {
  const timing = clock({
    mode: "jsmpeg",
    audioAvailable: false,
  });
  const state = enqueueTranscriptionMessage(
    createTranscriptionQueueState(),
    message({ timestamp: 1000 }),
    timing,
    1000,
  );
  const selected = selectLiveTranscriptionText(state, timing);
  assert.equal(selected.text, "");
});
