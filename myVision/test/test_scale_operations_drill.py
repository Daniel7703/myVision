"""Tests for feature-switch, rollback, backup, and compatibility drills."""

from __future__ import annotations

import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "run_scale_operations_drill.py"
RUNBOOK_DOC = (
    REPO_ROOT / "docs" / "docs" / "development" / "scale-operations-runbook.md"
)


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "run_scale_operations_drill", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _bash_blocks(content: str) -> list[str]:
    return re.findall(r"```bash\n(.*?)\n```", content, re.DOTALL)


class TestScaleOperationsDrill(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = _load_script()
        cls.report = cls.module.run_drills()

    def test_report_runs_all_required_drills_and_passes(self) -> None:
        self.assertEqual(self.report["report"], "scale-operations-drill")
        self.assertEqual(self.report["version"], 1)
        self.assertEqual(
            set(self.report["drills"]),
            {
                "feature_switches",
                "migration_rollback",
                "backup_recovery",
                "legacy_data_compatibility",
            },
        )
        summary = self.report["summary"]
        self.assertTrue(summary["passed"])
        self.assertEqual(summary["drill_count"], 4)
        self.assertEqual(summary["failed_drills"], [])
        self.assertTrue(summary["feature_switches_verified"])
        self.assertTrue(summary["rollback_drill_passed"])
        self.assertTrue(summary["legacy_data_compatible"])
        self.assertGreaterEqual(summary["wall_seconds"], 0.0)

    def test_every_drill_has_passing_checks_and_steps(self) -> None:
        expected_check_counts = {
            "feature_switches": 8,
            "migration_rollback": 8,
            "backup_recovery": 6,
            "legacy_data_compatibility": 7,
        }
        for name, drill in self.report["drills"].items():
            with self.subTest(drill=name):
                self.assertEqual(drill["scenario"], name)
                self.assertTrue(drill["passed"])
                self.assertEqual(len(drill["checks"]), expected_check_counts[name])
                self.assertTrue(all(drill["checks"].values()))
                self.assertTrue(drill["steps"])

    def test_feature_switches_cover_switches_and_compatibility_rollback(
        self,
    ) -> None:
        drill = self.report["drills"]["feature_switches"]
        evidence = drill["evidence"]
        self.assertFalse(evidence["front_door_semantic"])
        self.assertEqual(evidence["front_door_source"], "site")
        self.assertTrue(evidence["garage_semantic"])
        self.assertEqual(evidence["garage_source"], "camera")
        self.assertTrue(evidence["back_yard_semantic"])
        self.assertEqual(evidence["back_yard_source"], "site")
        self.assertEqual(evidence["enabled_cameras"], ["garage", "back_yard"])
        self.assertEqual(evidence["disabled_cameras_after_kill_switch"], [])
        self.assertEqual(evidence["legacy_deployment_mode"], "all-in-one")
        self.assertEqual(evidence["configured_deployment_mode"], "control-plane")
        self.assertEqual(evidence["environment_deployment_mode"], "edge-agent")
        self.assertEqual(evidence["explicit_deployment_mode"], "all-in-one")
        self.assertFalse(evidence["compatibility_fallback_default"])
        self.assertTrue(evidence["compatibility_fallback_legacy"])
        self.assertFalse(evidence["compatibility_fallback_node_pool"])
        self.assertEqual(evidence["pooled_python_processes"], 1)
        self.assertEqual(evidence["pooled_frame_slots"], 64)
        self.assertEqual(evidence["legacy_python_processes"], 25)
        self.assertEqual(evidence["legacy_shm_slots_per_camera"], 50)
        self.assertTrue(evidence["rollback_plan_matches_pooled"])
        self.assertTrue(evidence["invalid_compatibility_rejected"])
        for check in (
            "semantic_switch_inheritance",
            "semantic_global_kill_switch",
            "legacy_defaults_preserved",
            "deployment_mode_precedence",
            "runtime_compatibility_fallback",
            "runtime_compatibility_rollback",
        ):
            with self.subTest(check=check):
                self.assertTrue(drill["checks"][check])

    def test_migration_rollback_restores_source_and_is_idempotent(self) -> None:
        drill = self.report["drills"]["migration_rollback"]
        evidence = drill["evidence"]
        self.assertEqual(evidence["migrate_exit_code"], 0)
        self.assertEqual(evidence["migrate_status"], "migrated")
        self.assertEqual(evidence["source_deployment_mode"], "edge-agent")
        self.assertEqual(evidence["control_plane_deployment_mode"], "control-plane")
        self.assertEqual(evidence["migrated_event_ids"], ["legacy-1", "legacy-2"])
        self.assertEqual(evidence["rollback_exit_code"], 0)
        self.assertEqual(evidence["rollback_status"], "rolled-back")
        self.assertFalse(evidence["rollback_already_rolled_back"])
        self.assertEqual(evidence["restored_event_ids"], ["legacy-1", "legacy-2"])
        self.assertTrue(evidence["source_config_restored_exactly"])
        self.assertTrue(evidence["target_files_removed"])
        self.assertEqual(evidence["manifest_status"], "rolled-back")
        self.assertEqual(evidence["repeat_rollback_exit_code"], 0)
        self.assertTrue(evidence["repeat_rollback_already_rolled_back"])
        self.assertEqual(evidence["repeat_rollback_restored_paths"], [])
        self.assertEqual(evidence["repeat_rollback_removed_paths"], [])
        for phrase in ("migrate_output", "rollback_output"):
            self.assertNotIn(phrase, evidence)

    def test_backup_recovery_restores_damaged_source_from_backups(self) -> None:
        drill = self.report["drills"]["backup_recovery"]
        evidence = drill["evidence"]
        self.assertEqual(evidence["migrate_status"], "migrated")
        self.assertEqual(
            evidence["backup_files"],
            {
                "source_config": "source-config.yml",
                "source_database": "source-database.sqlite",
            },
        )
        self.assertTrue(evidence["backup_checksums_match_manifest"])
        self.assertTrue(evidence["manifest_backup_ready"])
        self.assertTrue(evidence["source_damage_simulated"])
        self.assertEqual(evidence["rollback_exit_code"], 0)
        self.assertEqual(evidence["rollback_status"], "rolled-back")
        self.assertEqual(evidence["restored_event_ids"], ["backup-1", "backup-2"])
        self.assertTrue(evidence["restored_config_exact"])
        self.assertEqual(
            evidence["restored_path_basenames"], ["config.yml", "frigate.db"]
        )
        self.assertEqual(
            evidence["removed_path_basenames"], ["config.yml", "frigate.db"]
        )
        self.assertTrue(evidence["target_files_removed"])
        self.assertEqual(evidence["manifest_status"], "rolled-back")
        for check in (
            "migration_created_verified_backups",
            "backup_checksums_match_manifest",
            "source_damage_simulated",
            "rollback_restored_source_from_backup",
            "created_target_files_removed",
            "rollback_manifest_recorded",
        ):
            with self.subTest(check=check):
                self.assertTrue(drill["checks"][check])

    def test_legacy_data_compatibility_preserves_history_and_excludes_stale_state(
        self,
    ) -> None:
        drill = self.report["drills"]["legacy_data_compatibility"]
        evidence = drill["evidence"]
        self.assertEqual(evidence["migrate_exit_code"], 0)
        self.assertEqual(evidence["migrate_status"], "migrated")
        self.assertEqual(evidence["legacy_deployment_mode"], "all-in-one")
        self.assertEqual(evidence["migrated_source_mode"], "edge-agent")
        self.assertEqual(evidence["migrated_target_mode"], "control-plane")
        self.assertEqual(evidence["migrated_event_ids"], ["old-event-1", "old-event-2"])
        self.assertEqual(evidence["source_event_ids"], ["old-event-1", "old-event-2"])
        self.assertFalse(evidence["stale_runtime_state_copied"])
        self.assertTrue(evidence["target_has_vector_schema"])
        self.assertTrue(evidence["legacy_camera_streams_preserved"])

    def test_command_contract_matches_executed_cli_arguments(self) -> None:
        contract = self.report["command_contract"]
        migrate_args = self.module._migrate_args(
            Path("source/config.yml"),
            Path("source/frigate.db"),
            Path("center/config.yml"),
            Path("center/frigate.db"),
            Path("migration"),
        )
        self.assertEqual(migrate_args[0], contract["migrate_subcommand"])
        executed_migrate_flags = tuple(
            argument for argument in migrate_args if argument.startswith("--")
        )
        self.assertEqual(executed_migrate_flags, tuple(contract["migrate_flags"]))
        rollback_args = self.module._rollback_args(Path("migration/manifest.json"))
        self.assertEqual(rollback_args[0], contract["rollback_subcommand"])
        executed_rollback_flags = tuple(
            argument for argument in rollback_args if argument.startswith("--")
        )
        self.assertEqual(executed_rollback_flags, tuple(contract["rollback_flags"]))
        self.assertEqual(contract["migration_module"], "myVision.scale.migration")
        self.assertEqual(
            contract["deployment_modes"],
            [
                "all-in-one",
                "control-plane",
                "edge-agent",
            ],
        )
        self.assertEqual(contract["deployment_mode_env"], "FRIGATE_DEPLOYMENT_MODE")
        self.assertEqual(contract["semantic_search_switch"], "semantic_search.enabled")
        self.assertEqual(
            contract["runtime_compatibility_env"],
            "MYVISION_RUNTIME_COMPATIBILITY",
        )
        self.assertEqual(
            contract["runtime_compatibility_fallback"], "legacy-per-camera"
        )
        self.assertEqual(contract["runtime_compatibility_default"], "node-pool")

    def test_runbook_commands_match_command_contract(self) -> None:
        content = RUNBOOK_DOC.read_text(encoding="utf-8")
        contract = self.report["command_contract"]
        blocks = _bash_blocks(content)
        migrate_blocks = [
            block
            for block in blocks
            if f"{contract['migration_module']} {contract['migrate_subcommand']}"
            in block
        ]
        self.assertEqual(len(migrate_blocks), 1)
        for flag in contract["migrate_flags"]:
            with self.subTest(migrate_flag=flag):
                self.assertIn(flag, migrate_blocks[0])

        rollback_blocks = [
            block
            for block in blocks
            if f"{contract['migration_module']} {contract['rollback_subcommand']}"
            in block
        ]
        self.assertGreaterEqual(len(rollback_blocks), 2)
        for block in rollback_blocks:
            for flag in contract["rollback_flags"]:
                with self.subTest(rollback_flag=flag):
                    self.assertIn(flag, block)

        for token in (
            "scripts/run_scale_operations_drill.py",
            "myVision.test.test_scale_operations_drill",
            contract["deployment_mode_env"],
            contract["semantic_search_switch"],
            contract["runtime_compatibility_env"],
            contract["runtime_compatibility_fallback"],
            contract["runtime_compatibility_default"],
            "all-in-one",
            "control-plane",
            "edge-agent",
            "feature_switches",
            "migration_rollback",
            "backup_recovery",
            "legacy_data_compatibility",
            "failed-rolled-back",
            "INSERT OR IGNORE",
            "scale_*",
            "eventvector",
        ):
            with self.subTest(token=token):
                self.assertIn(token, content)

    def test_cli_writes_report_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "nested" / "operations.json"
            with patch.object(self.module, "run_drills", return_value=self.report):
                exit_code = self.module.main(["--output", str(output_path)])
            self.assertEqual(exit_code, 0)
            report = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(report["report"], "scale-operations-drill")
            self.assertTrue(report["summary"]["passed"])

    def test_cli_prints_report_to_stdout_and_fails_when_checks_fail(self) -> None:
        stdout = io.StringIO()
        with (
            redirect_stdout(stdout),
            patch.object(self.module, "run_drills", return_value=self.report),
        ):
            exit_code = self.module.main([])
        self.assertEqual(exit_code, 0)
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["report"], "scale-operations-drill")
        self.assertTrue(report["summary"]["passed"])

        failed_report = json.loads(json.dumps(self.report))
        failed_report["summary"]["passed"] = False
        failed_report["summary"]["failed_drills"] = ["feature_switches"]
        stdout = io.StringIO()
        with (
            redirect_stdout(stdout),
            patch.object(self.module, "run_drills", return_value=failed_report),
        ):
            exit_code = self.module.main([])
        self.assertEqual(exit_code, 1)
        self.assertFalse(json.loads(stdout.getvalue())["summary"]["passed"])


if __name__ == "__main__":
    unittest.main()
