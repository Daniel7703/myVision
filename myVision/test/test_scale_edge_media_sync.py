"""Tests for edge-side local media maintenance."""

from __future__ import annotations

import tempfile
import threading
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from myVision.scale.edge_agent import EdgeAgent
from myVision.scale.edge_media_sync import (
    EdgeMediaMaintenance,
    EdgeMediaMaintenanceBusyError,
)


def _desired_state(
    node_id: str = "edge-a",
    version: int = 1,
    cameras: list[str] | None = None,
) -> dict[str, Any]:
    camera_ids = ["front_door"] if cameras is None else cameras
    return {
        "node_id": node_id,
        "site_id": "site-a",
        "desired_version": version,
        "config_version": version,
        "etag": f"etag-{version}",
        "node": {"version": "2.1.0"},
        "cameras": [
            {
                "camera_id": camera_id,
                "site_id": "site-a",
                "config": {"name": camera_id},
                "policies": {},
            }
            for camera_id in camera_ids
        ],
        "camera_allocations": [
            {"camera_id": camera_id, "site_id": "site-a", "policies": {}}
            for camera_id in camera_ids
        ],
    }


class _Clock:
    def __init__(self, value: float = 100.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def _person_detector(
    _camera_id: str, _data: bytes, _frame_id: int
) -> list[dict[str, Any]]:
    return [{"label": "person", "confidence": 0.9}]


class TestEdgeMediaMaintenance(unittest.TestCase):
    def _make_agent(self, root: Path) -> EdgeAgent:
        clock = _Clock(100.0)
        agent = EdgeAgent(
            "edge-a",
            "site-a",
            root,
            detector=_person_detector,
            clock=clock,
            segment_seconds=1.0,
            snapshot_ttl=50.0,
        )
        agent.start()
        self.addCleanup(agent.close)
        self.assertIsNotNone(
            agent.apply_desired_state(_desired_state()).applied_version
        )
        agent.process_frame(
            "front_door", b"frame-1", timestamp=100.0, duration=0.5, frame_id=1
        )
        agent.process_frame(
            "front_door", b"frame-2", timestamp=101.0, duration=0.5, frame_id=2
        )
        agent.seal_recordings()
        return agent

    def _maintenance(self, agent: EdgeAgent) -> EdgeMediaMaintenance:
        return EdgeMediaMaintenance(
            node_id=agent.node_id,
            recordings=agent.recording_writer,
            snapshots=agent.snapshots,
            state_store=agent.state_store,
            outbox=agent.outbox,
            clock=agent._clock,
        )

    def test_reset_all_clears_media_state_and_outbox_but_preserves_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agent = self._make_agent(root)
            maintenance = self._maintenance(agent)
            input_video = root / "input.mp4"
            input_video.write_bytes(b"source-video")
            agent.state_store.put_state("custom", "keep", {"ok": True})
            self.assertEqual(len(agent.list_local_events()), 2)
            self.assertEqual(len(agent.snapshots.list_snapshots()), 2)
            self.assertEqual(len(agent.recording_writer.index.list_segments()), 2)
            self.assertTrue(agent.outbox.next_batch(limit=100))

            report = maintenance.run(reset=True, media_types=["all"])

            self.assertTrue(report["reset"])
            self.assertEqual(
                set(report["results"]),
                set(
                    (
                        "event_snapshots",
                        "event_thumbnails",
                        "review_thumbnails",
                        "previews",
                        "exports",
                        "recordings",
                        "events",
                        "face_attempts",
                    )
                ),
            )
            for media_type in (
                "event_thumbnails",
                "review_thumbnails",
                "previews",
                "exports",
                "face_attempts",
            ):
                item = report["results"][media_type]
                self.assertFalse(item["supported"])
                self.assertEqual(item["files_deleted"], 0)
                self.assertIsNone(item["error"])
            self.assertGreaterEqual(report["results"]["recordings"]["files_deleted"], 2)
            self.assertGreaterEqual(
                report["results"]["event_snapshots"]["files_deleted"], 2
            )
            self.assertGreaterEqual(report["results"]["events"]["records_deleted"], 2)
            self.assertGreater(report["totals"]["bytes_reclaimed"], 0)

            self.assertEqual(agent.list_local_events(), [])
            self.assertEqual(agent.snapshots.list_snapshots(), ())
            self.assertEqual(agent.recording_writer.index.list_segments(), ())
            self.assertEqual(agent.outbox.next_batch(limit=100), ())
            self.assertEqual(agent.state_store.list_state("outbox_enqueued"), ())
            self.assertEqual(input_video.read_bytes(), b"source-video")
            self.assertEqual(
                agent.state_store.get_state("custom", "keep"), {"ok": True}
            )

            frame = agent.process_frame(
                "front_door", b"frame-3", timestamp=102.0, duration=0.5, frame_id=3
            )
            self.assertIsNotNone(frame.event_id)
            self.assertEqual(len(agent.list_local_events()), 1)
            self.assertEqual(len(agent.snapshots.list_snapshots()), 1)
            self.assertEqual(len(agent.recording_writer.index.list_segments()), 1)

    def test_reset_event_snapshots_keeps_events_and_recordings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._make_agent(Path(directory))
            maintenance = self._maintenance(agent)

            report = maintenance.run(reset=True, media_types=["event_snapshots"])

            self.assertTrue(report["results"]["event_snapshots"]["supported"])
            self.assertGreaterEqual(
                report["results"]["event_snapshots"]["files_deleted"], 2
            )
            self.assertEqual(agent.snapshots.list_snapshots(), ())
            self.assertEqual(len(agent.list_local_events()), 2)
            self.assertEqual(len(agent.recording_writer.index.list_segments()), 2)
            kinds = {record.kind for record in agent.outbox.next_batch(limit=100)}
            self.assertNotIn("snapshot_index", kinds)
            self.assertIn("event", kinds)
            self.assertIn("recording_index", kinds)

    def test_reset_events_clears_events_and_snapshots_keeps_recordings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._make_agent(Path(directory))
            maintenance = self._maintenance(agent)

            report = maintenance.run(reset=True, media_types=["events"])

            self.assertGreaterEqual(report["results"]["events"]["files_deleted"], 2)
            self.assertEqual(agent.list_local_events(), [])
            self.assertEqual(agent.snapshots.list_snapshots(), ())
            self.assertEqual(len(agent.recording_writer.index.list_segments()), 2)
            kinds = {record.kind for record in agent.outbox.next_batch(limit=100)}
            self.assertEqual(kinds, {"recording_index"})

    def test_normal_sync_removes_orphans_and_respects_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agent = self._make_agent(root)
            maintenance = self._maintenance(agent)
            recording_orphan = agent.recording_writer.root_dir / "orphan.mp4"
            recording_orphan.write_bytes(b"orphan-recording")
            snapshot_orphan = agent.snapshots.root_dir / "orphan.jpg"
            snapshot_orphan.write_bytes(b"orphan-snapshot")
            active_part = agent.snapshots.root_dir / "active.jpg.part"
            active_part.write_bytes(b"active")

            dry_report = maintenance.run(
                reset=False,
                media_types=["recordings", "event_snapshots"],
                dry_run=True,
            )
            self.assertEqual(dry_report["results"]["recordings"]["orphans_found"], 1)
            self.assertEqual(
                dry_report["results"]["event_snapshots"]["orphans_found"], 1
            )
            self.assertEqual(dry_report["results"]["recordings"]["orphans_deleted"], 0)
            self.assertTrue(recording_orphan.exists())
            self.assertTrue(snapshot_orphan.exists())

            report = maintenance.run(
                reset=False,
                media_types=["recordings", "event_snapshots"],
                dry_run=False,
            )
            self.assertEqual(report["results"]["recordings"]["orphans_deleted"], 1)
            self.assertEqual(report["results"]["event_snapshots"]["orphans_deleted"], 1)
            self.assertFalse(recording_orphan.exists())
            self.assertFalse(snapshot_orphan.exists())
            self.assertTrue(active_part.exists())

    def test_normal_sync_aborts_over_threshold_unless_forced(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._make_agent(Path(directory))
            maintenance = self._maintenance(agent)
            orphans = [
                agent.snapshots.root_dir / f"orphan-{index}.jpg" for index in range(3)
            ]
            for orphan in orphans:
                orphan.write_bytes(b"orphan")

            aborted = maintenance.run(
                reset=False,
                media_types=["event_snapshots"],
                dry_run=False,
                force=False,
            )
            self.assertTrue(aborted["results"]["event_snapshots"]["aborted"])
            self.assertEqual(
                aborted["results"]["event_snapshots"]["orphans_deleted"], 0
            )
            for orphan in orphans:
                self.assertTrue(orphan.exists())

            forced = maintenance.run(
                reset=False,
                media_types=["event_snapshots"],
                dry_run=False,
                force=True,
            )
            self.assertFalse(forced["results"]["event_snapshots"]["aborted"])
            self.assertEqual(forced["results"]["event_snapshots"]["orphans_deleted"], 3)
            for orphan in orphans:
                self.assertFalse(orphan.exists())

    def test_unsupported_types_are_marked_and_do_not_fail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._make_agent(Path(directory))
            maintenance = self._maintenance(agent)

            report = maintenance.run(reset=True, media_types=["exports", "previews"])

            for media_type in ("exports", "previews"):
                item = report["results"][media_type]
                self.assertFalse(item["supported"])
                self.assertEqual(item["files_deleted"], 0)
                self.assertEqual(item["records_deleted"], 0)
                self.assertIsNone(item["error"])
            self.assertEqual(len(agent.list_local_events()), 2)

    def test_partial_failure_isolated_and_error_sanitized(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._make_agent(Path(directory))
            maintenance = self._maintenance(agent)
            with mock.patch.object(
                maintenance,
                "_reset_event_snapshots",
                side_effect=RuntimeError(
                    "failed deleting /tmp/secret/path/file.jpg https://example.com/signed?token=x"
                ),
            ):
                report = maintenance.run(
                    reset=True, media_types=["recordings", "event_snapshots"]
                )

            self.assertGreaterEqual(report["results"]["recordings"]["files_deleted"], 2)
            failed = report["results"]["event_snapshots"]
            self.assertEqual(failed["skipped"], 1)
            self.assertIsNotNone(failed["error"])
            self.assertNotIn("/tmp/secret", failed["error"])
            self.assertNotIn("https://", failed["error"])
            self.assertIn("<path>", failed["error"])

    def test_command_is_idempotent_and_busy_commands_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._make_agent(Path(directory))
            maintenance = self._maintenance(agent)
            command = types.SimpleNamespace(
                command_id="cmd-1",
                payload={
                    "reset": True,
                    "media_types": ["event_snapshots"],
                    "dry_run": False,
                    "force": False,
                    "verbose": False,
                },
            )

            first = maintenance.handle_command(command)
            self.assertEqual(first["command_id"], "cmd-1")
            self.assertGreaterEqual(
                first["results"]["event_snapshots"]["files_deleted"], 2
            )
            # A new snapshot created after the first run must survive a replay.
            new_snapshot = agent.snapshots.save_snapshot(
                "front_door", b"after-reset", snapshot_id="snap-after"
            )
            replay = maintenance.handle_command(command)
            self.assertEqual(replay, first)
            self.assertIsNotNone(agent.snapshots.get(new_snapshot.snapshot_id))

            reopened = self._maintenance(agent)
            persisted = reopened.handle_command(command)
            self.assertEqual(persisted, first)
            self.assertIsNotNone(agent.snapshots.get(new_snapshot.snapshot_id))

            started = threading.Event()
            release = threading.Event()
            original_run = maintenance.run

            def blocking_run(**kwargs: Any) -> dict[str, Any]:
                started.set()
                self.assertTrue(release.wait(timeout=5))
                return original_run(**kwargs)

            with mock.patch.object(maintenance, "run", side_effect=blocking_run):
                thread = threading.Thread(
                    target=maintenance.handle_command,
                    args=(
                        types.SimpleNamespace(
                            command_id="cmd-2",
                            payload={"reset": True, "media_types": ["events"]},
                        ),
                    ),
                )
                thread.start()
                self.assertTrue(started.wait(timeout=5))
                with self.assertRaises(EdgeMediaMaintenanceBusyError):
                    maintenance.handle_command(
                        types.SimpleNamespace(
                            command_id="cmd-3",
                            payload={"reset": True, "media_types": ["events"]},
                        )
                    )
                release.set()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
