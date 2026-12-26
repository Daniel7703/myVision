"""Tests for the edge autonomous agent local pipeline and persistence."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from myVision.scale.edge_agent import (
    EdgeAgent,
    EdgeAgentClosedError,
    EdgeAgentError,
    EdgeAgentNotStartedError,
    InvalidEdgeAgentError,
)
from myVision.scale.outbox import OutboxOverflowPolicy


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


def _get(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


class _Clock:
    def __init__(self, value: float = 100.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def _person_detector(
    _camera_id: str, _data: bytes, _frame_id: int
) -> list[dict[str, Any]]:
    return [{"label": "person", "confidence": 0.9}]


class TestEdgeAgentOffline(unittest.TestCase):
    def test_local_pipeline_media_outbox_and_restart_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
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
            with self.assertRaises(EdgeAgentNotStartedError):
                agent.process_frame("front_door", b"frame")
            agent.start()
            self.addCleanup(agent.close)
            self.assertTrue(agent.started)
            assert agent.media_base_url is not None
            self.assertIsNotNone(
                agent.apply_desired_state(_desired_state()).applied_version
            )
            self.assertEqual(agent.reconciler.running_cameras, ("front_door",))

            first = agent.process_frame(
                "front_door", b"frame-1", timestamp=100.0, duration=0.5, frame_id=1
            )
            self.assertIsNotNone(first.event_id)
            self.assertIsNotNone(first.snapshot_id)
            self.assertEqual(first.detections[0]["label"], "person")
            self.assertEqual(first.sealed_segment_ids, ())

            second = agent.process_frame(
                "front_door", b"frame-2", timestamp=101.0, duration=0.5, frame_id=2
            )
            self.assertEqual(second.sealed_segment_ids, (first.recording_segment_id,))
            sealed = agent.seal_recordings()
            self.assertEqual(len(sealed), 1)
            self.assertEqual(sealed[0].segment_id, second.recording_segment_id)

            events = agent.list_local_events()
            self.assertEqual(len(events), 2)
            self.assertEqual(
                agent.list_local_events(camera_id="front_door")[0]["event_id"],
                events[0]["event_id"],
            )
            self.assertEqual(agent.list_local_events(camera_id="garage"), [])
            self.assertEqual(len(agent.list_local_events(limit=1)), 1)
            self.assertEqual(
                agent.get_local_event(first.event_id)["event_id"],
                first.event_id,  # type: ignore[index]
            )
            self.assertIsNone(agent.get_local_event("missing"))

            pending = agent.outbox.next_batch(limit=100)
            self.assertEqual(
                {record.kind for record in pending},
                {"event", "snapshot_index", "recording_index"},
            )
            by_kind: dict[str, list[str]] = {}
            for record in pending:
                by_kind.setdefault(record.kind, []).append(record.idempotency_key)
            self.assertEqual(
                sorted(by_kind["event"]),
                sorted(f"event:{event['event_id']}" for event in events),
            )
            self.assertEqual(
                sorted(by_kind["snapshot_index"]),
                sorted(f"snapshot_index:{event['snapshot_id']}" for event in events),
            )
            self.assertEqual(len(by_kind["recording_index"]), 2)

            status, snapshot_bytes = _get(
                agent.media_base_url
                + "/media/snapshots/"
                + urllib.parse.quote(str(first.snapshot_id), safe="")
            )
            self.assertEqual(status, 200)
            self.assertEqual(snapshot_bytes, b"frame-1")
            status, recording_bytes = _get(
                agent.media_base_url
                + "/media/recordings/"
                + urllib.parse.quote(first.recording_segment_id or "", safe="")
            )
            self.assertEqual(status, 200)
            self.assertEqual(recording_bytes, b"frame-1")

            summary = agent.status_summary()
            self.assertFalse(summary["online"])
            self.assertEqual(summary["connection_state"], "offline")
            self.assertEqual(summary["local_events"]["count"], 2)
            self.assertEqual(summary["recordings"]["sealed"], 2)
            self.assertEqual(summary["outbox"]["pending_count"], 6)
            self.assertEqual(agent.state_store.get_state("status", "summary"), summary)

            sealed_index_count = len(agent.recording_writer.index.list_segments())
            agent.close()
            self.assertTrue(agent.closed)
            with self.assertRaises(EdgeAgentClosedError):
                agent.process_frame("front_door", b"frame")

            reopened = EdgeAgent(
                "edge-a",
                "site-a",
                root,
                clock=clock,
                segment_seconds=1.0,
                snapshot_ttl=50.0,
            )
            reopened.start()
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.reconciler.running_cameras, ("front_door",))
            self.assertEqual(len(reopened.list_local_events()), 2)
            self.assertEqual(
                len(reopened.recording_writer.index.list_segments()), sealed_index_count
            )
            self.assertEqual(reopened.outbox.metrics().to_dict()["pending_count"], 6)
            result = reopened.apply_desired_state(_desired_state(version=2, cameras=[]))
            self.assertTrue(result.applied)
            self.assertEqual(reopened.reconciler.running_cameras, ())

    def test_backpressure_drop_expiry_validation_and_camera_removal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            clock = _Clock(200.0)
            agent = EdgeAgent(
                "edge-a",
                "site-a",
                Path(directory) / "backpressure",
                detector=_person_detector,
                clock=clock,
                snapshot_ttl=5.0,
                outbox_max_records=1,
                outbox_overflow_policy=OutboxOverflowPolicy.BACKPRESSURE,
            )
            agent.start()
            self.addCleanup(agent.close)
            agent.apply_desired_state(_desired_state())
            result = agent.process_frame(
                "front_door", b"frame-a", timestamp=200.0, frame_id=1
            )
            self.assertIsNotNone(result.event_id)
            self.assertEqual(len(agent.list_local_events()), 1)
            self.assertEqual(agent.outbox.metrics().pending_count, 1)
            metrics = agent.outbox.metrics().to_dict()
            self.assertGreaterEqual(metrics["failure_total"], 1)
            self.assertGreaterEqual(metrics["backpressure_total"], 1)
            summary = agent.status_summary(persist=False)
            self.assertTrue(summary["degraded"])
            self.assertIn("event_outbox_backpressure", summary["degraded_reasons"])
            self.assertTrue(summary["backpressure"]["active"])
            self.assertEqual(summary["backpressure"]["state"], "backpressure")
            self.assertGreaterEqual(summary["drop_counters"]["outbox_backpressure"], 1)

            clock.value = 210.0
            location = agent.media_location(
                "snapshot", str(result.snapshot_id), subject="viewer"
            )
            self.assertFalse(location.available)
            self.assertEqual(location.unavailable_reason, "expired")

            explicit = agent.process_frame(
                "front_door",
                b"frame-b",
                timestamp=211.0,
                frame_id=2,
                objects=[{"label": "car"}],
                event_id="evt-explicit",
            )
            self.assertEqual(explicit.event_id, "evt-explicit")
            self.assertEqual(explicit.detections[0]["label"], "car")

            removed = agent.apply_desired_state(_desired_state(version=2, cameras=[]))
            self.assertTrue(removed.applied)
            self.assertEqual(agent.runtime.cameras, ())
            self.assertEqual(agent.reconciler.running_cameras, ())
            with self.assertRaises(EdgeAgentError):
                agent.process_frame("front_door", b"frame-c")

            drop_agent = EdgeAgent(
                "edge-drop",
                "site-a",
                Path(directory) / "drop",
                detector=_person_detector,
                clock=clock,
                outbox_max_records=1,
                outbox_overflow_policy=OutboxOverflowPolicy.DROP_LOWEST_PRIORITY,
            )
            drop_agent.start()
            self.addCleanup(drop_agent.close)
            drop_agent.apply_desired_state(_desired_state(node_id="edge-drop"))
            dropped = drop_agent.process_frame(
                "front_door", b"frame-drop", timestamp=220.0, frame_id=1
            )
            self.assertIsNotNone(dropped.event_id)
            self.assertGreaterEqual(drop_agent.outbox.metrics().dropped_total, 1)
            self.assertEqual(drop_agent.outbox.metrics().pending_count, 1)

            with self.assertRaises(InvalidEdgeAgentError):
                EdgeAgent("", "site-a", Path(directory) / "bad")
            with self.assertRaises(InvalidEdgeAgentError):
                EdgeAgent(
                    "edge-b", "site-a", Path(directory) / "bad", segment_seconds=0
                )
            with self.assertRaises(InvalidEdgeAgentError):
                EdgeAgent("edge-b", "site-a", Path(directory) / "bad", batch_size=0)
            self.assertIsNone(agent.client)
            self.assertIsNotNone(json.dumps(agent.status_summary(persist=False)))


class TestEdgeAgentCommandIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_media_sync_command_resets_and_replays_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            clock = _Clock(100.0)
            agent = EdgeAgent(
                "edge-a",
                "site-a",
                Path(directory),
                detector=_person_detector,
                clock=clock,
                start_media_server=False,
                heartbeat_interval=0.03,
                reconnect_initial_delay=0.02,
                reconnect_max_delay=0.05,
                connect_timeout=1.0,
            )
            agent.start()
            agent.apply_desired_state(_desired_state())
            first_frame = agent.process_frame(
                "front_door", b"frame-before", timestamp=100.0, frame_id=1
            )
            self.assertIsNotNone(first_frame.event_id)
            self.assertEqual(len(agent.list_local_events()), 1)
            self.assertEqual(len(agent.snapshots.list_snapshots()), 1)
            self.assertEqual(len(agent.recording_writer.index.list_segments()), 1)

            results: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            send_duplicate = asyncio.Event()
            send_unsupported = asyncio.Event()
            heartbeat_event = asyncio.Event()
            ingest_after_reset = asyncio.Event()
            reset_completed = False

            async def server_handler(websocket: Any) -> None:
                try:
                    await websocket.recv()
                    await websocket.send(
                        json.dumps(
                            {
                                "type": "registered",
                                "node_id": "edge-a",
                                "session_id": "session-1",
                            }
                        )
                    )
                    await websocket.send(
                        json.dumps(
                            {
                                "type": "desired_state",
                                "desired_state": _desired_state(),
                            }
                        )
                    )
                    await websocket.send(
                        json.dumps(
                            {
                                "type": "command",
                                "command_id": "cmd-reset",
                                "name": "media_sync",
                                "payload": {
                                    "job_id": "job-1",
                                    "reset": True,
                                    "media_types": ["all"],
                                    "dry_run": False,
                                    "force": False,
                                    "verbose": False,
                                },
                                "issued_at": 100.0,
                            }
                        )
                    )

                    async def send_followups() -> None:
                        await send_duplicate.wait()
                        await websocket.send(
                            json.dumps(
                                {
                                    "type": "command",
                                    "command_id": "cmd-reset",
                                    "name": "media_sync",
                                    "payload": {
                                        "job_id": "job-1",
                                        "reset": True,
                                        "media_types": ["all"],
                                        "dry_run": False,
                                        "force": False,
                                        "verbose": False,
                                    },
                                    "issued_at": 100.0,
                                }
                            )
                        )
                        await send_unsupported.wait()
                        await websocket.send(
                            json.dumps(
                                {
                                    "type": "command",
                                    "command_id": "cmd-bad",
                                    "name": "unknown_command",
                                    "payload": {},
                                    "issued_at": 100.0,
                                }
                            )
                        )

                    followups = asyncio.create_task(send_followups())
                    try:
                        while True:
                            raw = await websocket.recv()
                            message = json.loads(raw)
                            message_type = message.get("type")
                            if message_type == "ingest_batch":
                                if reset_completed:
                                    ingest_after_reset.set()
                                await websocket.send(
                                    json.dumps(
                                        {
                                            "type": "ingest_ack",
                                            "node_id": "edge-a",
                                            "batch_id": message.get("batch_id"),
                                            "acknowledged": True,
                                        }
                                    )
                                )
                            elif message_type == "heartbeat":
                                heartbeat_event.set()
                            elif message_type == "command_result":
                                await results.put(message)
                    finally:
                        followups.cancel()
                except ConnectionClosed:
                    return

            async with serve(server_handler, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                await agent.connect(
                    control_plane_url=f"ws://127.0.0.1:{port}/edge/connect"
                )
                try:
                    first = await asyncio.wait_for(results.get(), timeout=3.0)
                    self.assertEqual(first["type"], "command_result")
                    self.assertEqual(first["command_id"], "cmd-reset")
                    self.assertEqual(first["status"], "ok")
                    self.assertTrue(first["result"]["reset"])
                    self.assertTrue(
                        first["result"]["results"]["recordings"]["supported"]
                    )
                    self.assertTrue(
                        first["result"]["results"]["event_snapshots"]["supported"]
                    )
                    self.assertFalse(
                        first["result"]["results"]["previews"]["supported"]
                    )
                    reset_completed = True

                    self.assertEqual(agent.list_local_events(), [])
                    self.assertEqual(agent.snapshots.list_snapshots(), ())
                    self.assertEqual(agent.recording_writer.index.list_segments(), ())
                    survivor = agent.snapshots.save_snapshot(
                        "front_door", b"survivor", snapshot_id="snap-survivor"
                    )

                    send_duplicate.set()
                    replay = await asyncio.wait_for(results.get(), timeout=3.0)
                    self.assertEqual(replay["command_id"], "cmd-reset")
                    self.assertEqual(replay["status"], "ok")
                    self.assertEqual(replay["result"], first["result"])
                    self.assertIsNotNone(agent.snapshots.get(survivor.snapshot_id))

                    send_unsupported.set()
                    failed = await asyncio.wait_for(results.get(), timeout=3.0)
                    self.assertEqual(failed["command_id"], "cmd-bad")
                    self.assertEqual(failed["status"], "error")
                    self.assertIn("unsupported edge command", failed["error"])

                    await asyncio.wait_for(heartbeat_event.wait(), timeout=3.0)

                    clock.value = 110.0
                    after = agent.process_frame(
                        "front_door", b"frame-after", timestamp=110.0, frame_id=2
                    )
                    self.assertIsNotNone(after.event_id)
                    self.assertEqual(len(agent.list_local_events()), 1)
                    snapshot_ids = {
                        item.snapshot_id for item in agent.snapshots.list_snapshots()
                    }
                    self.assertIn(str(after.snapshot_id), snapshot_ids)
                    self.assertIsNotNone(
                        agent.recording_writer.active_segment("front_door")
                    )
                    await asyncio.wait_for(ingest_after_reset.wait(), timeout=3.0)
                finally:
                    await agent.stop(timeout=1.0)


if __name__ == "__main__":
    unittest.main()
