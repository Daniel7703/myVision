"""End-to-end tests for offline edge autonomy and recovery backfill."""

from __future__ import annotations

import asyncio
import json
import socket
import tempfile
import unittest
from pathlib import Path
from typing import Any

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from myVision.scale.edge_agent import EdgeAgent
from myVision.scale.edge_protocol import (
    INGEST_BATCH_MESSAGE,
    STATUS_SUMMARY_MESSAGE,
    EdgeControlPlaneReceiver,
    InvalidEdgeProtocolError,
    build_ingest_batch_message,
    build_status_summary_message,
)
from myVision.scale.ingest import IdempotentBatchIngestor


def _desired_state(node_id: str = "edge-a", version: int = 1) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "site_id": "site-a",
        "desired_version": version,
        "config_version": version,
        "etag": f"etag-{version}",
        "node": {"version": "2.1.0"},
        "cameras": [
            {
                "camera_id": "front_door",
                "site_id": "site-a",
                "config": {"name": "Front Door"},
                "policies": {},
            }
        ],
        "camera_allocations": [
            {
                "camera_id": "front_door",
                "site_id": "site-a",
                "policies": {},
            }
        ],
    }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _person_detector(
    _camera_id: str, _data: bytes, _frame_id: int
) -> list[dict[str, Any]]:
    return [{"label": "person", "confidence": 0.9}]


async def _wait_until(predicate: Any, timeout: float = 6.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.03)
    raise AssertionError("condition was not met before timeout")


class TestEdgeProtocol(unittest.TestCase):
    def test_receiver_validates_nodes_and_messages(self) -> None:
        ingestor = IdempotentBatchIngestor(":memory:")
        self.addCleanup(ingestor.close)
        receiver = EdgeControlPlaneReceiver(ingestor, clock=lambda: 50.0)
        self.assertIsNone(receiver.handle_message("edge-a", {"type": "unknown"}))
        with self.assertRaises(InvalidEdgeProtocolError):
            receiver.handle_message("edge-a", {"type": "status_summary"})
        with self.assertRaises(InvalidEdgeProtocolError):
            receiver.handle_message(
                "edge-a",
                {
                    "type": "status_summary",
                    "node_id": "edge-b",
                    "summary": {},
                },
            )
        status_message = build_status_summary_message(
            "edge-a", {"online": False}, sent_at=49.0
        )
        ack = receiver.handle_message("edge-a", status_message)
        assert ack is not None
        self.assertEqual(ack["type"], "status_ack")
        self.assertEqual(receiver.stats()["summaries_received"], 1)
        latest = receiver.latest_status("edge-a")
        assert latest is not None
        self.assertEqual(latest.summary, {"online": False})
        self.assertEqual(latest.received_at, 50.0)
        self.assertEqual(receiver.list_status_summaries(node_id="edge-b"), [])

        with self.assertRaises(InvalidEdgeProtocolError):
            receiver.handle_message(
                "edge-a",
                {
                    "type": INGEST_BATCH_MESSAGE,
                    "node_id": "edge-a",
                    "batch_id": "batch-1",
                    "items": [],
                },
            )
        with self.assertRaises(InvalidEdgeProtocolError):
            build_ingest_batch_message("edge-a", "batch-1", [])


class TestEdgeAutonomyRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_center_outage_local_pipeline_then_batch_backfill_and_status(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            clock_value = [100.0]

            def clock() -> float:
                return clock_value[0]

            port = _free_port()
            ingestor = IdempotentBatchIngestor(":memory:")
            self.addCleanup(ingestor.close)
            receiver = EdgeControlPlaneReceiver(ingestor, clock=clock)
            agent = EdgeAgent(
                "edge-a",
                "site-a",
                root,
                detector=_person_detector,
                clock=clock,
                epoch=3,
                segment_seconds=1.0,
                snapshot_ttl=60.0,
                control_plane_url=f"ws://127.0.0.1:{port}/edge/connect",
                reconnect_initial_delay=0.02,
                reconnect_max_delay=0.05,
                connect_timeout=0.2,
                heartbeat_interval=0.1,
                status_interval=0.05,
                batch_size=4,
                ack_timeout=0.25,
            )
            agent.start()
            received: list[dict[str, Any]] = []
            dropped_first_ack = False
            try:
                applied = agent.apply_desired_state(_desired_state())
                self.assertTrue(applied.applied)
                offline_frames = []
                for index in range(2):
                    offline_frames.append(
                        agent.process_frame(
                            "front_door",
                            f"offline-{index}".encode(),
                            timestamp=100.0 + index,
                            duration=0.5,
                            frame_id=index + 1,
                        )
                    )
                self.assertIsNotNone(offline_frames[0].snapshot_id)
                location = agent.media_location(
                    "snapshot", str(offline_frames[0].snapshot_id)
                )
                self.assertTrue(location.available)
                self.assertEqual(len(agent.list_local_events()), 2)
                self.assertEqual(agent.outbox.metrics().to_dict()["pending_count"], 5)

                await agent.connect()
                await asyncio.sleep(0.12)
                self.assertGreaterEqual(agent.client.stats.connection_attempts, 1)  # type: ignore[union-attr]
                self.assertFalse(agent.client.connected)  # type: ignore[union-attr]
                offline_frame = agent.process_frame(
                    "front_door",
                    b"offline-2",
                    timestamp=102.0,
                    duration=0.5,
                    frame_id=3,
                )
                self.assertIsNotNone(offline_frame.event_id)
                agent.seal_recordings()
                self.assertEqual(len(agent.list_local_events()), 3)
                self.assertEqual(agent.outbox.metrics().to_dict()["pending_count"], 9)

                async def server_handler(websocket: Any) -> None:
                    nonlocal dropped_first_ack
                    try:
                        raw = await websocket.recv()
                        received.append(json.loads(raw))
                        await websocket.send(
                            json.dumps(
                                {
                                    "type": "registered",
                                    "node_id": "edge-a",
                                    "session_id": "session-recovery",
                                }
                            )
                        )
                        while True:
                            raw = await websocket.recv()
                            message = json.loads(raw)
                            received.append(message)
                            if (
                                message.get("type") == INGEST_BATCH_MESSAGE
                                and not dropped_first_ack
                            ):
                                dropped_first_ack = True
                                receiver.handle_message("edge-a", message)
                                continue
                            response = receiver.handle_message("edge-a", message)
                            if response is not None:
                                await websocket.send(json.dumps(response))
                    except ConnectionClosed:
                        return

                async with serve(server_handler, "127.0.0.1", port):
                    await _wait_until(
                        lambda: bool(
                            agent.client is not None
                            and agent.client.connected
                            and agent.outbox.metrics().to_dict()["pending_count"] == 0
                            and receiver.latest_status("edge-a") is not None
                            and agent.status_summary(persist=False)["recovery"][
                                "last_status_ack_at"
                            ]
                            is not None
                        )
                    )
                    await asyncio.sleep(0.1)
                    self.assertTrue(dropped_first_ack)
                    self.assertTrue(agent.client.registered)  # type: ignore[union-attr]
                    self.assertGreaterEqual(
                        agent.client.stats.reconnects,
                        1,  # type: ignore[union-attr]
                    )
                    self.assertEqual(ingestor.stats().to_dict()["total_items"], 9)
                    for kind in ("event", "recording_index", "snapshot_index"):
                        items = ingestor.list_items(node_id="edge-a", kind=kind)
                        self.assertEqual(len(items), 3)
                    self.assertEqual(receiver.stats()["batches_received"], 4)
                    self.assertEqual(len(ingestor.list_items(node_id="edge-a")), 9)
                    event_ids = {
                        event["event_id"] for event in agent.list_local_events()
                    }
                    stored_event_ids = {
                        item.item_id
                        for item in ingestor.list_items(node_id="edge-a", kind="event")
                    }
                    self.assertEqual(stored_event_ids, event_ids)

                    summary = agent.status_summary(persist=False)
                    self.assertTrue(summary["online"])
                    self.assertEqual(summary["connection_state"], "online")
                    self.assertEqual(summary["outbox"]["pending_count"], 0)
                    self.assertGreaterEqual(
                        summary["recovery"]["records_acknowledged"], 9
                    )
                    self.assertEqual(summary["recovery"]["connected_transitions"], 1)
                    latest = receiver.latest_status("edge-a")
                    assert latest is not None
                    self.assertTrue(latest.summary["online"])
                    self.assertEqual(latest.summary["running_cameras"], ["front_door"])
                    self.assertEqual(
                        len(receiver.list_status_summaries(node_id="edge-a")), 1
                    )

                    status_messages = [
                        message
                        for message in received
                        if message.get("type") == STATUS_SUMMARY_MESSAGE
                    ]
                    self.assertGreaterEqual(len(status_messages), 1)
            finally:
                await agent.stop(timeout=1.0)
            self.assertTrue(agent.closed)


if __name__ == "__main__":
    unittest.main()
