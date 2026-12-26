"""Tests for the synthetic 1000-camera scale capacity validation report."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "collect_scale_capacity_report.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "collect_scale_capacity_report", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class TestScaleCapacityReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = _load_script()
        cls.report = cls.module.collect_report(cls.module.PRESETS["test"])

    def test_report_contains_required_sections(self) -> None:
        report = self.report
        self.assertEqual(report["report"], "scale-capacity-validation")
        self.assertEqual(report["version"], 1)
        self.assertEqual(report["preset"], "test")
        self.assertEqual(report["seed"], 20261223)
        for key in (
            "environment",
            "resource_usage",
            "scheduler",
            "ingest",
            "media_index",
            "vector_backfill",
            "storage",
        ):
            self.assertIn(key, report)

    def test_scheduler_accepts_all_cameras_for_every_event_profile(self) -> None:
        scheduler = self.report["scheduler"]
        self.assertEqual(scheduler["nodes"], 4)
        self.assertEqual(scheduler["sites"], 2)
        self.assertEqual(len(scheduler["profiles"]), 1)
        profile = scheduler["profiles"][0]
        self.assertEqual(profile["cameras"], 16)
        self.assertEqual(profile["accepted"], 16)
        self.assertEqual(profile["rejected"], 0)
        self.assertEqual(profile["rejected_reasons"], {})
        self.assertEqual(
            profile["cameras_per_node"],
            {"average": 4.0, "max": 4, "min": 4},
        )
        self.assertEqual(
            profile["capabilities"],
            {"gpu_nodes": 2, "npu_nodes": 2},
        )
        latency = profile["placement_latency"]
        self.assertEqual(latency["count"], 16)
        self.assertGreaterEqual(latency["p50_ms"], 0.0)
        self.assertGreaterEqual(latency["p95_ms"], latency["p50_ms"])
        self.assertGreaterEqual(latency["max_ms"], latency["p95_ms"])
        utilization = profile["node_utilization"]
        self.assertAlmostEqual(
            utilization["camera_capacity_utilization_percent"], 4.0, places=3
        )
        self.assertAlmostEqual(
            utilization["usable_camera_capacity_percent"], 5.714, places=2
        )
        self.assertLessEqual(utilization["accelerator_slot_utilization_percent"], 100.0)

    def test_storage_projection_matches_baseline_formulas_and_deviations(
        self,
    ) -> None:
        storage = self.report["storage"]
        assumptions = storage["assumptions"]
        self.assertEqual(assumptions["vector_dimensions"], 512)
        self.assertEqual(assumptions["recording_bitrate_mbps"], 4.0)
        self.assertEqual(assumptions["retention_days"], 90)
        self.assertEqual(assumptions["write_amplification"], 1.25)

        deviations = {
            str(item["dimension"]): item for item in storage["deviations_from_design"]
        }
        self.assertAlmostEqual(
            deviations["vector_dimensions"]["deviation_percent"], -33.333, places=2
        )
        self.assertAlmostEqual(
            deviations["event_storage_bytes_per_event"]["implementation_baseline"],
            6400.0,
        )
        self.assertAlmostEqual(
            deviations["event_storage_bytes_per_event"]["deviation_percent"],
            4.167,
            places=2,
        )
        self.assertAlmostEqual(
            deviations["recording_bitrate_mbps"]["deviation_percent"], 100.0
        )

        profile = storage["event_profiles"][0]
        self.assertEqual(profile["events_per_day"], 1_000_000)
        self.assertEqual(profile["bytes_per_event"], 6400)
        self.assertAlmostEqual(profile["daily_event_storage_bytes"], 6_400_000_000.0)
        self.assertAlmostEqual(
            profile["retained_event_storage_bytes"], 576_000_000_000.0
        )
        self.assertAlmostEqual(
            profile["provisioned_event_storage_bytes"],
            576_000_000_000.0 / 0.7,
        )
        self.assertAlmostEqual(profile["average_events_per_second"], 11.5741, places=3)
        self.assertAlmostEqual(profile["peak_5x_events_per_second"], 57.8704, places=3)
        self.assertAlmostEqual(profile["thumbnail_retained_storage_tb"], 9.216)
        self.assertAlmostEqual(
            profile["design_retained_event_storage_bytes"], 552_960_000_000.0
        )

        recording = storage["recording"]
        self.assertEqual(recording["cameras"], 16)
        self.assertAlmostEqual(recording["per_camera_daily_gb"], 43.2)
        self.assertAlmostEqual(recording["per_camera_retained_tb"], 3.888)
        self.assertAlmostEqual(recording["deviation_from_design_percent"], 100.0)
        self.assertAlmostEqual(recording["cluster_daily_gb"], 16 * 43.2)
        self.assertAlmostEqual(recording["cluster_retained_tb"], 16 * 3.888)
        self.assertAlmostEqual(
            recording["cluster_provisioned_tb"], 16 * 3.888 / 0.7, places=3
        )
        self.assertAlmostEqual(recording["design_cluster_retained_tb"], 16 * 1.944)

    def test_ingest_benchmark_applies_items_and_explains_duplicates(self) -> None:
        ingest = self.report["ingest"]
        self.assertEqual(ingest["items"], 200)
        self.assertEqual(ingest["batch_size"], 50)
        self.assertEqual(ingest["batch_count"], 4)
        self.assertEqual(ingest["applied"], 200)
        self.assertEqual(ingest["duplicates"], 0)
        self.assertEqual(ingest["failed"], 0)
        self.assertEqual(ingest["acknowledged"], 200)
        self.assertGreater(ingest["throughput_items_per_second"], 0.0)
        self.assertEqual(ingest["store_stats"]["total_items"], 200)
        self.assertEqual(ingest["store_stats"]["by_kind"]["event"], 200)
        self.assertEqual(len(ingest["store_stats"]["by_node"]), 4)
        replay = ingest["duplicate_replay"]
        self.assertEqual(replay["items"], 50)
        self.assertTrue(replay["acknowledged"])
        self.assertEqual(replay["applied"], 0)
        self.assertEqual(replay["duplicates"], 50)
        latency = ingest["batch_latency"]
        self.assertEqual(latency["count"], 4)
        self.assertGreaterEqual(latency["p95_ms"], latency["p50_ms"])
        self.assertGreaterEqual(latency["max_ms"], latency["p95_ms"])

    def test_media_index_benchmark_returns_authorized_decisions(self) -> None:
        media = self.report["media_index"]
        self.assertEqual(media["locations"], 100)
        self.assertEqual(media["authorized_playback_queries"], 20)
        for name in ("put", "get", "query_playback", "list_locations"):
            summary = media[name]
            self.assertGreaterEqual(summary["p50_ms"], 0.0)
            self.assertGreaterEqual(summary["p95_ms"], summary["p50_ms"])
            self.assertGreaterEqual(summary["max_ms"], summary["p95_ms"])
        self.assertEqual(media["put"]["count"], 100)
        self.assertEqual(media["query_playback"]["count"], 20)

    def test_vector_backfill_benchmark_processes_dual_modalities(self) -> None:
        backfill = self.report["vector_backfill"]
        self.assertEqual(backfill["events"], 24)
        self.assertEqual(backfill["cameras"], 4)
        self.assertEqual(backfill["embedded_embeddings"], 48)
        self.assertEqual(backfill["thumbnail_vectors"], 24)
        self.assertEqual(backfill["description_vectors"], 24)
        self.assertTrue(backfill["result"]["completed"])
        self.assertEqual(backfill["result"]["processed_events"], 24)
        self.assertEqual(backfill["result"]["total_shards"], 16)
        self.assertGreater(backfill["events_per_second"], 0.0)
        self.assertGreater(backfill["throughput_embeddings_per_second"], 0.0)
        projection = backfill["ninety_day_1m_per_day_projection"]
        self.assertEqual(projection["events"], 90_000_000)
        self.assertEqual(projection["embeddings_dual_modality"], 180_000_000)
        self.assertAlmostEqual(projection["average_embeddings_per_second"], 23.1481)
        self.assertAlmostEqual(
            projection["estimated_days_at_1000_embeddings_per_second"], 2.083
        )
        self.assertAlmostEqual(
            projection["estimated_days_at_500_embeddings_per_second"], 4.167
        )

    def test_resource_usage_records_hardware_and_planned_accelerators(self) -> None:
        resources = self.report["resource_usage"]
        self.assertEqual(resources["planned_accelerator_slots"], {"gpu": 8, "npu": 8})
        self.assertIn("note", resources)
        self.assertGreaterEqual(resources["process_cpu_utilization_percent"], 0.0)
        for name in ("gpu", "npu"):
            self.assertIn("available", resources[name])
            self.assertIn("utilization_percent", resources[name])
        environment = self.report["environment"]
        self.assertGreaterEqual(environment["cpu_count"], 1)
        self.assertGreater(environment["memory_total_bytes"], 0)
        self.assertIn("load_average_end", environment)

    def test_report_is_repeatable_for_deterministic_sections(self) -> None:
        again = self.module.collect_report(self.module.PRESETS["test"])

        def deterministic_profiles(report):
            return [
                {
                    key: value
                    for key, value in profile.items()
                    if key != "placement_latency"
                }
                for profile in report["scheduler"]["profiles"]
            ]

        self.assertEqual(
            deterministic_profiles(again), deterministic_profiles(self.report)
        )
        self.assertEqual(again["storage"], self.report["storage"])
        self.assertEqual(
            again["ingest"]["store_stats"], self.report["ingest"]["store_stats"]
        )
        self.assertEqual(
            again["vector_backfill"]["result"],
            self.report["vector_backfill"]["result"],
        )
        self.assertEqual(again["media_index"]["locations"], 100)
        self.assertEqual(again["media_index"]["authorized_playback_queries"], 20)

    def test_cli_writes_report_and_rejects_unknown_preset(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nested" / "capacity.json"
            exit_code = self.module.main(["--preset", "test", "--output", str(output)])
            self.assertEqual(exit_code, 0)
            payload = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(payload["report"], "scale-capacity-validation")
            self.assertEqual(payload["preset"], "test")
            self.assertTrue(output.read_text(encoding="utf-8").endswith("\n"))

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                self.module.main(["--preset", "missing"])
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
