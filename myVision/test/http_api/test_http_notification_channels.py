"""Tests for the admin notification channel APIs and channel config redaction."""

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from myVision.api.app import _config_data_to_updates
from myVision.config import FrigateConfig
from myVision.const import REDACTED_CREDENTIAL_SENTINEL
from myVision.notification_channels.actions import ChannelAction
from myVision.notification_channels.kinds import register_first_batch_kinds
from myVision.notification_channels.manager import NotificationChannelManager
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from myVision.test.notification_channel_helpers import (
    FakePollSessionFactory,
    FakeSenderFactory,
    build_service,
)

SECRET = "123456789:SUPERSECRETBOTTOKEN"
CHAT_ID = "-1009876543210"
WEBHOOK_URL = "https://discord.invalid/api/webhooks/1/SUPERSECRETWEBHOOK"

VIEWER_HEADERS = {"remote-user": "viewer", "remote-role": "viewer"}

CAMERA = {
    "ffmpeg": {"inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]},
    "detect": {"height": 1080, "width": 1920, "fps": 5},
}


def config_data(inbound: dict | None = None) -> dict:
    channels = {
        "ops": {
            "kind": "telegram",
            "credentials": {"bot_token": SECRET, "chat_id": CHAT_ID},
        },
        "chat": {
            "kind": "discord",
            "credentials": {"webhook_url": WEBHOOK_URL},
        },
    }

    if inbound is not None:
        channels["ops"]["inbound"] = inbound

    return {
        "mqtt": {"host": "mqtt"},
        "cameras": {"front_door": dict(CAMERA)},
        "notification_channels": {
            "channels": channels,
            "routes": {"reviews": [{"channel": "ops"}]},
        },
    }


def saved_yaml(
    channel: str = "ops",
    bot_token: str = SECRET,
    kind: str = "telegram",
) -> str:
    return (
        "mqtt:\n"
        "  host: mqtt\n"
        "cameras:\n"
        "  front_door:\n"
        "    ffmpeg:\n"
        "      inputs:\n"
        "        - path: rtsp://10.0.0.1:554/video\n"
        "          roles: [detect]\n"
        "    detect:\n"
        "      height: 1080\n"
        "      width: 1920\n"
        "      fps: 5\n"
        "notification_channels:\n"
        "  channels:\n"
        f"    {channel}:\n"
        f"      kind: {kind}\n"
        "      credentials:\n"
        f"        bot_token: {bot_token}\n"
        f'        chat_id: "{CHAT_ID}"\n'
    )


class BaseChannelHttpTest(BaseTestHttp):
    def build_config_data(self) -> dict:
        return config_data()

    def setUp(self):
        super().setUp([])
        register_first_batch_kinds()
        self.minimal_config = self.build_config_data()
        self.config = FrigateConfig(**self.minimal_config)
        self.service, self.factory = build_service(
            {},
            config=self.config,
            sender_factory=FakeSenderFactory(),
            # an inbound receiver starts with the service, so its poll must
            # never reach the network in a test
            inbound_session_factory=FakePollSessionFactory(),
        )
        self.addCleanup(self.service.stop)
        self.manager = NotificationChannelManager(
            self.config, None, channel_service=self.service
        )
        self.manager.start()
        self.app = self.create_app()
        self.app.dispatcher = SimpleNamespace(comms=[self.manager])

    def client(self) -> TestClient:
        return AuthTestClient(self.app)

    def assert_no_credential(self, text: str) -> None:
        self.assertNotIn(SECRET, text)
        self.assertNotIn(WEBHOOK_URL, text)
        self.assertNotIn("SUPERSECRET", text)


class TestChannelAdminApi(BaseChannelHttpTest):
    def test_admin_reads_the_kind_declarations(self):
        with self.client() as client:
            response = client.get("/notification_channels/kinds")

        self.assertEqual(response.status_code, 200)
        kinds = {kind["name"]: kind for kind in response.json()}
        self.assertEqual(sorted(kinds), ["discord", "signed_webhook", "telegram"])

        telegram = kinds["telegram"]
        self.assertIn("send_attachment", telegram["actions"])
        self.assertIn("reply", telegram["actions"])
        self.assertEqual(
            [field["name"] for field in telegram["credential_fields"]],
            ["bot_token", "chat_id", "message_thread_id", "api_base_url"],
        )
        self.assertTrue(telegram["platform_requirements"]["required_components"])
        self.assertTrue(telegram["failure_semantics"]["summary"])
        self.assertGreater(telegram["attachment_limits"]["max_size_bytes"], 0)
        self.assertTrue(telegram["delivery_defaults"])
        self.assertTrue(telegram["supports_inbound"])
        self.assertFalse(kinds["discord"]["supports_inbound"])
        self.assertFalse(kinds["signed_webhook"]["supports_inbound"])
        self.assert_no_credential(response.text)

    def test_non_admin_cannot_read_the_kind_declarations(self):
        with self.client() as client:
            response = client.get(
                "/notification_channels/kinds", headers=VIEWER_HEADERS
            )

        self.assertEqual(response.status_code, 403)

    def test_admin_reads_the_channel_status(self):
        with self.client() as client:
            response = client.get("/notification_channels/status")

        self.assertEqual(response.status_code, 200)
        status = response.json()
        self.assertEqual(sorted(status), ["chat", "ops"])
        self.assertTrue(status["ops"]["available"])
        self.assertIsNone(status["ops"]["unavailable_reason"])
        self.assertEqual(status["ops"]["pending"], 0)
        self.assertEqual(status["ops"]["queue_size"], 32)
        self.assertIsNone(status["ops"]["last_delivery"])
        self.assertEqual(
            status["ops"]["inbound"],
            {"enabled": False, "running": False, "last_error": None},
        )
        self.assert_no_credential(response.text)

    def test_non_admin_cannot_read_the_channel_status(self):
        with self.client() as client:
            response = client.get(
                "/notification_channels/status", headers=VIEWER_HEADERS
            )

        self.assertEqual(response.status_code, 403)

    def test_admin_action_sends_text_and_reports_the_delivery(self):
        with self.client() as client:
            response = client.post(
                "/notification_channels/action",
                json={"channel": "ops", "action": "send_text", "text": "hello"},
            )
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertTrue(body["accepted"])
            self.assertEqual(body["state"], "queued")
            self.assert_no_credential(response.text)

            self.assertTrue(self.service.wait_idle(5))
            status = client.get("/notification_channels/status").json()

        sender = self.factory.for_kind("telegram")
        self.assertEqual(sender.call_count, 1)
        self.assertEqual(sender.calls[-1].action, ChannelAction.send_text)
        self.assertEqual(sender.calls[-1].text, "hello")

        last = status["ops"]["last_delivery"]
        self.assertEqual(last["state"], "sent")
        self.assertEqual(last["attempts"], 1)
        self.assertTrue(last["message_reference"])

    def test_admin_reply_uses_a_reference_of_a_sent_message(self):
        with self.client() as client:
            sent = client.post(
                "/notification_channels/action",
                json={"channel": "ops", "action": "send_text", "text": "first"},
            ).json()
            self.assertTrue(self.service.wait_idle(5))
            reference = self.service.status()["ops"]["last_delivery"][
                "message_reference"
            ]
            self.assertTrue(reference)

            response = client.post(
                "/notification_channels/action",
                json={
                    "channel": "ops",
                    "action": "reply",
                    "text": "second",
                    "message_reference": reference,
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["accepted"])
            self.assertTrue(self.service.wait_idle(5))

        sender = self.factory.for_kind("telegram")
        self.assertEqual(sender.actions[-1], ChannelAction.reply)
        self.assertEqual(sender.calls[-1].reference.platform_message_id, "1000")
        self.assertTrue(sent["accepted"])

    def test_unknown_channel_is_rejected_with_a_readable_reason(self):
        with self.client() as client:
            response = client.post(
                "/notification_channels/action",
                json={"channel": "missing", "action": "send_text", "text": "hello"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["accepted"])
        self.assertIn("unknown channel 'missing'", response.json()["reason"])
        self.assertEqual(self.factory.for_kind("telegram").call_count, 0)

    def test_unsupported_action_is_rejected_with_a_readable_reason(self):
        with self.client() as client:
            response = client.post(
                "/notification_channels/action",
                json={
                    "channel": "chat",
                    "action": "reply",
                    "text": "hello",
                    "message_reference": "chat:1",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["accepted"])
        self.assertIn("reply", response.json()["reason"])
        self.assertEqual(self.factory.for_kind("discord").call_count, 0)

    def test_non_admin_cannot_submit_an_action(self):
        with self.client() as client:
            response = client.post(
                "/notification_channels/action",
                json={"channel": "ops", "action": "send_text", "text": "hello"},
                headers=VIEWER_HEADERS,
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.factory.for_kind("telegram").call_count, 0)

    def test_status_reports_a_failure_reason_without_a_credential(self):
        sender = self.factory.for_kind("telegram")
        sender.failures_remaining = 10
        sender.failure_reason = f"platform rejected the request for {SECRET}"

        with self.client() as client:
            response = client.post(
                "/notification_channels/action",
                json={"channel": "ops", "action": "send_text", "text": "hello"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(self.service.wait_idle(10))
            status = client.get("/notification_channels/status")

        last = status.json()["ops"]["last_delivery"]
        self.assertEqual(last["state"], "failed")
        self.assertEqual(last["attempts"], 3)
        self.assertIn("platform rejected the request", last["reason"])
        self.assert_no_credential(status.text)

    def test_attachment_action_without_an_artifact_is_rejected(self):
        with self.client() as client:
            response = client.post(
                "/notification_channels/action",
                json={
                    "channel": "ops",
                    "action": "send_attachment",
                    "text": "look",
                    "attachment": {
                        "kind": "uri",
                        "camera": "front_door",
                        "uri": "/clips/review/missing.webp",
                    },
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["accepted"])
        self.assertTrue(response.json()["reason"])
        self.assertEqual(self.factory.for_kind("telegram").call_count, 0)


class TestChannelInboundStatus(BaseChannelHttpTest):
    def build_config_data(self) -> dict:
        return config_data(inbound={"enabled": True, "allowed_senders": ["12345"]})

    def test_admin_reads_the_inbound_status_of_every_channel(self):
        with self.client() as client:
            response = client.get("/notification_channels/status")

        self.assertEqual(response.status_code, 200)
        status = response.json()
        self.assertEqual(
            status["ops"]["inbound"],
            {"enabled": True, "running": True, "last_error": None},
        )
        self.assertEqual(
            status["chat"]["inbound"],
            {"enabled": False, "running": False, "last_error": None},
        )
        self.assert_no_credential(response.text)

    def test_inbound_status_reports_a_readable_error_without_a_credential(self):
        # The receiver of this channel reports the outcome of every poll, so a
        # reported error is only readable once the receiver is stopped.
        self.service.stop()
        self.service.report_inbound_running("ops", True)
        self.service.report_inbound_error("ops", f"polling failed for {SECRET}")

        with self.client() as client:
            response = client.get("/notification_channels/status")

        self.assertEqual(response.status_code, 200)
        inbound = response.json()["ops"]["inbound"]
        self.assertTrue(inbound["running"])
        self.assertIn("polling failed", inbound["last_error"])
        self.assert_no_credential(response.text)

    def test_non_admin_cannot_read_the_inbound_status(self):
        with self.client() as client:
            response = client.get(
                "/notification_channels/status", headers=VIEWER_HEADERS
            )

        self.assertEqual(response.status_code, 403)
        self.assertNotIn("inbound", response.text)


class TestChannelConfigRedaction(BaseChannelHttpTest):
    def test_admin_read_returns_the_sentinel(self):
        with self.client() as client:
            response = client.get("/config")

        self.assertEqual(response.status_code, 200)
        channels = response.json()["notification_channels"]["channels"]
        self.assertEqual(
            channels["ops"]["credentials"],
            {
                "bot_token": REDACTED_CREDENTIAL_SENTINEL,
                "chat_id": REDACTED_CREDENTIAL_SENTINEL,
            },
        )
        self.assertEqual(
            channels["chat"]["credentials"]["webhook_url"],
            REDACTED_CREDENTIAL_SENTINEL,
        )
        self.assert_no_credential(response.text)

    def test_non_admin_read_has_no_channel_section(self):
        with self.client() as client:
            response = client.get("/config", headers=VIEWER_HEADERS)

        self.assertEqual(response.status_code, 200)
        config = response.json()
        self.assertNotIn("notification_channels", config)
        self.assertNotIn("notification_routes", config["cameras"]["front_door"])
        self.assert_no_credential(response.text)

    def test_admin_raw_read_is_redacted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.yml")

            with open(path, "w") as file:
                file.write(saved_yaml())

            with patch("myVision.api.app.find_config_file", return_value=path):
                with self.client() as client:
                    response = client.get("/config/raw")

        self.assertEqual(response.status_code, 200)
        self.assertIn(REDACTED_CREDENTIAL_SENTINEL, response.text)
        self.assert_no_credential(response.text)

    def test_saving_the_sentinel_keeps_the_saved_credential(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.yml")

            with open(path, "w") as file:
                file.write(saved_yaml())

            submitted = saved_yaml(bot_token=REDACTED_CREDENTIAL_SENTINEL)

            with patch("myVision.api.app.find_config_file", return_value=path):
                with self.client() as client:
                    response = client.post(
                        "/config/save?save_option=save", content=submitted
                    )

            self.assertEqual(response.status_code, 200, response.text)

            with open(path) as file:
                written = file.read()

        self.assertIn(SECRET, written)
        self.assertNotIn(REDACTED_CREDENTIAL_SENTINEL, written)

    def test_saving_a_sentinel_without_a_saved_value_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.yml")

            with open(path, "w") as file:
                file.write(saved_yaml())

            submitted = saved_yaml(
                channel="extra", bot_token=REDACTED_CREDENTIAL_SENTINEL
            )

            with patch("myVision.api.app.find_config_file", return_value=path):
                with self.client() as client:
                    response = client.post(
                        "/config/save?save_option=save", content=submitted
                    )

            self.assertEqual(response.status_code, 400)
            self.assertIn("bot_token", response.json()["message"])
            self.assertIn("no saved value", response.json()["message"])

            with open(path) as file:
                written = file.read()

        self.assertIn(SECRET, written)

    def test_config_set_drops_a_sentinel_credential_update(self):
        updates, error = _config_data_to_updates(
            {
                "notification_channels": {
                    "channels": {
                        "ops": {
                            "credentials": {
                                "bot_token": REDACTED_CREDENTIAL_SENTINEL,
                                "chat_id": CHAT_ID,
                            }
                        }
                    }
                }
            },
            {},
            self.config,
        )

        self.assertIsNone(error)
        self.assertNotIn(
            REDACTED_CREDENTIAL_SENTINEL,
            [value for value in updates.values() if isinstance(value, str)],
        )
        self.assertIn(
            "notification_channels.channels.ops.credentials.chat_id",
            updates,
        )


if __name__ == "__main__":
    unittest.main()
