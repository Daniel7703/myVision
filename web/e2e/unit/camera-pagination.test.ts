import assert from "node:assert/strict";
import test from "node:test";

import {
  clampCameraPage,
  paginateCameras,
} from "../../src/utils/cameraPagination.ts";

test("paginateCameras slices pages and reports boundaries", () => {
  const cameras = Array.from({ length: 25 }, (_, index) => `camera-${index}`);
  const first = paginateCameras(cameras, 1, 12);
  assert.equal(first.items.length, 12);
  assert.equal(first.items[0], "camera-0");
  assert.equal(first.page, 1);
  assert.equal(first.pageCount, 3);
  assert.equal(first.startIndex, 0);
  assert.equal(first.endIndex, 12);
  assert.equal(first.hasPrevious, false);
  assert.equal(first.hasNext, true);

  const last = paginateCameras(cameras, 3, 12);
  assert.deepEqual(last.items, ["camera-24"]);
  assert.equal(last.startIndex, 24);
  assert.equal(last.endIndex, 25);
  assert.equal(last.hasPrevious, true);
  assert.equal(last.hasNext, false);
});

test("paginateCameras clamps out of range pages and handles empty lists", () => {
  const cameras = ["front", "back"];
  const clamped = paginateCameras(cameras, 99, 1);
  assert.equal(clamped.page, 2);
  assert.deepEqual(clamped.items, ["back"]);

  const empty = paginateCameras([], 4, 12);
  assert.deepEqual(empty.items, []);
  assert.equal(empty.page, 1);
  assert.equal(empty.pageCount, 1);
  assert.equal(empty.hasPrevious, false);
  assert.equal(empty.hasNext, false);
  assert.equal(clampCameraPage(0, 2, 12), 1);
});
