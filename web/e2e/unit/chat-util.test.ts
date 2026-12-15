import assert from "node:assert/strict";
import { test } from "node:test";
import { getEventIdsFromToolCalls } from "../../src/utils/chatUtil.ts";

test("get_event_video results add event ids", () => {
  const calls = [
    {
      name: "get_event_video",
      response: JSON.stringify({ id: "evt-video", camera: "front_door" }),
    },
  ] as unknown as Parameters<typeof getEventIdsFromToolCalls>[0];

  assert.deepEqual(getEventIdsFromToolCalls(calls), [{ id: "evt-video" }]);
});

test("deduplicates event ids across tools preserving first order", () => {
  const calls = [
    {
      name: "search_objects",
      response: JSON.stringify([{ id: "evt-1" }, { id: "evt-2" }]),
    },
    { name: "get_event_image", response: JSON.stringify({ id: "evt-2" }) },
    { name: "get_event_video", response: JSON.stringify({ id: "evt-3" }) },
  ] as unknown as Parameters<typeof getEventIdsFromToolCalls>[0];

  assert.deepEqual(getEventIdsFromToolCalls(calls), [
    { id: "evt-1" },
    { id: "evt-2" },
    { id: "evt-3" },
  ]);
});

test("ignores errors, missing ids and invalid json", () => {
  const calls = [
    { name: "get_event_video", response: "" },
    { name: "get_event_video", response: "not json" },
    { name: "get_event_video", response: JSON.stringify({ error: "failed" }) },
    {
      name: "get_event_video",
      response: JSON.stringify({ success: false, message: "no clip" }),
    },
    {
      name: "other_tool",
      response: JSON.stringify({ id: "evt-ignored" }),
    },
  ] as unknown as Parameters<typeof getEventIdsFromToolCalls>[0];

  assert.deepEqual(getEventIdsFromToolCalls(calls), []);
});
