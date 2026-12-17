import assert from "node:assert/strict";
import { test } from "node:test";
import type { ChatArtifact } from "../../src/types/artifact.ts";
import type { ChatMessage } from "../../src/types/chat.ts";
import {
  hasChatText,
  mergeChatArtifacts,
  removeArtifactFromMessages,
} from "../../src/utils/chatStream.ts";

const artifact = (
  id: string,
  status: ChatArtifact["status"] = "queued",
): ChatArtifact =>
  ({
    id,
    kind: "video",
    name: `${id}.mp4`,
    media_type: "video/mp4",
    storage_path: `/tmp/${id}.mp4`,
    size_bytes: 10,
    status,
    created_at: "2026-01-01T00:00:00",
  }) as ChatArtifact;

test("hasChatText only accepts non-empty strings", () => {
  assert.equal(hasChatText("hello"), true);
  assert.equal(hasChatText("   "), false);
  assert.equal(hasChatText([{ type: "text", text: "hello" }]), false);
});

test("mergeChatArtifacts appends new entries and updates existing ones", () => {
  const merged = mergeChatArtifacts(
    [artifact("a")],
    [artifact("a", "ready"), artifact("b")],
  );

  assert.deepEqual(
    merged.map((entry) => [entry.id, entry.status]),
    [
      ["a", "ready"],
      ["b", "queued"],
    ],
  );
});

test("removeArtifactFromMessages removes matching artifacts without mutating", () => {
  const messages = [
    {
      role: "assistant",
      content: "done",
      artifacts: [artifact("a"), artifact("b")],
    },
    { role: "user", content: "hello" },
  ] as ChatMessage[];

  const updated = removeArtifactFromMessages(messages, "a");

  assert.deepEqual(
    updated[0].artifacts?.map((entry) => entry.id),
    ["b"],
  );
  assert.equal(messages[0].artifacts?.length, 2);

  const emptied = removeArtifactFromMessages(
    [{ role: "assistant", content: "done", artifacts: [artifact("a")] }],
    "a",
  );
  assert.equal(emptied[0].artifacts, undefined);
});
