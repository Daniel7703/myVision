"""Tests for scoped WebSocket subscriptions, snapshots, and replay."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from myVision.comms.ws import WebSocketClient
from myVision.config import FrigateConfig
from myVision.scale.bus import SqliteEventBus
from myVision.scale.ws_subscriptions import (
    CONFIG_CHANGE_TOPIC,
    WebSocketSubscriptionManager,
)


def _wait_for(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for WebSocket messages")


def _config() -> FrigateConfig:
    return FrigateConfig(
        mqtt={"host": "mqtt"},
        sites={
            "site-a": {"name": "Site A"},
            "site-b": {"name": "Site B"},
        },
        cameras={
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
            },
            "back_yard": {
                "site": "site-b",
                "ffmpeg": {
                    "inputs": [
                        {
                            "path": "rtsp://10.0.0.2:554/video",
                            "roles": ["detect"],
                        }
                    ]
                },
                "detect": {"height": 720, "width": 1280, "fps": 5},
            },
        },
    )


class _FakeWebSocket:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def send(self, message: str) -> None:
        self.messages.append(json.loads(message))


class _RoleWebSocket:
    def __init__(self, role: str | None) -> None:
        self.environ = {"HTTP_REMOTE_ROLE": role} if role is not None else {}

    def send(self, message: str) -> None:
        pass


class TestWebSocketSubscriptions(unittest.TestCase):
    def test_config_change_topic_requires_authenticated_role(self) -> None:
        config = _config()
        client = WebSocketClient(config)
        try:
            self.assertTrue(
                client._subscription_topic_allowed(
                    _RoleWebSocket("admin"), CONFIG_CHANGE_TOPIC
                )
            )
            self.assertTrue(
                client._subscription_topic_allowed(
                    _RoleWebSocket("viewer"), CONFIG_CHANGE_TOPIC
                )
            )
            self.assertFalse(
                client._subscription_topic_allowed(
                    _RoleWebSocket(None), CONFIG_CHANGE_TOPIC
                )
            )
        finally:
            client.subscriptions.close()

    def test_camera_scope_receives_snapshot_and_only_matching_deltas(self) -> None:
        config = _config()
        manager = WebSocketSubscriptionManager(config, version_provider=lambda: 4)
        ws = _FakeWebSocket()
        try:
            handled = manager.handle_message(
                ws,
                {
                    "type": "subscribe",
                    "subscription_id": "sub-1",
                    "scope": {"cameras": ["front_door"]},
                },
            )
            self.assertTrue(handled)
            self.assertTrue(manager.is_managed(ws))
            snapshot = ws.messages[0]
            self.assertEqual(snapshot["type"], "snapshot")
            self.assertEqual(snapshot["subscription_id"], "sub-1")
            self.assertEqual(snapshot["version"], 4)
            self.assertEqual(snapshot["cursor"], 0)
            self.assertEqual(
                snapshot["data"],
                {"cameras": {"front_door": {"site": "site-a"}}, "sites": ["site-a"]},
            )

            manager.handle_local_event("front_door/motion/state", "on")
            manager.handle_local_event("back_yard/motion/state", "on")
            manager.handle_local_event(
                "events",
                {"after": {"camera": "back_yard", "id": "event-2"}},
            )
            manager.handle_local_event(
                "events",
                {"after": {"camera": "front_door", "id": "event-1"}},
            )

            deltas = [message for message in ws.messages if message["type"] == "delta"]
            self.assertEqual(len(deltas), 2)
            self.assertEqual(
                [(delta["topic"], delta["camera_id"]) for delta in deltas],
                [("front_door/motion/state", "front_door"), ("events", "front_door")],
            )
            self.assertTrue(all(delta["replayed"] is False for delta in deltas))
        finally:
            manager.close()

    def test_site_and_topic_scope_filters_updates(self) -> None:
        manager = WebSocketSubscriptionManager(_config())
        ws = _FakeWebSocket()
        try:
            manager.handle_message(
                ws,
                {
                    "type": "subscribe",
                    "subscription_id": "site-sub",
                    "scope": {
                        "sites": ["site-b"],
                        "topics": ["events", "back_yard/*"],
                    },
                },
            )
            snapshot = ws.messages[0]
            self.assertEqual(
                snapshot["data"],
                {"cameras": {"back_yard": {"site": "site-b"}}, "sites": ["site-b"]},
            )

            manager.handle_local_event("back_yard/motion/state", "on")
            manager.handle_local_event("stats", {"cameras": {}})
            manager.handle_local_event(
                "events", {"after": {"camera": "front_door", "id": "event-1"}}
            )
            manager.handle_local_event(
                "events", {"after": {"camera": "back_yard", "id": "event-2"}}
            )

            deltas = [message for message in ws.messages if message["type"] == "delta"]
            self.assertEqual(len(deltas), 2)
            self.assertEqual(
                [delta["topic"] for delta in deltas],
                ["back_yard/motion/state", "events"],
            )
            self.assertTrue(all(delta["site_id"] == "site-b" for delta in deltas))
        finally:
            manager.close()

    def test_reconnect_with_cursor_replays_missed_deltas_once(self) -> None:
        manager = WebSocketSubscriptionManager(_config())
        first = _FakeWebSocket()
        second = _FakeWebSocket()
        try:
            manager.handle_message(
                first,
                {
                    "type": "subscribe",
                    "subscription_id": "sub-1",
                    "scope": {"cameras": ["front_door"]},
                },
            )
            manager.handle_local_event("front_door/motion/state", "first")
            first_delta = [
                message for message in first.messages if message["type"] == "delta"
            ]
            self.assertEqual(len(first_delta), 1)
            cursor = first_delta[0]["cursor"]
            self.assertEqual(cursor, 1)

            manager.remove_connection(first)
            self.assertFalse(manager.is_managed(first))
            manager.handle_local_event("front_door/motion/state", "missed-1")
            manager.handle_local_event("back_yard/motion/state", "unrelated")
            manager.handle_local_event("front_door/motion/state", "missed-2")

            manager.handle_message(
                second,
                {
                    "type": "subscribe",
                    "subscription_id": "sub-2",
                    "scope": {"cameras": ["front_door"]},
                    "cursor": cursor,
                },
            )
            snapshot = second.messages[0]
            self.assertEqual(snapshot["type"], "snapshot")
            self.assertEqual(snapshot["cursor"], 4)
            self.assertFalse(snapshot["replay_gap"])
            replayed = [
                message for message in second.messages if message["type"] == "delta"
            ]
            self.assertEqual(
                [delta["sequence"] for delta in replayed],
                [2, 4],
            )
            self.assertTrue(all(delta["replayed"] is True for delta in replayed))
            self.assertEqual(
                [delta["payload"] for delta in replayed],
                ["missed-1", "missed-2"],
            )

            manager.handle_local_event("front_door/motion/state", "live")
            live = second.messages[-1]
            self.assertEqual(live["type"], "delta")
            self.assertEqual(live["sequence"], 5)
            self.assertEqual(live["payload"], "live")
            self.assertFalse(live["replayed"])
            delivered = [
                message["sequence"]
                for message in second.messages
                if message["type"] == "delta"
            ]
            self.assertEqual(delivered, [2, 4, 5])
        finally:
            manager.close()

    def test_unsubscribe_stops_delivery_and_unknown_returns_error(self) -> None:
        manager = WebSocketSubscriptionManager(_config())
        ws = _FakeWebSocket()
        try:
            manager.handle_message(
                ws,
                {
                    "type": "subscribe",
                    "subscription_id": "sub-1",
                    "scope": {"sites": ["site-a"]},
                },
            )
            self.assertEqual(manager.active_subscription_count(), 1)
            manager.handle_message(
                ws,
                {"type": "unsubscribe", "subscription_id": "sub-1"},
            )
            self.assertEqual(manager.active_subscription_count(), 0)
            ack = ws.messages[-1]
            self.assertEqual(ack["type"], "unsubscribed")
            self.assertEqual(ack["subscription_id"], "sub-1")

            manager.handle_local_event(
                "events", {"after": {"camera": "front_door", "id": "event-1"}}
            )
            self.assertFalse(any(message["type"] == "delta" for message in ws.messages))

            manager.handle_message(
                ws,
                {"type": "unsubscribe", "subscription_id": "missing"},
            )
            error = ws.messages[-1]
            self.assertEqual(error["type"], "error")
            self.assertEqual(error["code"], "unknown_subscription")
        finally:
            manager.close()

    def test_unauthorized_camera_subscription_is_rejected(self) -> None:
        manager = WebSocketSubscriptionManager(
            _config(), allowed_cameras_provider=lambda ws: {"front_door"}
        )
        ws = _FakeWebSocket()
        try:
            manager.handle_message(
                ws,
                {
                    "type": "subscribe",
                    "subscription_id": "sub-denied",
                    "scope": {"cameras": ["back_yard"]},
                },
            )
            error = ws.messages[0]
            self.assertEqual(error["type"], "error")
            self.assertEqual(error["code"], "forbidden")
            self.assertEqual(manager.active_subscription_count(), 0)

            manager.handle_message(
                ws,
                {
                    "type": "subscribe",
                    "subscription_id": "sub-allowed",
                    "scope": {"sites": ["site-a"]},
                },
            )
            snapshot = ws.messages[1]
            self.assertEqual(snapshot["type"], "snapshot")
            self.assertEqual(
                list(snapshot["data"]["cameras"]),
                ["front_door"],
            )
        finally:
            manager.close()

    def test_shared_bus_replays_missed_messages_after_reconnect(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            bus_path = Path(directory) / "event_bus.sqlite"
            bus = SqliteEventBus(str(bus_path))
            manager = WebSocketSubscriptionManager(_config(), event_bus=bus)
            bus_subscription = bus.subscribe("*", manager.handle_bus_message)
            first = _FakeWebSocket()
            second = _FakeWebSocket()
            try:
                manager.handle_message(
                    first,
                    {
                        "type": "subscribe",
                        "subscription_id": "bus-1",
                        "scope": {"cameras": ["front_door"]},
                    },
                )
                self.assertEqual(first.messages[0]["type"], "snapshot")
                manager.handle_local_event("front_door/motion/state", "live-1")
                manager.handle_local_event("front_door/motion/state", "live-2")
                _wait_for(
                    lambda: (
                        sum(
                            message.get("replayed") is False
                            for message in first.messages
                        )
                        == 2
                    )
                )
                cursor = first.messages[-1]["cursor"]
                self.assertEqual(cursor, 2)

                manager.remove_connection(first)
                manager.handle_local_event("front_door/motion/state", "missed-1")
                manager.handle_local_event("back_yard/motion/state", "unrelated")
                manager.handle_local_event("front_door/motion/state", "missed-2")

                manager.handle_message(
                    second,
                    {
                        "type": "subscribe",
                        "subscription_id": "bus-2",
                        "scope": {"cameras": ["front_door"]},
                        "cursor": cursor,
                    },
                )
                snapshot = second.messages[0]
                self.assertEqual(snapshot["type"], "snapshot")
                self.assertEqual(snapshot["cursor"], 5)
                self.assertEqual(snapshot["version"], 5)
                replayed = [
                    message for message in second.messages if message["type"] == "delta"
                ]
                self.assertEqual(
                    [message["sequence"] for message in replayed],
                    [3, 5],
                )
                self.assertEqual(
                    [message["payload"] for message in replayed],
                    ["missed-1", "missed-2"],
                )
                self.assertTrue(all(message["replayed"] for message in replayed))
            finally:
                bus_subscription.close()
                manager.close()
                bus.close()

    def test_invalid_scope_and_legacy_messages(self) -> None:
        manager = WebSocketSubscriptionManager(_config())
        ws = _FakeWebSocket()
        try:
            self.assertFalse(
                manager.handle_message(ws, {"topic": "stats", "payload": {}})
            )
            self.assertFalse(manager.is_managed(ws))
            self.assertTrue(
                manager.handle_message(
                    ws,
                    {
                        "type": "subscribe",
                        "subscription_id": "bad",
                        "scope": {},
                    },
                )
            )
            error = ws.messages[0]
            self.assertEqual(error["type"], "error")
            self.assertEqual(error["code"], "invalid_scope")
            self.assertEqual(manager.active_subscription_count(), 0)
        finally:
            manager.close()


if __name__ == "__main__":
    unittest.main()
