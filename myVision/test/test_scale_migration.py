"""Integration tests for single-node to cluster migration and rollback."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import io
import json
import logging
import tempfile
import unittest
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from peewee import SqliteDatabase
from peewee_migrate import Router
from ruamel.yaml import YAML

import myVision.test  # noqa: F401 - installs test labelmap fixtures
from myVision.config import FrigateConfig
from myVision.models import Event
from myVision.scale.entrypoints import ControlPlaneRuntime, EdgeAgentRuntime
from myVision.scale.migration import (
    InvalidMigrationInputError,
    MigrationConflictError,
    migrate_single_node_to_cluster,
    rollback_single_node_migration,
)
from myVision.scale.migration import main as migration_main

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "migrations"
AUTH_HEADERS = {"remote-user": "admin", "remote-role": "admin"}


def _camera_config(site: str | None = None, stream: str = "stream1") -> dict[str, Any]:
    camera: dict[str, Any] = {
        "ffmpeg": {
            "inputs": [
                {
                    "path": f"rtsp://10.0.0.10:554/{stream}",
                    "roles": ["detect", "record"],
                }
            ]
        },
        "detect": {"width": 1280, "height": 720, "fps": 5},
        "record": {"enabled": True},
    }
    if site is not None:
        camera["site"] = site
    return camera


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


def _create_database(path: Path, event_ids: list[str], camera: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    logging.getLogger("peewee_migrate").handlers.clear()
    database = SqliteDatabase(str(path))
    try:
        Router(database, migrate_dir=str(MIGRATIONS_DIR)).run()
        database.bind([Event])
        now = datetime.datetime(2026, 1, 1, 12, 0, 0).timestamp()
        for index, event_id in enumerate(event_ids):
            Event.create(
                id=event_id,
                label="person",
                camera=camera,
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


def _person_detector(
    _camera_id: str, _data: bytes, _frame_id: int
) -> list[dict[str, Any]]:
    return [{"label": "person", "confidence": 0.9}]


class TestSingleNodeToClusterMigration(unittest.TestCase):
    def _write_source(
        self,
        directory: Path,
        *,
        event_ids: list[str] | None = None,
        include_site: bool = False,
        camera_site: str | None = None,
    ) -> tuple[Path, Path]:
        source_config = directory / "source" / "config.yml"
        source_database = directory / "source" / "frigate.db"
        data: dict[str, Any] = {
            "mqtt": {"enabled": False},
            "deployment": {
                "mode": "all-in-one",
                "media_access": {
                    "mode": "direct-signed",
                    "signing_key": "source-signing-secret",
                    "grant_ttl_seconds": 300,
                },
            },
            "cameras": {
                "front_door": _camera_config(site=camera_site),
            },
            "database": {"path": str(source_database)},
            "auth": {"enabled": False},
        }
        if include_site:
            data["sites"] = {"site-a": {"name": "Site A"}}
        _write_yaml(source_config, data)
        _create_database(source_database, event_ids or [], "front_door")
        return source_config, source_database

    def test_migrates_config_and_history_and_edge_runtime_continues(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            source_config, source_database = self._write_source(
                directory, event_ids=["history-1", "history-2"]
            )
            target_config = directory / "control" / "config.yml"
            target_database = directory / "control" / "frigate.db"

            result = migrate_single_node_to_cluster(
                source_config,
                source_database,
                target_config,
                target_database,
                node_id="edge-1",
                site_id="site-a",
                control_plane_url="ws://control-plane:5001/edge/connect",
                capabilities=["gpu"],
            )

            self.assertTrue(result.manifest_path.is_file())
            manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "migrated")
            self.assertEqual(result.metadata_stats["event"]["inserted_rows"], 2)
            self.assertEqual(result.metadata_stats["event"]["skipped_rows"], 0)
            self.assertIn(
                "gpu", _load_yaml(target_config)["edge_nodes"]["edge-1"]["capabilities"]
            )

            source_data = _load_yaml(source_config)
            self.assertEqual(source_data["deployment"]["mode"], "edge-agent")
            self.assertEqual(source_data["deployment"]["node_id"], "edge-1")
            self.assertEqual(
                source_data["deployment"]["control_plane_url"],
                "ws://control-plane:5001/edge/connect",
            )
            self.assertEqual(
                source_data["deployment"]["media_access"]["signing_key"],
                "source-signing-secret",
            )
            self.assertIn("site-a", source_data["sites"])
            source_app_config = FrigateConfig(**source_data)
            self.assertEqual(source_app_config.cameras["front_door"].site, "site-a")

            target_data = _load_yaml(target_config)
            self.assertEqual(target_data["deployment"]["mode"], "control-plane")
            self.assertNotIn("node_id", target_data["deployment"])
            self.assertNotIn("control_plane_url", target_data["deployment"])
            self.assertIn("site-a", target_data["sites"])
            self.assertEqual(target_data["edge_nodes"]["edge-1"]["site"], "site-a")
            self.assertIn("front_door", target_data["cameras"])
            target_app_config = FrigateConfig(**target_data)
            self.assertEqual(target_app_config.deployment.mode.value, "control-plane")
            self.assertEqual(target_app_config.edge_nodes["edge-1"].site, "site-a")

            runtime = ControlPlaneRuntime(
                target_app_config,
                database_path=target_database,
            )
            try:
                app = runtime.build_app()
                with TestClient(app) as client:
                    response = client.get("/events?limit=10", headers=AUTH_HEADERS)
                    self.assertEqual(response.status_code, 200)
                    events = response.json()
                    self.assertEqual(
                        sorted(event["id"] for event in events),
                        ["history-1", "history-2"],
                    )
                    config_response = client.get("/config", headers=AUTH_HEADERS)
                    self.assertEqual(config_response.status_code, 200)
                    self.assertIn("front_door", config_response.json()["cameras"])
            finally:
                runtime.close()

            edge_runtime = EdgeAgentRuntime(
                source_app_config,
                root_dir=directory / "edge-runtime",
                node_id="edge-1",
                site_id="site-a",
                detector=_person_detector,
            )

            async def exercise_edge() -> None:
                agent = edge_runtime.start()
                try:
                    self.assertTrue(agent.started)
                    frame = agent.process_frame(
                        "front_door",
                        b"frame-data",
                        timestamp=100.0,
                        duration=0.5,
                        frame_id=1,
                    )
                    self.assertIsNotNone(frame.event_id)
                    self.assertEqual(len(agent.list_local_events()), 1)
                    self.assertEqual(
                        agent.desired_state_applier.status().convergence_state.value,
                        "converged",
                    )
                finally:
                    await edge_runtime.stop()

            asyncio.run(exercise_edge())

    def test_rollback_restores_source_and_removes_created_target(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            source_config, source_database = self._write_source(
                directory,
                event_ids=["history-1", "history-2"],
                include_site=True,
                camera_site="site-a",
            )
            original_config_text = source_config.read_text(encoding="utf-8")
            original_events = _event_ids(source_database)
            target_config = directory / "control" / "config.yml"
            target_database = directory / "control" / "frigate.db"

            result = migrate_single_node_to_cluster(
                source_config,
                source_database,
                target_config,
                target_database,
                node_id="edge-1",
                site_id="site-a",
                control_plane_url="wss://control-plane.example.com/edge/connect",
            )
            self.assertTrue(target_config.is_file())
            self.assertTrue(target_database.is_file())
            self.assertEqual(_event_ids(target_database), original_events)

            rollback = rollback_single_node_migration(result.manifest_path)
            self.assertFalse(rollback.already_rolled_back)
            self.assertIn(str(source_config), rollback.restored_paths)
            self.assertIn(str(target_config), rollback.removed_paths)
            self.assertFalse(target_config.exists())
            self.assertFalse(target_database.exists())
            self.assertEqual(
                source_config.read_text(encoding="utf-8"), original_config_text
            )
            self.assertEqual(_event_ids(source_database), original_events)
            manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "rolled-back")

            repeated = rollback_single_node_migration(result.manifest_path)
            self.assertTrue(repeated.already_rolled_back)
            self.assertEqual(repeated.restored_paths, ())
            self.assertEqual(
                source_config.read_text(encoding="utf-8"), original_config_text
            )
            self.assertEqual(_event_ids(source_database), original_events)

    def test_merges_existing_control_plane_and_rollback_restores_it(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            source_config, source_database = self._write_source(
                directory,
                event_ids=["history-1", "history-2"],
                include_site=True,
                camera_site="site-a",
            )
            target_config = directory / "control" / "config.yml"
            target_database = directory / "control" / "frigate.db"
            _write_yaml(
                target_config,
                {
                    "mqtt": {"enabled": False},
                    "deployment": {
                        "mode": "control-plane",
                        "media_access": {
                            "mode": "direct-signed",
                            "signing_key": "target-signing-secret",
                            "grant_ttl_seconds": 300,
                        },
                    },
                    "sites": {
                        "site-a": {"name": "Site A"},
                        "site-b": {"name": "Site B"},
                    },
                    "edge_nodes": {
                        "edge-existing": {"site": "site-b", "capabilities": ["npu"]}
                    },
                    "cameras": {
                        "back_door": _camera_config(site="site-b", stream="stream2")
                    },
                    "database": {"path": str(target_database)},
                    "auth": {"enabled": False},
                },
            )
            _create_database(target_database, ["target-event"], "back_door")
            original_target_text = target_config.read_text(encoding="utf-8")
            original_source_text = source_config.read_text(encoding="utf-8")

            result = migrate_single_node_to_cluster(
                source_config,
                source_database,
                target_config,
                target_database,
                node_id="edge-1",
                site_id="site-a",
                control_plane_url="ws://control-plane:5001/edge/connect",
                capabilities=["gpu"],
            )

            self.assertEqual(result.metadata_stats["event"]["source_rows"], 2)
            self.assertEqual(result.metadata_stats["event"]["inserted_rows"], 2)
            self.assertEqual(
                _event_ids(target_database), ["history-1", "history-2", "target-event"]
            )
            target_data = _load_yaml(target_config)
            self.assertEqual(
                target_data["deployment"]["media_access"]["signing_key"],
                "target-signing-secret",
            )
            self.assertEqual(
                _load_yaml(source_config)["deployment"]["media_access"]["signing_key"],
                "target-signing-secret",
            )
            self.assertIn("back_door", target_data["cameras"])
            self.assertIn("front_door", target_data["cameras"])
            self.assertIn("edge-existing", target_data["edge_nodes"])
            self.assertIn("edge-1", target_data["edge_nodes"])
            self.assertIn("site-b", target_data["sites"])

            runtime = ControlPlaneRuntime(
                FrigateConfig(**target_data), database_path=target_database
            )
            try:
                with TestClient(runtime.build_app()) as client:
                    response = client.get("/events?limit=10", headers=AUTH_HEADERS)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        sorted(event["id"] for event in response.json()),
                        ["history-1", "history-2", "target-event"],
                    )
                    filtered = client.get(
                        "/events?camera=back_door&limit=10", headers=AUTH_HEADERS
                    )
                    self.assertEqual(filtered.status_code, 200)
                    self.assertEqual(
                        [event["id"] for event in filtered.json()],
                        ["target-event"],
                    )
            finally:
                runtime.close()

            rollback = rollback_single_node_migration(result.manifest_path)
            self.assertFalse(rollback.already_rolled_back)
            self.assertEqual(
                target_config.read_text(encoding="utf-8"), original_target_text
            )
            self.assertEqual(
                source_config.read_text(encoding="utf-8"), original_source_text
            )
            self.assertEqual(_event_ids(target_database), ["target-event"])
            self.assertEqual(_event_ids(source_database), ["history-1", "history-2"])

    def test_cli_migrate_and_rollback_output_json(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            source_config, source_database = self._write_source(
                directory,
                event_ids=["history-1"],
                include_site=True,
                camera_site="site-a",
            )
            target_config = directory / "control" / "config.yml"
            target_database = directory / "control" / "frigate.db"
            output = io.StringIO()
            error = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                code = migration_main(
                    [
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
                        "ws://control-plane:5001/edge/connect",
                        "--capability",
                        "gpu",
                    ]
                )
            self.assertEqual(code, 0, error.getvalue())
            payload = json.loads(output.getvalue())
            self.assertEqual(payload["status"], "migrated")
            manifest_path = payload["manifest_path"]
            self.assertEqual(payload["node_id"], "edge-1")
            self.assertTrue(Path(manifest_path).is_file())

            output = io.StringIO()
            error = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                code = migration_main(["rollback", "--manifest", manifest_path])
            self.assertEqual(code, 0, error.getvalue())
            rollback_payload = json.loads(output.getvalue())
            self.assertEqual(rollback_payload["status"], "rolled-back")
            self.assertFalse(rollback_payload["already_rolled_back"])
            self.assertFalse(target_config.exists())

    def test_conflicting_camera_site_is_rejected_without_changes(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            source_config, source_database = self._write_source(
                directory,
                event_ids=["history-1"],
                include_site=True,
                camera_site="site-b",
            )
            original_text = source_config.read_text(encoding="utf-8")
            target_config = directory / "control" / "config.yml"
            target_database = directory / "control" / "frigate.db"
            with self.assertRaises(MigrationConflictError):
                migrate_single_node_to_cluster(
                    source_config,
                    source_database,
                    target_config,
                    target_database,
                    node_id="edge-1",
                    site_id="site-a",
                    control_plane_url="ws://control-plane:5001/edge/connect",
                )
            self.assertEqual(source_config.read_text(encoding="utf-8"), original_text)
            self.assertFalse(target_config.exists())
            self.assertFalse(target_database.exists())

    def test_conflicting_existing_control_plane_camera_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            source_config, source_database = self._write_source(
                directory,
                include_site=True,
                camera_site="site-a",
            )
            target_config = directory / "control" / "config.yml"
            target_database = directory / "control" / "frigate.db"
            _write_yaml(
                target_config,
                {
                    "deployment": {"mode": "control-plane"},
                    "sites": {"site-a": {"name": "Site A"}},
                    "cameras": {
                        "front_door": _camera_config(site="site-a", stream="different")
                    },
                    "database": {"path": str(target_database)},
                },
            )
            original_target_text = target_config.read_text(encoding="utf-8")
            with self.assertRaises(MigrationConflictError):
                migrate_single_node_to_cluster(
                    source_config,
                    source_database,
                    target_config,
                    target_database,
                    node_id="edge-1",
                    site_id="site-a",
                    control_plane_url="ws://control-plane:5001/edge/connect",
                )
            self.assertEqual(
                target_config.read_text(encoding="utf-8"), original_target_text
            )
            self.assertFalse(target_database.exists())

    def test_rejects_source_that_is_not_all_in_one(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            source_config, source_database = self._write_source(directory)
            data = _load_yaml(source_config)
            data["deployment"]["mode"] = "edge-agent"
            _write_yaml(source_config, data)
            with self.assertRaises(InvalidMigrationInputError):
                migrate_single_node_to_cluster(
                    source_config,
                    source_database,
                    directory / "control" / "config.yml",
                    directory / "control" / "frigate.db",
                    node_id="edge-1",
                    site_id="site-a",
                    control_plane_url="ws://control-plane:5001/edge/connect",
                )


if __name__ == "__main__":
    unittest.main()
