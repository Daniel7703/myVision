"""Scripted end-to-end check: a channel coexists with the existing notifications.

No real platform is contacted. The test starts a loopback HTTP server on
127.0.0.1, points a channel at it with the real senders, and stops the server
again. The publish fan-out mirrors `Dispatcher.publish`, which hands every topic
to every communicator unchanged, and a recording communicator stands in for MQTT
and Web Push, so the existing notification output can be compared with and
without a configured channel.
"""

import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

from myVision.comms.base_communicator import Communicator
from myVision.config import FrigateConfig
from myVision.notification_channels.kinds import register_first_batch_kinds
from myVision.notification_channels.manager import NotificationChannelManager
from myVision.notification_channels.service import ChannelService

BOT_TOKEN = "123456:fake-token"
CHAT_ID = "-100123"

CONFIG_HEAD = """
mqtt:
  host: mqtt
notifications:
  enabled: true
cameras:
  front_door:
    ffmpeg:
      inputs:
        - path: rtsp://10.0.0.1:554/video
          roles: [detect]
    detect:
      height: 1080
      width: 1920
      fps: 5
    notifications:
      enabled: true
"""


def channel_section(
    base_url: str,
    *,
    action: str = "send_text",
    max_attempts: int = 3,
    retry_backoff_seconds: float = 2.0,
    max_backoff_seconds: float = 60.0,
) -> str:
    return (
        "notification_channels:\n"
        "  channels:\n"
        "    ops:\n"
        "      kind: telegram\n"
        "      credentials:\n"
        f'        bot_token: "{BOT_TOKEN}"\n'
        f'        chat_id: "{CHAT_ID}"\n'
        f'        api_base_url: "{base_url}"\n'
        f"      max_attempts: {max_attempts}\n"
        f"      retry_backoff_seconds: {retry_backoff_seconds}\n"
        f"      max_backoff_seconds: {max_backoff_seconds}\n"
        "  routes:\n"
        "    reviews:\n"
        "      - channel: ops\n"
        f"        action: {action}\n"
    )


def review_payload(thumb_path: str | None = None) -> str:
    after = {
        "id": "review-1",
        "camera": "front_door",
        "severity": "alert",
        "thumb_path": thumb_path,
        "data": {
            "objects": ["person"],
            "sub_labels": [],
            "audio": [],
            "zones": ["front_yard"],
        },
    }
    return json.dumps({"type": "new", "before": dict(after), "after": after})


class LoopbackServer:
    """HTTP server on 127.0.0.1 that records every request it receives."""

    def __init__(
        self,
        status_code: int = 200,
        body: dict[str, Any] | None = None,
    ) -> None:
        self.requests: list[dict[str, Any]] = []
        self._status_code = status_code
        self._body = (
            body if body is not None else {"ok": True, "result": {"message_id": 4242}}
        )
        self._lock = threading.Lock()
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                payload = self.rfile.read(length)

                with recorder._lock:
                    recorder.requests.append(
                        {
                            "path": self.path,
                            "headers": {
                                key.lower(): value
                                for key, value in self.headers.items()
                            },
                            "body": payload,
                        }
                    )

                data = json.dumps(recorder._body).encode("utf-8")
                self.send_response(recorder._status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: Any) -> None:
                """Keep the loopback server out of the test output."""
                return None

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class RecordingCommunicator(Communicator):
    """Stands in for MQTT and Web Push and records what they were handed."""

    def __init__(self) -> None:
        self.published: list[tuple[str, Any, bool]] = []

    def publish(self, topic: str, payload: Any, retain: bool = False) -> None:
        self.published.append((topic, payload, retain))

    def subscribe(self, receiver: Any) -> None:
        return None

    def stop(self) -> None:
        return None


def publish_all(comms: list[Communicator], topic: str, payload: Any) -> None:
    """Hand one topic to every communicator, the way the dispatcher does."""
    for comm in comms:
        comm.publish(topic, payload, False)


class TestChannelCoexistsWithExistingNotifications(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()
        self.media_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_dir.cleanup)

    def build(
        self, section: str
    ) -> tuple[NotificationChannelManager, ChannelService, RecordingCommunicator]:
        config = FrigateConfig.parse_yaml(CONFIG_HEAD + section)
        service = ChannelService(config, base_dir=self.media_dir.name)
        self.addCleanup(service.stop)
        manager = NotificationChannelManager(config, None, channel_service=service)
        manager.start()
        recorder = RecordingCommunicator()
        return manager, service, recorder

    def test_channel_receives_the_notification_and_existing_output_is_unchanged(self):
        server = LoopbackServer()
        self.addCleanup(server.stop)
        manager, service, recorder = self.build(channel_section(server.base_url))
        payload = review_payload()

        publish_all([recorder, manager], "reviews", payload)

        # the existing notification output is handed the same topic and payload
        self.assertEqual(recorder.published, [("reviews", payload, False)])

        self.assertTrue(service.wait_idle(10))
        self.assertEqual(len(server.requests), 1)

        request = server.requests[0]
        self.assertEqual(request["path"], f"/bot{BOT_TOKEN}/sendMessage")

        form = parse_qs(request["body"].decode("utf-8"))
        self.assertEqual(form["chat_id"], [CHAT_ID])
        self.assertEqual(
            form["text"], ["Person detected on Front Door in Front Yard (alert)"]
        )

        status = service.status()["ops"]
        self.assertTrue(status["available"])
        self.assertEqual(status["last_delivery"]["state"], "sent")
        self.assertEqual(status["last_delivery"]["attempts"], 1)
        self.assertTrue(status["last_delivery"]["message_reference"])

    def test_attachment_is_delivered_from_the_review_thumbnail(self):
        server = LoopbackServer()
        self.addCleanup(server.stop)
        directory = os.path.join(self.media_dir.name, "clips", "review")
        os.makedirs(directory, exist_ok=True)
        thumb_path = os.path.join(directory, "thumb-front_door-review-1.webp")

        with open(thumb_path, "wb") as file:
            file.write(b"thumbnail-bytes")

        manager, service, recorder = self.build(
            channel_section(server.base_url, action="send_attachment")
        )

        publish_all([recorder, manager], "reviews", review_payload(thumb_path))
        self.assertTrue(service.wait_idle(10))

        self.assertEqual(len(server.requests), 1)
        request = server.requests[0]
        self.assertEqual(request["path"], f"/bot{BOT_TOKEN}/sendPhoto")
        self.assertIn(b"thumbnail-bytes", request["body"])
        self.assertIn(b"thumb-front_door-review-1.webp", request["body"])
        self.assertEqual(service.status()["ops"]["last_delivery"]["state"], "sent")

    def test_platform_failure_does_not_block_the_publisher(self):
        server = LoopbackServer(
            status_code=500, body={"ok": False, "description": "server error"}
        )
        self.addCleanup(server.stop)
        manager, service, recorder = self.build(
            channel_section(
                server.base_url,
                max_attempts=2,
                retry_backoff_seconds=0.05,
                max_backoff_seconds=0.1,
            )
        )
        payload = review_payload()

        started = time.monotonic()
        publish_all([recorder, manager], "reviews", payload)
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 2.0)
        self.assertEqual(recorder.published, [("reviews", payload, False)])

        self.assertTrue(service.wait_idle(10))
        self.assertEqual(len(server.requests), 2)

        last = service.status()["ops"]["last_delivery"]
        self.assertEqual(last["state"], "failed")
        self.assertEqual(last["attempts"], 2)
        self.assertIn("500", last["reason"])
        self.assertNotIn(BOT_TOKEN, last["reason"])

    def test_clearing_the_channels_returns_to_the_current_behavior(self):
        server = LoopbackServer()
        self.addCleanup(server.stop)
        manager, service, recorder = self.build("")
        payload = review_payload()

        publish_all([recorder, manager], "reviews", payload)
        publish_all([recorder, manager], "notification_test", "Test notification")

        self.assertEqual(
            recorder.published,
            [
                ("reviews", payload, False),
                ("notification_test", "Test notification", False),
            ],
        )
        self.assertEqual(server.requests, [])
        self.assertEqual(service.channel_names, ())
        self.assertEqual(service.status(), {})


if __name__ == "__main__":
    unittest.main()
