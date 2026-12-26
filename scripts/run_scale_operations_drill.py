"""Run reproducible scale feature-switch, rollback, and compatibility drills.

Usage from the repository root:

    .venv/bin/python scripts/run_scale_operations_drill.py \
      --output /tmp/scale-operations-drill.json

The drills validate the deployment mode, semantic search, and runtime
compatibility switches, exercise the documented single-node migration and
rollback commands with backups and legacy data, and compare the executed
command options with the operations runbook command contract.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from peewee import SqliteDatabase  # noqa: E402
from peewee_migrate import Router  # noqa: E402
from ruamel.yaml import YAML  # noqa: E402

import myVision.test  # noqa: E402,F401 - installs test labelmap fixtures
from myVision.config import FrigateConfig  # noqa: E402
from myVision.models import Event  # noqa: E402
from myVision.scale.config_policy import (  # noqa: E402
    ConfigPolicyResolver,
    is_semantic_search_enabled,
    semantic_search_enabled_cameras,
)
from myVision.scale.entrypoints import resolve_deployment_mode  # noqa: E402
from myVision.scale.node_runtime import (  # noqa: E402
    RUNTIME_COMPATIBILITY_ENV,
    NodeRuntimeConfigError,
    build_resource_plan,
    resolve_compatibility_fallback,
)

logging.getLogger("myVision.util.services").setLevel(logging.ERROR)

MIGRATION_MODULE = "myVision.scale.migration"
MIGRATE_FLAGS = (
    "--source-config",
    "--source-database",
    "--control-plane-config",
    "--control-plane-database",
    "--node-id",
    "--site-id",
    "--control-plane-url",
    "--migration-dir",
    "--capability",
)
ROLLBACK_FLAGS = ("--manifest",)
DEPLOYMENT_MODE_ENV = "FRIGATE_DEPLOYMENT_MODE"
LEGACY_COMPATIBILITY_VALUE = "legacy-per-camera"
NODE_POOL_COMPATIBILITY_VALUE = "node-pool"
SEMANTIC_SEARCH_SWITCH = "semantic_search.enabled"
MIGRATIONS_DIR = REPO_ROOT / "migrations"
CONTROL_PLANE_URL = "ws://control-plane:5001/edge/connect"


class _Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _drill_record(
    scenario: str,
    steps: list[str],
    evidence: dict[str, Any],
    checks: dict[str, bool],
) -> dict[str, Any]:
    passed = bool(checks) and all(checks.values())
    return {
        "scenario": scenario,
        "steps": steps,
        "evidence": evidence,
        "checks": checks,
        "passed": passed,
    }


def _camera_config(site: str | None = None) -> dict[str, Any]:
    camera: dict[str, Any] = {
        "ffmpeg": {
            "inputs": [
                {
                    "path": "rtsp://10.0.0.10:554/stream1",
                    "roles": ["detect", "record"],
                }
            ]
        },
        "detect": {"width": 1280, "height": 720, "fps": 5},
    }
    if site is not None:
        camera["site"] = site
    return camera


def _legacy_config_data(database_path: Path) -> dict[str, Any]:
    return {
        "mqtt": {"enabled": False},
        "cameras": {"front_door": _camera_config()},
        "database": {"path": str(database_path)},
        "auth": {"enabled": False},
    }


def _switch_config_data() -> dict[str, Any]:
    data: dict[str, Any] = {
        "mqtt": {"enabled": False},
        "semantic_search": {"enabled": True},
        "sites": {
            "site-a": {"semantic_search": {"enabled": False}},
            "site-b": {"semantic_search": {"enabled": True}},
        },
        "cameras": {
            "front_door": _camera_config("site-a"),
            "garage": {
                **_camera_config("site-a"),
                "semantic_search": {"enabled": True},
            },
            "back_yard": _camera_config("site-b"),
        },
        "auth": {"enabled": False},
    }
    return data


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    parser = YAML(typ="rt")
    parser.preserve_quotes = True
    with path.open("w", encoding="utf-8") as handle:
        parser.dump(data, handle)


def _load_yaml(path: Path) -> dict[str, Any]:
    loaded = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise AssertionError(f"{path} did not contain a mapping")
    return loaded


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _create_database(path: Path, event_ids: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    for logger_name in ("peewee_migrate", "peewee_migrate.logs"):
        migration_logger = logging.getLogger(logger_name)
        migration_logger.handlers.clear()
        migration_logger.setLevel(logging.WARNING)
        migration_logger.propagate = False
    database = SqliteDatabase(str(path))
    try:
        Router(database, migrate_dir=str(MIGRATIONS_DIR)).run()
        database.bind([Event])
        now = datetime.datetime(2026, 1, 1, 12, 0, 0).timestamp()
        for index, event_id in enumerate(event_ids):
            Event.create(
                id=event_id,
                label="person",
                camera="front_door",
                start_time=now + index * 60,
                end_time=now + (index + 1) * 60,
                top_score=0.9,
                score=0.9,
                false_positive=False,
                zones=[],
                thumbnail="",
                has_clip=True,
                has_snapshot=True,
                region=[],
                box=[],
                area=0,
                plus_id="",
                model_hash="",
                detector_type="cpu",
                model_type="ssd",
                data={},
            )
    finally:
        database.close()


def _event_ids(path: Path) -> list[str]:
    database = SqliteDatabase(str(path))
    try:
        database.bind([Event])
        return sorted(event.id for event in Event.select())
    finally:
        database.close()


def _table_names(path: Path) -> set[str]:
    connection = sqlite3.connect(str(path))
    try:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    finally:
        connection.close()
    return {str(row[0]) for row in rows}


def _write_source(directory: Path, *, event_ids: list[str]) -> tuple[Path, Path]:
    source_config = directory / "source" / "config.yml"
    source_database = directory / "source" / "frigate.db"
    _write_yaml(source_config, _legacy_config_data(source_database))
    _create_database(source_database, event_ids)
    return source_config, source_database


def _migrate_args(
    source_config: Path,
    source_database: Path,
    target_config: Path,
    target_database: Path,
    migration_directory: Path,
) -> list[str]:
    return [
        "migrate",
        "--source-config",
        str(source_config),
        "--source-database",
        str(source_database),
        "--control-plane-config",
        str(target_config),
        "--control-plane-database",
        str(target_database),
        "--node-id",
        "edge-1",
        "--site-id",
        "site-a",
        "--control-plane-url",
        CONTROL_PLANE_URL,
        "--migration-dir",
        str(migration_directory),
        "--capability",
        "gpu",
    ]


def _rollback_args(manifest_path: Path) -> list[str]:
    return ["rollback", "--manifest", str(manifest_path)]


def _run_migration_cli(arguments: list[str]) -> tuple[int, dict[str, Any]]:
    completed = subprocess.run(
        [sys.executable, "-m", MIGRATION_MODULE, *arguments],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    payload: dict[str, Any] = {}
    try:
        loaded = json.loads(completed.stdout)
        if isinstance(loaded, dict):
            payload = loaded
    except json.JSONDecodeError:
        payload = {}
    return completed.returncode, payload


def _feature_switch_drill() -> dict[str, Any]:
    switch_config = FrigateConfig(**_switch_config_data())
    resolver = ConfigPolicyResolver(switch_config)
    front_door = resolver.semantic_search_enabled("front_door")
    garage = resolver.semantic_search_enabled("garage")
    back_yard = resolver.semantic_search_enabled("back_yard")
    enabled_cameras = semantic_search_enabled_cameras(
        switch_config,
        ["front_door", "garage", "back_yard", "garage"],
    )
    switch_config.semantic_search.enabled = False
    disabled_cameras = semantic_search_enabled_cameras(
        switch_config,
        ["front_door", "garage", "back_yard"],
    )
    disabled_global = is_semantic_search_enabled(switch_config)

    legacy_data = _legacy_config_data(Path("/tmp/legacy-placeholder.db"))
    legacy_data.pop("database")
    legacy_config = FrigateConfig(**legacy_data)
    legacy_defaults = (
        legacy_config.deployment.mode.value == "all-in-one"
        and not legacy_config.semantic_search.enabled
        and not legacy_config.sites
        and not legacy_config.edge_nodes
        and legacy_config.cameras["front_door"].site is None
        and not is_semantic_search_enabled(legacy_config)
    )

    mode_data = _switch_config_data()
    mode_data["deployment"] = {
        "mode": "control-plane",
        "media_access": {"mode": "direct-signed"},
    }
    mode_config = FrigateConfig(**mode_data)
    previous_mode = os.environ.pop(DEPLOYMENT_MODE_ENV, None)
    try:
        configured_mode = resolve_deployment_mode(mode_config).value
        os.environ[DEPLOYMENT_MODE_ENV] = "edge-agent"
        env_mode = resolve_deployment_mode(mode_config).value
        explicit_mode = resolve_deployment_mode(mode_config, "all-in-one").value
    finally:
        if previous_mode is None:
            os.environ.pop(DEPLOYMENT_MODE_ENV, None)
        else:
            os.environ[DEPLOYMENT_MODE_ENV] = previous_mode
    legacy_mode = resolve_deployment_mode(legacy_config).value

    default_fallback = resolve_compatibility_fallback(environ={})
    legacy_fallback = resolve_compatibility_fallback(
        environ={RUNTIME_COMPATIBILITY_ENV: LEGACY_COMPATIBILITY_VALUE}
    )
    node_fallback = resolve_compatibility_fallback(
        environ={RUNTIME_COMPATIBILITY_ENV: NODE_POOL_COMPATIBILITY_VALUE}
    )
    invalid_rejected = False
    try:
        resolve_compatibility_fallback(
            environ={RUNTIME_COMPATIBILITY_ENV: "unsupported-layout"}
        )
    except NodeRuntimeConfigError:
        invalid_rejected = True
    pooled_plan = build_resource_plan(12)
    legacy_plan = build_resource_plan(12, compatibility_fallback=legacy_fallback)
    rolled_back_plan = build_resource_plan(
        12,
        compatibility_fallback=resolve_compatibility_fallback(
            environ={RUNTIME_COMPATIBILITY_ENV: NODE_POOL_COMPATIBILITY_VALUE}
        ),
    )

    checks = {
        "semantic_switch_inheritance": (
            front_door.value is False
            and front_door.source == "site"
            and garage.value is True
            and garage.source == "camera"
            and back_yard.value is True
            and back_yard.source == "site"
            and enabled_cameras == ["garage", "back_yard"]
        ),
        "semantic_global_kill_switch": (
            disabled_global is False and disabled_cameras == []
        ),
        "legacy_defaults_preserved": legacy_defaults,
        "deployment_mode_precedence": (
            legacy_mode == "all-in-one"
            and configured_mode == "control-plane"
            and env_mode == "edge-agent"
            and explicit_mode == "all-in-one"
        ),
        "runtime_compatibility_default_and_node_pool": (
            not default_fallback
            and not node_fallback
            and pooled_plan.compatibility_fallback is False
            and pooled_plan.python_processes == 1
            and pooled_plan.camera_python_processes == 0
            and pooled_plan.frame_slots == 64
            and pooled_plan.frame_bytes == 64 * 1024 * 1024
        ),
        "runtime_compatibility_fallback": (
            legacy_fallback is True
            and legacy_plan.compatibility_fallback is True
            and legacy_plan.python_processes == 25
            and legacy_plan.camera_python_processes == 24
            and legacy_plan.per_camera_shm_slots == 50
            and legacy_plan.per_camera_shm_bytes == 50 * 1920 * 1080 * 3 // 2
        ),
        "runtime_compatibility_rollback": (
            rolled_back_plan == pooled_plan
            and rolled_back_plan.compatibility_fallback is False
        ),
        "invalid_compatibility_rejected": invalid_rejected,
    }
    return _drill_record(
        "feature_switches",
        [
            "resolve legacy configuration defaults without cluster fields",
            "verify global, site, and camera semantic search switch inheritance",
            "disable the global semantic search switch and confirm all cameras disable",
            "verify explicit, environment, and configured deployment mode precedence",
            "resolve runtime compatibility fallback through the environment switch",
            "roll back from legacy per-camera runtime to the pooled node runtime",
        ],
        {
            "front_door_semantic": front_door.value,
            "front_door_source": front_door.source,
            "garage_semantic": garage.value,
            "garage_source": garage.source,
            "back_yard_semantic": back_yard.value,
            "back_yard_source": back_yard.source,
            "enabled_cameras": enabled_cameras,
            "disabled_cameras_after_kill_switch": disabled_cameras,
            "legacy_deployment_mode": legacy_mode,
            "configured_deployment_mode": configured_mode,
            "environment_deployment_mode": env_mode,
            "explicit_deployment_mode": explicit_mode,
            "compatibility_fallback_default": default_fallback,
            "compatibility_fallback_legacy": legacy_fallback,
            "compatibility_fallback_node_pool": node_fallback,
            "pooled_python_processes": pooled_plan.python_processes,
            "pooled_frame_slots": pooled_plan.frame_slots,
            "legacy_python_processes": legacy_plan.python_processes,
            "legacy_shm_slots_per_camera": legacy_plan.per_camera_shm_slots,
            "rollback_plan_matches_pooled": rolled_back_plan == pooled_plan,
            "invalid_compatibility_rejected": invalid_rejected,
        },
        checks,
    )


def _migration_rollback_drill() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as raw_directory:
        directory = Path(raw_directory)
        source_config, source_database = _write_source(
            directory, event_ids=["legacy-1", "legacy-2"]
        )
        original_config_sha = _sha256(source_config)
        target_config = directory / "center" / "config.yml"
        target_database = directory / "center" / "frigate.db"
        migration_directory = directory / "migration"

        migrate_code, migrated = _run_migration_cli(
            _migrate_args(
                source_config,
                source_database,
                target_config,
                target_database,
                migration_directory,
            )
        )
        manifest_path = Path(str(migrated.get("manifest_path", "")))
        manifest_exists = manifest_path.is_file()
        source_data = _load_yaml(source_config)
        target_data = _load_yaml(target_config) if target_config.is_file() else {}
        target_events = _event_ids(target_database) if target_database.is_file() else []
        manifest_after_migrate = (
            json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest_exists
            else {}
        )

        rollback_code, rollback = _run_migration_cli(_rollback_args(manifest_path))
        restored_events = _event_ids(source_database)
        source_restored_hash = _sha256(source_config)
        target_removed = not target_config.exists() and not target_database.exists()
        manifest_after_rollback = (
            json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest_exists
            else {}
        )
        repeated_code, repeated = _run_migration_cli(_rollback_args(manifest_path))
        repeated_events = _event_ids(source_database)
        repeated_source_hash = _sha256(source_config)

    checks = {
        "migrate_cli_succeeded": (
            migrate_code == 0
            and migrated.get("status") == "migrated"
            and manifest_exists
            and manifest_after_migrate.get("status") == "migrated"
        ),
        "configs_switched": (
            source_data.get("deployment", {}).get("mode") == "edge-agent"
            and source_data.get("deployment", {}).get("node_id") == "edge-1"
            and sample_value(source_data, "deployment", "control_plane_url")
            == CONTROL_PLANE_URL
            and target_data.get("deployment", {}).get("mode") == "control-plane"
            and target_data.get("edge_nodes", {}).get("edge-1", {}).get("site")
            == "site-a"
        ),
        "historical_events_copied": target_events == ["legacy-1", "legacy-2"],
        "rollback_cli_succeeded": (
            rollback_code == 0
            and rollback.get("status") == "rolled-back"
            and rollback.get("already_rolled_back") is False
        ),
        "source_restored": (
            source_restored_hash == original_config_sha
            and restored_events == ["legacy-1", "legacy-2"]
        ),
        "target_removed": target_removed,
        "manifest_marked_rolled_back": (
            manifest_after_rollback.get("status") == "rolled-back"
        ),
        "repeat_rollback_idempotent": (
            repeated_code == 0
            and repeated.get("status") == "rolled-back"
            and repeated.get("already_rolled_back") is True
            and repeated.get("restored_paths") == []
            and repeated.get("removed_paths") == []
            and repeated_events == ["legacy-1", "legacy-2"]
            and repeated_source_hash == original_config_sha
        ),
    }
    return _drill_record(
        "migration_rollback",
        [
            "write a legacy all-in-one configuration and historical events",
            "run the documented migration CLI with an explicit migration directory",
            "verify source edge-agent and target control-plane configuration",
            "verify historical events are merged into the control-plane database",
            "run the documented rollback CLI using the manifest path",
            "verify source restoration, target removal, and idempotent repeat rollback",
        ],
        {
            "migrate_exit_code": migrate_code,
            "migrate_status": migrated.get("status"),
            "source_deployment_mode": source_data.get("deployment", {}).get("mode"),
            "control_plane_deployment_mode": target_data.get("deployment", {}).get(
                "mode"
            ),
            "migrated_event_ids": target_events,
            "rollback_exit_code": rollback_code,
            "rollback_status": rollback.get("status"),
            "rollback_already_rolled_back": rollback.get("already_rolled_back"),
            "restored_event_ids": restored_events,
            "source_config_restored_exactly": source_restored_hash
            == original_config_sha,
            "target_files_removed": target_removed,
            "manifest_status": manifest_after_rollback.get("status"),
            "repeat_rollback_exit_code": repeated_code,
            "repeat_rollback_already_rolled_back": repeated.get("already_rolled_back"),
            "repeat_rollback_restored_paths": repeated.get("restored_paths"),
            "repeat_rollback_removed_paths": repeated.get("removed_paths"),
        },
        checks,
    )


def sample_value(mapping: dict[str, Any], *keys: str) -> Any:
    value: Any = mapping
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _backup_recovery_drill() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as raw_directory:
        directory = Path(raw_directory)
        source_config, source_database = _write_source(
            directory, event_ids=["backup-1", "backup-2"]
        )
        original_config_text = source_config.read_text(encoding="utf-8")
        target_config = directory / "center" / "config.yml"
        target_database = directory / "center" / "frigate.db"
        migration_directory = directory / "migration"
        migrate_code, migrated = _run_migration_cli(
            _migrate_args(
                source_config,
                source_database,
                target_config,
                target_database,
                migration_directory,
            )
        )
        manifest_path = Path(str(migrated.get("manifest_path", "")))
        manifest = (
            json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest_path.is_file()
            else {}
        )
        backups = manifest.get("backups", {})
        before_hashes = manifest.get("before_sha256", {})
        backup_files = {}
        checksums_match = bool(backups) and bool(before_hashes)
        for key in ("source_config", "source_database"):
            raw_path = backups.get(key)
            backup_path = Path(raw_path) if isinstance(raw_path, str) else None
            exists = backup_path is not None and backup_path.is_file()
            backup_files[key] = backup_path.name if backup_path is not None else None
            if (
                not exists
                or backup_path is None
                or before_hashes.get(key) != _sha256(backup_path)
            ):
                checksums_match = False
        backup_manifest_ready = (
            migrate_code == 0
            and migrated.get("status") == "migrated"
            and checksums_match
            and source_config.is_file()
            and source_database.is_file()
        )

        # Simulate accidental loss of the source database and truncation of
        # the source configuration after migration.
        source_database.unlink()
        source_config.write_text("corrupted: true\n", encoding="utf-8")
        damage_simulated = (
            not source_database.exists()
            and source_config.read_text(encoding="utf-8") == "corrupted: true\n"
        )

        rollback_code, rollback = _run_migration_cli(_rollback_args(manifest_path))
        restored_events = (
            _event_ids(source_database) if source_database.is_file() else []
        )
        restored_config_exact = (
            source_config.is_file()
            and source_config.read_text(encoding="utf-8") == original_config_text
        )
        restored_paths = rollback.get("restored_paths", [])
        removed_paths = rollback.get("removed_paths", [])
        target_removed = not target_config.exists() and not target_database.exists()
        manifest_after_rollback = (
            json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest_path.is_file()
            else {}
        )

    checks = {
        "migration_created_verified_backups": backup_manifest_ready,
        "backup_checksums_match_manifest": checksums_match,
        "source_damage_simulated": damage_simulated,
        "rollback_restored_source_from_backup": (
            rollback_code == 0
            and rollback.get("status") == "rolled-back"
            and restored_config_exact
            and restored_events == ["backup-1", "backup-2"]
            and str(source_config) in restored_paths
            and str(source_database) in restored_paths
        ),
        "created_target_files_removed": (
            target_removed
            and str(target_config) in removed_paths
            and str(target_database) in removed_paths
        ),
        "rollback_manifest_recorded": (
            manifest_after_rollback.get("status") == "rolled-back"
        ),
    }
    return _drill_record(
        "backup_recovery",
        [
            "migrate a legacy source with historical events and explicit migration directory",
            "verify source config and database backups match manifest before checksums",
            "simulate loss of the source database and corruption of the source config",
            "run the documented rollback CLI to restore both files from backups",
            "verify restored source data, target cleanup, and manifest status",
        ],
        {
            "migrate_exit_code": migrate_code,
            "migrate_status": migrated.get("status"),
            "backup_files": backup_files,
            "backup_checksums_match_manifest": checksums_match,
            "manifest_backup_ready": backup_manifest_ready,
            "source_damage_simulated": damage_simulated,
            "rollback_exit_code": rollback_code,
            "rollback_status": rollback.get("status"),
            "restored_event_ids": restored_events,
            "restored_config_exact": restored_config_exact,
            "restored_path_basenames": sorted(
                Path(str(path)).name for path in restored_paths
            ),
            "removed_path_basenames": sorted(
                Path(str(path)).name for path in removed_paths
            ),
            "target_files_removed": target_removed,
            "manifest_status": manifest_after_rollback.get("status"),
        },
        checks,
    )


def _legacy_data_compatibility_drill() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as raw_directory:
        directory = Path(raw_directory)
        source_config, source_database = _write_source(
            directory, event_ids=["old-event-1", "old-event-2"]
        )
        connection = sqlite3.connect(str(source_database))
        try:
            connection.execute(
                "CREATE TABLE scale_legacy_runtime (key TEXT PRIMARY KEY, value TEXT)"
            )
            connection.execute(
                "INSERT INTO scale_legacy_runtime (key, value) VALUES ('stale', '1')"
            )
            connection.commit()
        finally:
            connection.close()
        legacy_data = _load_yaml(source_config)
        legacy_config = FrigateConfig(**legacy_data)
        original_camera_streams = legacy_data["cameras"]["front_door"]["ffmpeg"][
            "inputs"
        ]
        target_config = directory / "center" / "config.yml"
        target_database = directory / "center" / "frigate.db"
        migration_directory = directory / "migration"
        migrate_code, migrated = _run_migration_cli(
            _migrate_args(
                source_config,
                source_database,
                target_config,
                target_database,
                migration_directory,
            )
        )
        source_migrated = _load_yaml(source_config)
        target_migrated = _load_yaml(target_config) if target_config.is_file() else {}
        migrated_source_config = FrigateConfig(**source_migrated)
        migrated_target_config = FrigateConfig(**target_migrated)
        target_events = _event_ids(target_database) if target_database.is_file() else []
        target_tables = (
            _table_names(target_database) if target_database.is_file() else set()
        )
        source_events = _event_ids(source_database)
        source_tables = _table_names(source_database)

    checks = {
        "legacy_config_uses_compatible_defaults": (
            legacy_config.deployment.mode.value == "all-in-one"
            and not legacy_config.semantic_search.enabled
            and not legacy_config.sites
            and not legacy_config.edge_nodes
            and legacy_config.cameras["front_door"].site is None
            and not is_semantic_search_enabled(legacy_config)
        ),
        "migration_cli_succeeded": (
            migrate_code == 0 and migrated.get("status") == "migrated"
        ),
        "migrated_configs_validate": (
            migrated_source_config.deployment.mode.value == "edge-agent"
            and migrated_source_config.cameras["front_door"].site == "site-a"
            and migrated_target_config.deployment.mode.value == "control-plane"
            and migrated_target_config.cameras["front_door"].site == "site-a"
            and migrated_target_config.edge_nodes["edge-1"].site == "site-a"
        ),
        "legacy_camera_settings_preserved": (
            source_migrated["cameras"]["front_door"]["ffmpeg"]["inputs"]
            == original_camera_streams
            and target_migrated["cameras"]["front_door"]["ffmpeg"]["inputs"]
            == original_camera_streams
        ),
        "legacy_history_preserved": (
            target_events == ["old-event-1", "old-event-2"]
            and source_events == ["old-event-1", "old-event-2"]
        ),
        "stale_runtime_state_excluded": (
            "scale_legacy_runtime" not in target_tables
            and "scale_legacy_runtime" in source_tables
        ),
        "new_schema_migrated_with_legacy_data": (
            "event" in target_tables
            and "eventvector" in target_tables
            and "site" in target_tables
            and "edgenode" in target_tables
        ),
    }
    return _drill_record(
        "legacy_data_compatibility",
        [
            "create a legacy all-in-one config without new scale fields and historical events",
            "add stale scale runtime state to the legacy database",
            "run the documented migration CLI",
            "verify migrated source and control-plane configs validate",
            "verify original camera settings, events, and new schema coexist",
            "verify stale scale runtime state is not copied to the control plane",
        ],
        {
            "migrate_exit_code": migrate_code,
            "migrate_status": migrated.get("status"),
            "legacy_deployment_mode": legacy_config.deployment.mode.value,
            "migrated_source_mode": migrated_source_config.deployment.mode.value,
            "migrated_target_mode": migrated_target_config.deployment.mode.value,
            "migrated_event_ids": target_events,
            "source_event_ids": source_events,
            "stale_runtime_state_copied": "scale_legacy_runtime" in target_tables,
            "target_has_vector_schema": "eventvector" in target_tables,
            "legacy_camera_streams_preserved": (
                target_migrated.get("cameras", {})
                .get("front_door", {})
                .get("ffmpeg", {})
                .get("inputs")
                == original_camera_streams
            ),
        },
        checks,
    )


def _command_contract() -> dict[str, Any]:
    return {
        "migration_module": MIGRATION_MODULE,
        "migrate_subcommand": "migrate",
        "rollback_subcommand": "rollback",
        "migrate_flags": list(MIGRATE_FLAGS),
        "rollback_flags": list(ROLLBACK_FLAGS),
        "deployment_mode_env": DEPLOYMENT_MODE_ENV,
        "deployment_modes": ["all-in-one", "control-plane", "edge-agent"],
        "semantic_search_switch": SEMANTIC_SEARCH_SWITCH,
        "runtime_compatibility_env": RUNTIME_COMPATIBILITY_ENV,
        "runtime_compatibility_fallback": LEGACY_COMPATIBILITY_VALUE,
        "runtime_compatibility_default": NODE_POOL_COMPATIBILITY_VALUE,
    }


def run_drills() -> dict[str, Any]:
    """Run all operations drills and return a JSON-safe report."""
    started = time.perf_counter()
    drills = {
        "feature_switches": _feature_switch_drill(),
        "migration_rollback": _migration_rollback_drill(),
        "backup_recovery": _backup_recovery_drill(),
        "legacy_data_compatibility": _legacy_data_compatibility_drill(),
    }
    failed = [name for name, result in drills.items() if not result["passed"]]
    return {
        "report": "scale-operations-drill",
        "version": 1,
        "drills": drills,
        "command_contract": _command_contract(),
        "summary": {
            "passed": not failed,
            "drill_count": len(drills),
            "failed_drills": failed,
            "feature_switches_verified": drills["feature_switches"]["passed"],
            "rollback_drill_passed": drills["migration_rollback"]["passed"]
            and drills["backup_recovery"]["passed"],
            "legacy_data_compatible": drills["legacy_data_compatibility"]["passed"],
            "wall_seconds": round(time.perf_counter() - started, 6),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run scale feature-switch, rollback, and compatibility drills."
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Write the JSON report to this path instead of stdout.",
    )
    args = parser.parse_args(argv)
    report = run_drills()
    serialized = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(serialized + "\n", encoding="utf-8")
    else:
        print(serialized)
    return 0 if report["summary"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
