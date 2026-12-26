import assert from "node:assert/strict";
import { test } from "node:test";

import {
  buildFramePrivacyWritePlan,
  type FramePrivacyWritePlan,
} from "../../src/utils/framePrivacy.ts";

const globalEffective = () => ({
  enabled: false,
  kind: "blur",
  params: { strength: 15 },
  surfaces: {
    preview: true,
    export: true,
    share: true,
    vision_model_input: true,
  },
  extend_to_recording: false,
  extend_to_detection: false,
  max_fps: 10,
  regions: {
    mode: "full_frame",
    categories: ["person", "face", "license_plate"],
    padding: 0,
    no_region_fallback: "full_frame",
  },
});

type GlobalEffective = ReturnType<typeof globalEffective>;

function build(mutate?: (form: GlobalEffective) => void): {
  plan: FramePrivacyWritePlan;
  form: GlobalEffective;
} {
  const baseline = globalEffective();
  const form = globalEffective();
  mutate?.(form);

  return { plan: buildFramePrivacyWritePlan(form, baseline), form };
}

function asRecord(value: object): Record<string, unknown> {
  return value as unknown as Record<string, unknown>;
}

test("no field differs from the global value, so the whole section is removed", () => {
  assert.deepEqual(build().plan, { kind: "delete" });
});

test("only the changed scalars are written", () => {
  const { plan } = build((form) => {
    form.enabled = true;
    form.max_fps = 5;
  });

  assert.deepEqual(plan, {
    kind: "write",
    fields: { enabled: true, max_fps: 5 },
  });
});

test("a field restored to the global value is not written", () => {
  const { plan } = build((form) => {
    form.extend_to_detection = true;
  });

  assert.deepEqual(plan, {
    kind: "write",
    fields: { extend_to_detection: true },
  });
});

test("changing one surface writes the complete surfaces object", () => {
  const { plan } = build((form) => {
    form.surfaces.share = false;
  });

  assert.deepEqual(plan, {
    kind: "write",
    fields: {
      surfaces: {
        preview: true,
        export: true,
        share: false,
        vision_model_input: true,
      },
    },
  });
});

test("changing one param writes the complete params object", () => {
  const { plan } = build((form) => {
    form.params.strength = 40;
  });

  assert.deepEqual(plan, {
    kind: "write",
    fields: { params: { strength: 40 } },
  });
});

test("adding a param writes the complete params object with the new key", () => {
  const { plan } = build((form) => {
    form.params = { strength: 15, block_size: 8 };
  });

  assert.deepEqual(plan, {
    kind: "write",
    fields: { params: { strength: 15, block_size: 8 } },
  });
});

test("emptying params writes an empty object", () => {
  const { plan } = build((form) => {
    form.params = {};
  });

  assert.deepEqual(plan, { kind: "write", fields: { params: {} } });
});

test("only the changed regions leaf is written", () => {
  const { plan } = build((form) => {
    form.regions.mode = "detections";
  });

  assert.deepEqual(plan, {
    kind: "write",
    fields: { regions: { mode: "detections" } },
  });
});

test("a changed categories array is written as a whole", () => {
  const { plan } = build((form) => {
    form.regions.categories = ["person"];
  });

  assert.deepEqual(plan, {
    kind: "write",
    fields: { regions: { categories: ["person"] } },
  });
});

test("unknown fields are passed through so the backend rejects them", () => {
  const { plan } = build((form) => {
    asRecord(form).strenght = 20;
    asRecord(form.regions).fallback = "full_frame";
  });

  assert.deepEqual(plan, {
    kind: "write",
    fields: { strenght: 20, regions: { fallback: "full_frame" } },
  });
});

test("a null value is written so the backend rejects it", () => {
  const { plan } = build((form) => {
    asRecord(form).max_fps = null;
  });

  assert.deepEqual(plan, { kind: "write", fields: { max_fps: null } });
});

test("a params value that is not a mapping is passed through", () => {
  const { plan } = build((form) => {
    asRecord(form).params = null;
  });

  assert.deepEqual(plan, { kind: "write", fields: { params: null } });
});

test("a cleared value is not written", () => {
  const { plan } = build((form) => {
    asRecord(form).max_fps = undefined;
  });

  assert.deepEqual(plan, { kind: "delete" });
});

test("form artifacts do not count as changes", () => {
  const { plan } = build((form) => {
    form.params = { strength: 15, extra: undefined };
  });

  assert.deepEqual(plan, { kind: "delete" });
});

test("an empty baseline writes every field", () => {
  const plan = buildFramePrivacyWritePlan(globalEffective(), undefined);

  assert.deepEqual(plan, { kind: "write", fields: globalEffective() });
});

test("form data that is not an object carries no fields", () => {
  const plan = buildFramePrivacyWritePlan(undefined, globalEffective());

  assert.deepEqual(plan, { kind: "delete" });
});

test("the written fields are copies of the form values", () => {
  const { plan, form } = build((form) => {
    form.surfaces.share = false;
    form.regions.categories = ["person"];
  });

  if (plan.kind !== "write") {
    throw new Error("expected a write plan");
  }

  const surfaces = plan.fields.surfaces as Record<string, boolean>;
  const categories = plan.fields.regions as Record<string, unknown>;

  surfaces.share = true;
  categories.categories = ["person", "face", "license_plate"];

  assert.equal(form.surfaces.share, false);
  assert.deepEqual(form.regions.categories, ["person"]);
});
