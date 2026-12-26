import assert from "node:assert/strict";
import { test } from "node:test";

import { applySchemaDefaults } from "../../src/lib/config-schema/transformer.ts";

test("applies defaults to additionalProperties entries without overwriting values", () => {
  const schema = {
    type: "object",
    properties: {
      audio: {
        type: "object",
        properties: {
          transcription_protocol: {
            type: "string",
            default: "auto",
          },
        },
      },
    },
    additionalProperties: {
      type: "object",
      properties: {
        model: { type: "string", default: "" },
        transcription_protocol: { type: "string", default: "auto" },
      },
    },
  };

  const result = applySchemaDefaults(schema, {
    audio: {},
    openai: { model: "gpt-4o" },
    saved: true,
  });

  assert.deepEqual(result, {
    audio: { transcription_protocol: "auto" },
    openai: { model: "gpt-4o", transcription_protocol: "auto" },
    saved: true,
  });
  assert.deepEqual((result.openai as Record<string, unknown>).model, "gpt-4o");
});

test("does not treat declared properties or arrays as dictionary entries", () => {
  const schema = {
    type: "object",
    properties: {
      declared: { type: "string" },
    },
    additionalProperties: {
      type: "object",
      properties: {
        enabled: { type: "boolean", default: true },
      },
    },
  };

  const result = applySchemaDefaults(schema, {
    declared: "value",
    entries: [{ custom: 1 }],
  });

  assert.equal(result.declared, "value");
  assert.deepEqual(result.entries, [{ custom: 1 }]);
});
