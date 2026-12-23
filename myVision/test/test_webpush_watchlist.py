"""Tests for tracked target push notifications."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from myVision.comms.webpush import WebPushClient


def _make_client(
    notifications_enabled: bool = True, email: str | None = "user@example.com"
) -> WebPushClient:
    client = WebPushClient.__new__(WebPushClient)
    client.config = SimpleNamespace(
        notifications=SimpleNamespace(email=email),
        cameras={
            "front_door": SimpleNamespace(
                friendly_name="Front Door",
                notifications=SimpleNamespace(enabled=notifications_enabled),
            )
        },
    )
    client.web_pushers = {"allowed": [], "denied": []}
    client.user_cameras = {"allowed": {"front_door"}, "denied": set()}
    client.suspended_cameras = {"front_door": 0}
    client.last_camera_notification_time = {"front_door": float("-inf")}
    client.last_notification_time = float("-inf")
    client.check_registrations = MagicMock()
    client.cleanup_registrations = MagicMock()
    client.send_push_notification = MagicMock()
    return client


class TestWatchlistNotifications(unittest.TestCase):
    def test_builds_payload_and_filters_by_camera_access(self):
        client = _make_client()

        client.send_watchlist_hit(
            {
                "camera": "front_door",
                "target_name": "Alice",
                "kind": "face",
                "value": "Alice",
                "score": 0.93,
                "event_id": "event-1",
            }
        )

        self.assertEqual(client.send_push_notification.call_count, 1)
        kwargs = client.send_push_notification.call_args.kwargs
        self.assertEqual(kwargs["user"], "allowed")
        self.assertEqual(kwargs["title"], "Alice detected on Front Door")
        self.assertIn("Face", kwargs["message"])
        self.assertIn("Alice", kwargs["message"])
        self.assertIn("0.93", kwargs["message"])
        self.assertEqual(kwargs["direct_url"], "/explore?event_id=event-1")
        self.assertEqual(kwargs["notification_type"], "watchlist")
        self.assertEqual(kwargs["ttl"], 0)
        self.assertEqual(kwargs["image"], "")
        client.cleanup_registrations.assert_called_once()

    def test_requires_configured_email(self):
        client = _make_client(email=None)

        client.send_watchlist_hit(
            {
                "camera": "front_door",
                "target_name": "Alice",
                "kind": "face",
                "value": "Alice",
            }
        )

        client.send_push_notification.assert_not_called()

    def test_publish_skips_camera_with_notifications_disabled(self):
        client = _make_client(notifications_enabled=False)
        client.send_watchlist_hit = MagicMock()
        client.config_lock = MagicMock()
        client.global_config_subscriber = MagicMock()
        client.global_config_subscriber.check_for_update.return_value = (None, None)
        client.config_subscriber = MagicMock()
        client.config_subscriber.check_for_updates.return_value = {}

        client.publish(
            "watchlist_hit",
            json.dumps({"camera": "front_door", "target_name": "Alice"}),
        )

        client.send_watchlist_hit.assert_not_called()

    def test_publish_accepts_dict_payload(self):
        client = _make_client()
        client.send_watchlist_hit = MagicMock()
        client.config_lock = MagicMock()
        client.global_config_subscriber = MagicMock()
        client.global_config_subscriber.check_for_update.return_value = (None, None)
        client.config_subscriber = MagicMock()
        client.config_subscriber.check_for_updates.return_value = {}

        payload = {"camera": "front_door", "target_name": "Alice"}
        client.publish("watchlist_hit", payload)

        client.send_watchlist_hit.assert_called_once_with(payload)

    def test_publish_skips_suspended_camera(self):
        client = _make_client()
        client.suspended_cameras = {"front_door": 9999999999}
        client.send_watchlist_hit = MagicMock()
        client.config_lock = MagicMock()
        client.global_config_subscriber = MagicMock()
        client.global_config_subscriber.check_for_update.return_value = (None, None)
        client.config_subscriber = MagicMock()
        client.config_subscriber.check_for_updates.return_value = {}

        client.publish(
            "watchlist_hit", {"camera": "front_door", "target_name": "Alice"}
        )

        client.send_watchlist_hit.assert_not_called()

    def test_send_alert_skips_segments_with_watchlist_targets(self):
        client = _make_client()
        client.last_camera_notification_time = {"front_door": float("-inf")}

        client.send_alert(
            {
                "type": "update",
                "after": {
                    "severity": "alert",
                    "camera": "front_door",
                    "thumb_path": "/media/front_door/thumb.webp",
                    "data": {
                        "objects": ["person"],
                        "sub_labels": [],
                        "audio": [],
                        "watchlist_targets": [{"target_name": "Alice"}],
                    },
                },
            }
        )

        client.send_push_notification.assert_not_called()


if __name__ == "__main__":
    unittest.main()
