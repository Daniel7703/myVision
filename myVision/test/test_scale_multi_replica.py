"""Multi-replica shared configuration, task leases, and event bus tests."""

from __future__ import annotations

import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path

from myVision.comms.ws import WebSocketClient
from myVision.config import FrigateConfig
from myVision.scale.background_tasks import (
    BackgroundTaskCoordinator,
    BackgroundTaskRunner,
    TaskLeaseLostError,
)
from myVision.scale.bus import SqliteEventBus
from myVision.scale.config_state import ConfigState


def _config() -> FrigateConfig:
    return FrigateConfig(
        **{
            "mqtt": {"host": "mqtt"},
            "sites": {
                "site-a": {"name": "Site A"},
                "site-b": {"name": "Site B"},
            },
            "cameras": {
                "front_door": {
                    "site": "site-a",
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.1:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                }
            },
        }
    )


class TestSharedConfigState(unittest.TestCase):
    def test_replicas_share_versioned_config_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shared.db"
            config = _config()
            replica_a = ConfigState(config, store_path=path)
            replica_b = ConfigState(config, store_path=path)
            try:
                self.assertEqual(replica_a.version, 1)
                self.assertEqual(replica_b.version, 1)

                changed_data = copy.deepcopy(
                    config.model_dump(mode="json", exclude_unset=True)
                )
                changed_data["cameras"]["front_door"]["detect"]["fps"] = 10
                changed = FrigateConfig(**changed_data)
                self.assertTrue(replica_a.update(changed))
                self.assertEqual(replica_a.version, 2)

                self.assertEqual(replica_b.version, 2)
                self.assertEqual(replica_b.config.cameras["front_door"].detect.fps, 10)
                self.assertNotEqual(
                    replica_a.etag(), ConfigState(config, store_path=None).etag()
                )
                changes = replica_b.changes_since(1)
                self.assertFalse(changes["full_reload"])
                self.assertIn(
                    "cameras.front_door.detect.fps",
                    {change["path"] for change in changes["changes"]},
                )

                self.assertFalse(replica_b.update(changed))
                self.assertEqual(replica_a.version, 2)

                replica_b.update(config)
                self.assertEqual(replica_a.config.cameras["front_door"].detect.fps, 5)
                self.assertEqual(replica_a.changes_since(2)["full_reload"], False)
            finally:
                replica_a.close()
                replica_b.close()


class TestBackgroundTaskLeases(unittest.TestCase):
    def test_lease_takeover_resumes_from_checkpoint_without_duplicates(self) -> None:
        now = [1000.0]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tasks.db"
            coordinator = BackgroundTaskCoordinator(
                path, clock=lambda: now[0], default_ttl=10.0
            )
            try:
                lease_a = coordinator.acquire("cleanup", "replica-a")
                self.assertIsNotNone(lease_a)
                assert lease_a is not None
                coordinator.save_checkpoint(
                    "cleanup",
                    "replica-a",
                    lease_a.epoch,
                    {"processed": ["a", "b"]},
                )

                processed_by_b: list[str] = []

                def cleanup(context) -> list[str]:
                    payload = context.checkpoint_payload or {}
                    processed = list(payload.get("processed", []))
                    for item in ("a", "b", "c", "d"):
                        if item in processed:
                            continue
                        processed.append(item)
                        context.save_checkpoint({"processed": processed})
                    return processed

                runner_b = BackgroundTaskRunner(coordinator, "replica-b")
                runner_b.register("cleanup", cleanup)
                while_active = runner_b.run_task("cleanup")
                self.assertFalse(while_active.executed)

                now[0] += 11.0
                takeover = runner_b.run_task("cleanup")
                self.assertTrue(takeover.executed)
                processed_by_b = list(takeover.result or [])
                self.assertEqual(processed_by_b, ["a", "b", "c", "d"])
                self.assertEqual(len(processed_by_b), len(set(processed_by_b)))

                with self.assertRaises(TaskLeaseLostError):
                    coordinator.save_checkpoint(
                        "cleanup",
                        "replica-a",
                        lease_a.epoch,
                        {"processed": ["stale"]},
                    )
                completed = coordinator.get("cleanup")
                self.assertIsNotNone(completed)
                assert completed is not None
                self.assertEqual(completed.state, "completed")
                checkpoint = coordinator.load_checkpoint("cleanup")
                self.assertIsNotNone(checkpoint)
                assert checkpoint is not None
                self.assertEqual(checkpoint.payload["processed"], ["a", "b", "c", "d"])
            finally:
                coordinator.close()

    def test_active_owner_renew_rejects_other_owner(self) -> None:
        now = [500.0]
        coordinator = BackgroundTaskCoordinator(
            ":memory:", clock=lambda: now[0], default_ttl=10.0
        )
        try:
            lease = coordinator.acquire("aggregate", "replica-a")
            assert lease is not None
            self.assertIsNone(coordinator.acquire("aggregate", "replica-b"))
            renewed = coordinator.renew("aggregate", "replica-a", lease.epoch, ttl=20.0)
            self.assertEqual(renewed.epoch, lease.epoch)
            self.assertGreater(renewed.expires_at, lease.expires_at)
            with self.assertRaises(TaskLeaseLostError):
                coordinator.renew("aggregate", "replica-b", lease.epoch)
            coordinator.release("aggregate", "replica-a", lease.epoch)
            next_lease = coordinator.acquire("aggregate", "replica-b")
            assert next_lease is not None
            self.assertGreater(next_lease.epoch, lease.epoch)
        finally:
            coordinator.close()


class TestSharedEventBus(unittest.TestCase):
    def test_messages_are_delivered_across_instances_by_topic_pattern(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bus.db"
            publisher = SqliteEventBus(path)
            subscriber = SqliteEventBus(path)
            delivered: list[object] = []
            received = threading.Event()

            def handler(message) -> None:
                delivered.append(message)
                received.set()

            subscription = subscriber.subscribe("events/front*", handler)
            try:
                publisher.publish(
                    "events/garage",
                    {"camera": "garage"},
                )
                publisher.publish(
                    "events/front_door",
                    {"camera": "front_door"},
                )
                self.assertTrue(received.wait(2.0))
                self.assertEqual(len(delivered), 1)
                message = delivered[0]
                assert hasattr(message, "topic")
                self.assertEqual(message.topic, "events/front_door")
                self.assertEqual(message.payload, {"camera": "front_door"})
            finally:
                subscription.close()
                subscriber.close()
                publisher.close()


class _FakeLock:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeManager:
    def __init__(self, websockets):
        self.lock = _FakeLock()
        self.websockets = websockets


class _FakeServer:
    def __init__(self, websockets):
        self.manager = _FakeManager(websockets)


class _FakeWebSocket:
    def __init__(self):
        self.terminated = False
        self.environ = {"HTTP_REMOTE_ROLE": "admin"}
        self.messages: list[str] = []
        self.received = threading.Event()

    def send(self, message: str) -> None:
        self.messages.append(message)
        self.received.set()


class TestWebSocketSharedBus(unittest.TestCase):
    def test_publish_broadcasts_through_shared_bus_to_each_replica(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ws.db"
            bus_a = SqliteEventBus(path)
            bus_b = SqliteEventBus(path)
            client_a = WebSocketClient(_config(), event_bus=bus_a)
            client_b = WebSocketClient(_config(), event_bus=bus_b)
            ws_a = _FakeWebSocket()
            ws_b = _FakeWebSocket()
            client_a.websocket_server = _FakeServer({"a": ws_a})  # type: ignore[assignment]
            client_b.websocket_server = _FakeServer({"b": ws_b})  # type: ignore[assignment]
            sub_a = bus_a.subscribe("*", client_a._on_bus_message)
            sub_b = bus_b.subscribe("*", client_b._on_bus_message)
            try:
                client_a.publish("model_state", "busy")
                self.assertTrue(ws_a.received.wait(2.0))
                self.assertTrue(ws_b.received.wait(2.0))
                for websocket in (ws_a, ws_b):
                    self.assertEqual(len(websocket.messages), 1)
                    envelope = json.loads(websocket.messages[0])
                    self.assertEqual(envelope["topic"], "model_state")
                    self.assertEqual(envelope["payload"], "busy")
            finally:
                sub_a.close()
                sub_b.close()
                bus_a.close()
                bus_b.close()

    def test_publish_skips_non_json_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ws.db"
            bus = SqliteEventBus(path)
            client = WebSocketClient(_config(), event_bus=bus)
            ws = _FakeWebSocket()
            client.websocket_server = _FakeServer({"a": ws})  # type: ignore[assignment]
            sub = bus.subscribe("*", client._on_bus_message)
            try:
                with self.assertLogs("myVision.comms.ws", level="DEBUG") as logs:
                    client.publish("front_door/car/snapshot", b"jpeg-bytes")
                self.assertEqual(len(ws.messages), 0)
                self.assertEqual(bus.latest_sequence(), 0)
                self.assertTrue(
                    any("wasn't text" in line for line in logs.output),
                    logs.output,
                )
            finally:
                sub.close()
                bus.close()


if __name__ == "__main__":
    unittest.main()
