import assert from "node:assert/strict";
import test from "node:test";

import {
  buildCameraStatusSubscription,
  isSubscriptionFrame,
  nextSubscriptionCursor,
} from "../../src/utils/wsSubscriptionProtocol.ts";

test("buildCameraStatusSubscription scopes and sorts cameras", () => {
  const request = buildCameraStatusSubscription(["back", "front", "back", " "]);
  assert.equal(request.subscription_id, "camera-status:back,front");
  assert.deepEqual(request.scope.cameras, ["back", "front"]);
  assert.ok(request.scope.topics?.includes("*/+/state"));
  assert.ok(request.scope.topics?.includes("camera_activity"));
});

test("isSubscriptionFrame accepts protocol frames and rejects legacy updates", () => {
  assert.equal(
    isSubscriptionFrame({ type: "snapshot", subscription_id: "sub-1" }),
    true,
  );
  assert.equal(
    isSubscriptionFrame({ type: "delta", topic: "front/enabled/state" }),
    true,
  );
  assert.equal(
    isSubscriptionFrame({ type: "error", code: "invalid_scope" }),
    true,
  );
  assert.equal(isSubscriptionFrame({ type: "unsubscribed" }), true);
  assert.equal(isSubscriptionFrame({ topic: "stats", payload: {} }), false);
  assert.equal(isSubscriptionFrame({ type: "unknown" }), false);
  assert.equal(isSubscriptionFrame(null), false);
});

test("nextSubscriptionCursor validates non-negative integer cursors", () => {
  assert.equal(nextSubscriptionCursor({ type: "snapshot", cursor: 4 }), 4);
  assert.equal(nextSubscriptionCursor({ type: "delta", cursor: 0 }), 0);
  assert.equal(
    nextSubscriptionCursor({ type: "delta", cursor: -1 }),
    undefined,
  );
  assert.equal(
    nextSubscriptionCursor({ type: "delta", cursor: 1.5 }),
    undefined,
  );
  assert.equal(nextSubscriptionCursor({ type: "delta" }), undefined);
});
