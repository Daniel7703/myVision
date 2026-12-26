"""Tests for metrics aggregation cache and label cardinality controls."""

from __future__ import annotations

import unittest

from myVision.scale.metrics_cache import (
    MAX_EVENT_LABELS_PER_CAMERA,
    MetricsAggregationCache,
    bound_event_counts,
    scope_global_stats,
)


class TestMetricsAggregationCache(unittest.TestCase):
    def test_repeated_lookup_hits_cache_and_expiry_refreshes(self) -> None:
        now = [10.0]
        cache = MetricsAggregationCache(
            ttl_seconds=5.0,
            max_entries=2,
            clock=lambda: now[0],
        )
        loads = [0]

        def loader() -> dict[str, int]:
            loads[0] += 1
            return {"load": loads[0]}

        first = cache.get_or_compute(("event_counts",), loader)
        second = cache.get_or_compute(("event_counts",), loader)
        self.assertFalse(first.hit)
        self.assertTrue(second.hit)
        self.assertEqual(first.value, {"load": 1})
        self.assertEqual(second.value, {"load": 1})
        self.assertEqual(loads[0], 1)
        stats = cache.stats()
        self.assertEqual(stats["hits"], 1)
        self.assertEqual(stats["misses"], 1)
        self.assertEqual(stats["refreshes"], 1)
        self.assertEqual(stats["entries"], 1)

        now[0] = 16.0
        refreshed = cache.get_or_compute(("event_counts",), loader)
        self.assertFalse(refreshed.hit)
        self.assertEqual(refreshed.value, {"load": 2})
        self.assertEqual(cache.stats()["misses"], 2)
        self.assertEqual(cache.stats()["refreshes"], 2)

        cache.get_or_compute(("other",), lambda: "value")
        cache.get_or_compute(("third",), lambda: "value")
        self.assertLessEqual(cache.stats()["entries"], 2)
        self.assertEqual(cache.invalidate(("other",)), 1)
        self.assertEqual(cache.invalidate(), 1)

    def test_bound_event_counts_limits_labels_and_total_series(self) -> None:
        rows = [
            {"camera": "front", "label": f"label-{index}", "Count": index + 1}
            for index in range(30)
        ]
        rows.extend(
            {"camera": f"cam-{index}", "label": "person", "Count": index + 1}
            for index in range(30)
        )
        bounded = bound_event_counts(
            rows,
            max_series=12,
            max_labels_per_camera=5,
        )
        self.assertLessEqual(len(bounded), 12)
        self.assertEqual(
            sum(row["Count"] for row in bounded), sum(row["Count"] for row in rows)
        )
        per_camera: dict[str, int] = {}
        for row in bounded:
            per_camera[row["camera"]] = per_camera.get(row["camera"], 0) + 1
        for count in per_camera.values():
            self.assertLessEqual(count, 5)
        self.assertLessEqual(per_camera.get("front", 0), 5)

        default_bounded = bound_event_counts(rows)
        self.assertLessEqual(len(default_bounded), 2000)
        self.assertLessEqual(MAX_EVENT_LABELS_PER_CAMERA, 100)

        invalid = [
            {"camera": "front", "label": "person", "Count": "bad"},
            {"camera": "front", "label": "person", "Count": -2},
            {"camera": "front", "label": "", "Count": 4},
        ]
        self.assertEqual(
            bound_event_counts(invalid),
            [{"camera": "front", "label": "other", "Count": 4.0}],
        )

    def test_scope_global_stats_trims_cameras_without_mutating_source(self) -> None:
        source = {
            "cameras": {
                "front": {"camera_fps": 5, "detectors": ["gpu"]},
                "back": {"camera_fps": 2},
            },
            "service": {"last_updated": 10},
        }
        scoped = scope_global_stats(
            source,
            camera_ids=["front"],
            scope={"site_id": "site-a", "node_id": None, "camera_id": None},
        )
        self.assertEqual(list(scoped["cameras"]), ["front"])
        self.assertEqual(scoped["cameras"]["front"]["camera_fps"], 5)
        self.assertEqual(scoped["scope"]["camera_ids"], ["front"])
        self.assertIn("back", source["cameras"])
        scoped["cameras"]["front"]["camera_fps"] = 0
        self.assertEqual(source["cameras"]["front"]["camera_fps"], 5)


if __name__ == "__main__":
    unittest.main()
