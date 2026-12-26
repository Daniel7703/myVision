"""Tests for the reproducible scale failure and migration drills."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "run_scale_resilience_drills.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "run_scale_resilience_drills", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class TestScaleResilienceDrills(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = _load_script()
        cls.report = cls.module.run_drills()

    def test_report_runs_all_required_drills(self) -> None:
        self.assertEqual(self.report["report"], "scale-resilience-drills")
        self.assertEqual(self.report["version"], 1)
        self.assertEqual(
            set(self.report["drills"]),
            {
                "control_plane_loss",
                "edge_node_loss",
                "network_partition_lease_expiry",
                "cordon_drain_migration",
                "model_shadow_switch_and_rollback",
            },
        )

    def test_summary_confirms_no_silent_loss_and_recovery(self) -> None:
        summary = self.report["summary"]
        self.assertTrue(summary["passed"])
        self.assertEqual(summary["drill_count"], 5)
        self.assertEqual(summary["failed_drills"], [])
        self.assertTrue(summary["no_silent_data_loss"])
        self.assertTrue(summary["duplicates_explainable"])
        self.assertTrue(summary["recovery_executable"])
        self.assertGreaterEqual(summary["wall_seconds"], 0.0)

    def test_every_drill_has_passing_checks_and_steps(self) -> None:
        for name, drill in self.report["drills"].items():
            with self.subTest(drill=name):
                self.assertEqual(drill["scenario"], name)
                self.assertTrue(drill["passed"])
                self.assertTrue(drill["checks"])
                self.assertTrue(all(drill["checks"].values()))
                self.assertTrue(drill["steps"])
                self.assertTrue(drill["no_silent_data_loss"])
                self.assertTrue(drill["duplicates_explainable"])
                self.assertTrue(drill["recovery_executable"])

    def test_control_plane_loss_buffers_and_deduplicates_events(self) -> None:
        drill = self.report["drills"]["control_plane_loss"]
        evidence = drill["evidence"]
        self.assertEqual(evidence["buffered_events"], 5)
        self.assertEqual(evidence["pending_after_restart"], 5)
        self.assertEqual(evidence["first_attempt_applied"], 5)
        self.assertEqual(evidence["retry_duplicates"], 5)
        self.assertEqual(evidence["stored_events"], 5)
        self.assertEqual(evidence["lost_events"], 0)
        self.assertEqual(evidence["acknowledged_outbox_records"], 5)
        self.assertEqual(evidence["final_pending"], 0)
        self.assertIn("idempotency", evidence["duplicate_explanation"])
        self.assertTrue(drill["checks"]["retry_acknowledged_as_duplicates"])
        self.assertTrue(drill["checks"]["all_events_present_once"])

    def test_edge_node_loss_reassigns_cameras_with_fencing(self) -> None:
        evidence = self.report["drills"]["edge_node_loss"]["evidence"]
        self.assertFalse(evidence["reassigned"][0]["from_node_id"] == "edge-b")
        self.assertEqual(evidence["dead_node"], "edge-a")
        self.assertEqual(evidence["healthy_node"], "edge-b")
        self.assertEqual(len(evidence["interruptions"]), 2)
        self.assertEqual(evidence["migration_count"], 2)
        self.assertEqual(evidence["unresolved_interruptions"], 0)
        self.assertEqual(evidence["old_owner_rejection"], "stale_epoch")
        self.assertEqual(evidence["new_owner"], "edge-b")
        self.assertEqual(evidence["new_owner_epoch"], 2)
        self.assertTrue(evidence["new_write_authorized"])

    def test_network_partition_lease_expiry_rejects_stale_writes(self) -> None:
        evidence = self.report["drills"]["network_partition_lease_expiry"]["evidence"]
        self.assertEqual(evidence["initial_epoch"], 1)
        self.assertEqual(evidence["grace_until"], 2007.0)
        self.assertEqual(evidence["expired_write_rejections"], ["lease_expired"])
        self.assertEqual(evidence["stale_write_rejections"], ["stale_epoch"])
        self.assertEqual(len(evidence["interruptions"]), 1)
        self.assertEqual(evidence["interruptions"][0]["reason"], "lease_expired")
        self.assertEqual(evidence["final_owner"], "edge-b")
        self.assertEqual(evidence["final_epoch"], 2)
        self.assertTrue(evidence["new_write_authorized"])

    def test_cordon_and_drain_migrates_all_cameras_to_target(self) -> None:
        evidence = self.report["drills"]["cordon_drain_migration"]["evidence"]
        self.assertTrue(evidence["cordoned"])
        self.assertTrue(evidence["drain_completed"])
        self.assertEqual(evidence["migrated_cameras"], ["front_door", "garage"])
        self.assertEqual(evidence["unmigrated_cameras"], [])
        self.assertEqual(len(evidence["migrations"]), 2)
        self.assertTrue(
            all(
                item["from_node_id"] == "edge-a"
                and item["to_node_id"] == "edge-b"
                and item["from_epoch"] == 1
                and item["to_epoch"] == 2
                for item in evidence["migrations"]
            )
        )
        self.assertEqual(evidence["old_epoch_rejection"], "stale_epoch")
        self.assertEqual(evidence["new_owner"], "edge-b")
        self.assertEqual(evidence["new_owner_epoch"], 2)
        self.assertTrue(evidence["new_write_authorized"])

    def test_shadow_index_switches_and_rolls_back_without_loss(self) -> None:
        drill = self.report["drills"]["model_shadow_switch_and_rollback"]
        evidence = drill["evidence"]
        self.assertEqual(evidence["v1_generation"], "embed:v1:3:prep-1")
        self.assertEqual(evidence["v2_generation"], "embed:v2:3:prep-1")
        self.assertEqual(evidence["dual_write_vectors"], 2)
        self.assertEqual(evidence["active_before_rollback"], "v2")
        self.assertEqual(evidence["active_after_rollback"], "v1")
        self.assertEqual(
            evidence["query_events_after_rollback"], ["event-1", "event-2"]
        )
        self.assertEqual(evidence["cleaned_generations"], ["embed:v2:3:prep-1"])
        self.assertEqual(evidence["v1_vectors_after_cleanup"], 2)
        self.assertEqual(evidence["v2_vectors_after_cleanup"], 0)
        self.assertTrue(drill["checks"]["rollback_restores_v1_without_rewriting"])
        self.assertTrue(drill["checks"]["cleanup_only_removes_retired_v2"])

    def test_cli_writes_report_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "nested" / "drills.json"
            exit_code = self.module.main(["--output", str(output_path)])
            self.assertEqual(exit_code, 0)
            report = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertTrue(report["summary"]["passed"])
            self.assertEqual(report["summary"]["drill_count"], 5)

    def test_cli_prints_report_to_stdout(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = self.module.main([])
        self.assertEqual(exit_code, 0)
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["report"], "scale-resilience-drills")
        self.assertTrue(report["summary"]["passed"])


if __name__ == "__main__":
    unittest.main()
