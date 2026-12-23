"""Tests for the reported result of a test push notification."""

import queue
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from requests.exceptions import ConnectTimeout

from myVision.comms.webpush import (
    PushNotification,
    WebPushClient,
    _sanitize_push_error,
    _vapid_audience,
)

ENDPOINT = "https://fcm.googleapis.com/fcm/send/secret-token"


class _OneShotEvent:
    """Stop event that lets the processing loop run exactly one iteration."""

    def __init__(self) -> None:
        self.calls = 0

    def is_set(self) -> bool:
        self.calls += 1
        return self.calls > 1


class _OneItemQueue:
    def __init__(self, notification: PushNotification) -> None:
        self.items = [notification]

    def get(self, timeout: float | None = None) -> PushNotification:
        if not self.items:
            raise queue.Empty

        return self.items.pop(0)


def _pusher(status_code: int | None = 201, error: Exception | None = None):
    send = MagicMock()

    if error is not None:
        send.side_effect = error
    else:
        send.return_value = SimpleNamespace(status_code=status_code)

    return SimpleNamespace(subscription_info={"endpoint": ENDPOINT}, send=send)


def _client(notification_type: str, pushers: list) -> tuple[WebPushClient, list]:
    client = WebPushClient.__new__(WebPushClient)
    results: list[dict] = []
    client.stop_event = _OneShotEvent()
    client.notification_queue = _OneItemQueue(
        PushNotification(
            user="admin",
            payload={},
            title="Test Notification",
            message="This is a test notification from myVision.",
            direct_url="/",
            image="",
            notification_type=notification_type,
            ttl=0,
        )
    )
    client.check_registrations = MagicMock()
    client.web_pushers = {"admin": pushers}
    client.claim_headers = {_vapid_audience(ENDPOINT): {"Authorization": "vapid t=x"}}
    client.expired_subs = {}
    client.expired_subs_lock = threading.Lock()
    client.test_result_broadcaster = results.append
    return client, results


class TestProcessNotifications(unittest.TestCase):
    def test_sent_result_when_every_device_accepts(self):
        client, results = _client("test", [_pusher(201), _pusher(201)])

        client._process_notifications()

        self.assertEqual(
            results,
            [{"source": "web_push", "status": "sent", "devices": 2}],
        )

    def test_failed_result_when_the_push_service_cannot_be_reached(self):
        error = ConnectTimeout(
            "HTTPSConnectionPool(host='fcm.googleapis.com', port=443): Max retries "
            "exceeded with url: /fcm/send/secret-token (Caused by "
            "ConnectTimeoutError(<urllib3.connection.HTTPSConnection object at "
            "0x7f00>, 'Connection to fcm.googleapis.com timed out. (connect "
            "timeout=10)'))"
        )
        client, results = _client("test", [_pusher(error=error)])

        client._process_notifications()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["devices"], 0)
        self.assertTrue(results[0]["error"].startswith("ConnectTimeout: "))
        self.assertNotIn("secret-token", results[0]["error"])
        self.assertNotIn("0x7f00", results[0]["error"])

    def test_failed_result_when_the_push_service_rejects(self):
        client, results = _client("test", [_pusher(500)])

        client._process_notifications()

        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["error"], "the push service answered 500")

    def test_expired_registration_is_reported(self):
        client, results = _client("test", [_pusher(410)])

        client._process_notifications()

        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["error"], "the device registration expired")

    def test_no_devices_when_the_registration_disappeared(self):
        client, results = _client("test", [])

        client._process_notifications()

        self.assertEqual(
            results,
            [{"source": "web_push", "status": "no_devices", "devices": 0}],
        )

    def test_alerts_are_not_reported(self):
        client, results = _client("alert", [_pusher(201)])

        client._process_notifications()

        self.assertEqual(results, [])


class TestSendNotificationTest(unittest.TestCase):
    def _client(self, email, pushers: dict) -> tuple[WebPushClient, list]:
        client = WebPushClient.__new__(WebPushClient)
        results: list[dict] = []
        client.config = SimpleNamespace(
            notifications=SimpleNamespace(email=email),
        )
        client.check_registrations = MagicMock()
        client.web_pushers = pushers
        client.notification_queue = queue.Queue()
        client.test_result_broadcaster = results.append
        return client, results

    def test_not_configured_without_an_email(self):
        client, results = self._client(None, {"admin": [_pusher()]})

        client.send_notification_test()

        self.assertEqual(results[0]["status"], "not_configured")
        self.assertTrue(client.notification_queue.empty())

    def test_no_devices_without_a_registration(self):
        client, results = self._client("admin@example.com", {"admin": []})

        client.send_notification_test()

        self.assertEqual(results[0]["status"], "no_devices")
        self.assertTrue(client.notification_queue.empty())

    def test_queued_with_the_device_count(self):
        client, results = self._client(
            "admin@example.com", {"admin": [_pusher(), _pusher()]}
        )

        client.send_notification_test()

        self.assertEqual(
            results,
            [{"source": "web_push", "status": "queued", "devices": 2}],
        )
        queued = client.notification_queue.get_nowait()
        self.assertEqual(queued.notification_type, "test")
        self.assertEqual(queued.title, "Test Notification")

    def test_users_without_a_device_are_not_queued(self):
        client, results = self._client(
            "admin@example.com", {"admin": [_pusher()], "viewer": []}
        )

        client.send_notification_test()

        self.assertEqual(
            results,
            [{"source": "web_push", "status": "queued", "devices": 1}],
        )
        self.assertEqual(client.notification_queue.qsize(), 1)
        self.assertEqual(client.notification_queue.get_nowait().user, "admin")


class TestSanitizePushError(unittest.TestCase):
    def test_endpoint_and_addresses_are_masked(self):
        text = _sanitize_push_error(
            RuntimeError(f"failed for {ENDPOINT} url: /fcm/send/secret at 0x7f00")
        )

        self.assertNotIn("secret-token", text)
        self.assertNotIn("0x7f00", text)
        self.assertIn("<endpoint>", text)
        self.assertIn("<address>", text)
        self.assertTrue(text.startswith("RuntimeError: "))


if __name__ == "__main__":
    unittest.main()
