"""Tests for fast behavior triage push notifications."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from myVision.comms.webpush import WebPushClient


def make_payload(
    *,
    severity: str = "alert",
    status: str = "success",
    needs_review: bool = True,
    title: str | None = "Two people fighting near the yard gate",
    summary: str | None = "A person should review the footage.",
    behaviors: list[dict] | None = None,
) -> dict:
    if behaviors is None:
        behaviors = (
            [
                {
                    "title": "Two people fighting near the yard gate",
                    "confidence": 0.7,
                    "evidence": "Two people make repeated fast contact.",
                }
            ]
            if needs_review
            else []
        )

    fast_triage = {
        "status": status,
        "source": "preview",
        "generated_at": 100.0,
        "elapsed_ms": 7000,
        "frames": 5,
        "needs_review": needs_review,
        "behaviors": behaviors,
        "summary": summary,
        "reason": None,
    }
    if title is not None:
        fast_triage["title"] = title
    data = {
        "objects": ["person"],
        "sub_labels": [],
        "audio": [],
        "zones": ["yard"],
        "fast_triage": fast_triage,
    }

    return {
        "type": "fast_triage",
        "before": {
            "id": "review1",
            "camera": "front_door",
            "severity": severity,
            "thumb_path": "/media/front_door/review1.webp",
            "data": {**data, "fast_triage": None},
        },
        "after": {
            "id": "review1",
            "camera": "front_door",
            "severity": severity,
            "thumb_path": "/media/front_door/review1.webp",
            "data": data,
        },
    }


def make_client(notify: bool = True) -> WebPushClient:
    client = WebPushClient.__new__(WebPushClient)
    client.config = SimpleNamespace(
        notifications=SimpleNamespace(email="user@example.com", cooldown=0),
        cameras={
            "front_door": SimpleNamespace(
                friendly_name="Front Door",
                notifications=SimpleNamespace(enabled=True, cooldown=0),
                zones={},
                review=SimpleNamespace(
                    genai=SimpleNamespace(
                        fast_triage=SimpleNamespace(notify=notify),
                    )
                ),
            )
        },
    )
    client.web_pushers = {"allowed": []}
    client.user_cameras = {"allowed": {"front_door"}}
    client.suspended_cameras = {"front_door": 0}
    client.last_camera_notification_time = {"front_door": float("-inf")}
    client.last_notification_time = float("-inf")
    client.fast_triage_notified = set()
    client.check_registrations = MagicMock()
    client.cleanup_registrations = MagicMock()
    client.send_push_notification = MagicMock()
    return client


class TestFastTriageNotifications(unittest.TestCase):
    def test_sends_dangerous_behavior_notification(self):
        client = make_client()

        client.send_alert(make_payload())

        client.send_push_notification.assert_called_once()
        kwargs = client.send_push_notification.call_args.kwargs
        self.assertEqual(kwargs["user"], "allowed")
        self.assertEqual(kwargs["title"], "Two people fighting near the yard gate")
        self.assertIn("Dangerous behavior or phenomenon", kwargs["message"])
        self.assertIn("Front Door", kwargs["message"])
        self.assertIn("Review the footage", kwargs["message"])
        self.assertNotIn("confirmed", kwargs["message"].lower())
        self.assertEqual(kwargs["direct_url"], "/review?id=review1")
        self.assertEqual(kwargs["ttl"], 3600)
        self.assertIn("review1", client.fast_triage_notified)

    def test_uses_summary_when_title_is_missing(self):
        client = make_client()

        client.send_alert(
            make_payload(
                title=None,
                summary="Two people are fighting near the gate.",
            )
        )

        kwargs = client.send_push_notification.call_args.kwargs
        self.assertEqual(kwargs["title"], "Two people are fighting near the gate.")

    def test_uses_first_behavior_title_when_title_and_summary_are_missing(self):
        client = make_client()

        client.send_alert(
            make_payload(
                title=None,
                summary=None,
                behaviors=[
                    {
                        "title": "Person climbing the yard fence",
                        "confidence": 0.8,
                        "evidence": "One person is on the fence.",
                    }
                ],
            )
        )

        kwargs = client.send_push_notification.call_args.kwargs
        self.assertEqual(kwargs["title"], "Person climbing the yard fence")

    def test_uses_neutral_title_when_details_are_missing(self):
        client = make_client()

        client.send_alert(
            make_payload(
                title=None,
                summary=None,
                behaviors=[],
            )
        )

        kwargs = client.send_push_notification.call_args.kwargs
        self.assertEqual(kwargs["title"], "Fast triage result")

    def test_empty_behaviors_do_not_notify(self):
        client = make_client()

        client.send_alert(
            make_payload(
                needs_review=False,
                title="No dangerous behavior observed",
                summary="No dangerous behavior or phenomenon was observed.",
                behaviors=[],
            )
        )

        client.send_push_notification.assert_not_called()

    def test_requires_camera_notify_setting(self):
        client = make_client(notify=False)

        client.send_alert(make_payload())

        client.send_push_notification.assert_not_called()

    def test_requires_success_and_needs_review(self):
        client = make_client()

        client.send_alert(make_payload(status="timeout"))
        client.send_alert(make_payload(needs_review=False))

        client.send_push_notification.assert_not_called()

    def test_requires_alert_severity(self):
        client = make_client()

        client.send_alert(make_payload(severity="detection"))

        client.send_push_notification.assert_not_called()

    def test_duplicate_result_notifies_only_once(self):
        client = make_client()
        payload = make_payload()

        client.send_alert(payload)
        client.last_camera_notification_time["front_door"] = float("-inf")
        client.last_notification_time = float("-inf")
        client.send_alert(payload)

        self.assertEqual(client.send_push_notification.call_count, 1)


if __name__ == "__main__":
    unittest.main()
