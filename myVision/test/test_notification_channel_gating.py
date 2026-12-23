"""Tests for channel capability gating and runtime component degradation."""

import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from myVision.comms.webpush import WebPushClient
from myVision.notification_channels.actions import (
    ChannelAction,
    ChannelActionRequest,
    DeliveryState,
)
from myVision.notification_channels.kinds import register_first_batch_kinds
from myVision.notification_channels.registry import (
    AttachmentLimits,
    ChannelKind,
    CredentialField,
    CredentialType,
    FailureSemantics,
    PlatformRequirements,
    python_module_component,
    register_kind,
    unregister_kind,
)
from myVision.test.notification_channel_helpers import (
    build_service,
    wait_for,
)

TELEGRAM_CREDENTIALS = {"bot_token": "123456:fake-token", "chat_id": "-100123"}
DISCORD_CREDENTIALS = {"webhook_url": "https://discord.invalid/api/webhooks/1/fake"}


def unavailable_test_kind() -> ChannelKind:
    """Return a kind that requires a runtime component which does not exist."""
    return ChannelKind(
        name="unavailable_test_kind",
        description="Test kind with a missing runtime component",
        actions=frozenset({ChannelAction.send_text}),
        credential_fields=(
            CredentialField(
                name="token",
                type=CredentialType.string,
                required=True,
                sensitive=True,
                description="Token of the test kind",
            ),
        ),
        platform_requirements=PlatformRequirements(
            required_components=(
                python_module_component(
                    "frigate_notification_channel_component_that_does_not_exist",
                    "install the test component",
                ),
            ),
            notes="Test only",
        ),
        failure_semantics=FailureSemantics(summary="Test only"),
        attachment_limits=AttachmentLimits(
            max_size_bytes=1024, formats=frozenset({"jpg"})
        ),
    )


class TestCapabilityGating(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()
        self.service, self.factory = build_service(
            {
                "ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS},
                "chat": {"kind": "discord", "credentials": DISCORD_CREDENTIALS},
            }
        )
        self.addCleanup(self.service.stop)

    def test_supported_action_is_accepted_and_sent(self):
        result = self.service.submit(
            ChannelActionRequest(
                channel="ops", action=ChannelAction.send_text, text="hello"
            )
        )

        self.assertTrue(result.accepted)
        self.assertEqual(result.state, DeliveryState.queued)
        self.assertIsNone(result.reason)
        self.assertTrue(self.service.wait_idle(5))

        sender = self.factory.for_kind("telegram")
        self.assertEqual(sender.call_count, 1)
        self.assertEqual(sender.actions, [ChannelAction.send_text])

    def test_unsupported_action_is_rejected_with_a_readable_reason(self):
        sender = self.factory.for_kind("discord")
        result = self.service.submit(
            ChannelActionRequest(
                channel="chat",
                action=ChannelAction.react,
                message_reference="chat:1",
                reaction="👍",
            )
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.state, DeliveryState.failed)
        self.assertIsNotNone(result.reason)
        self.assertIn("discord", result.reason)
        self.assertIn("react", result.reason)
        self.assertIn("send_attachment", result.reason)
        self.assertIn("send_text", result.reason)

        # the action was neither dropped silently nor replaced by another one
        self.assertEqual(sender.call_count, 0)
        self.assertTrue(self.service.wait_idle(5))
        self.assertEqual(sender.call_count, 0)

    def test_rejected_action_is_recorded_in_the_channel_status(self):
        self.service.submit(
            ChannelActionRequest(
                channel="chat",
                action=ChannelAction.reply,
                text="no",
                message_reference="chat:1",
            )
        )

        status = self.service.status()["chat"]
        last = status["last_delivery"]

        self.assertEqual(last["state"], DeliveryState.failed.value)
        self.assertEqual(last["action"], ChannelAction.reply.value)
        self.assertIn("does not support action 'reply'", last["reason"])
        self.assertEqual(self.factory.for_kind("discord").call_count, 0)

    def test_unknown_channel_is_rejected_without_a_send(self):
        result = self.service.submit(
            ChannelActionRequest(
                channel="missing", action=ChannelAction.send_text, text="hello"
            )
        )

        self.assertFalse(result.accepted)
        self.assertIn("unknown channel 'missing'", result.reason)
        self.assertIn("chat", result.reason)
        self.assertIn("ops", result.reason)
        self.assertEqual(sum(s.call_count for s in self.factory.senders.values()), 0)

    def test_disabled_channel_rejects_without_a_send(self):
        service, factory = build_service(
            {
                "ops": {
                    "kind": "telegram",
                    "enabled": False,
                    "credentials": TELEGRAM_CREDENTIALS,
                }
            }
        )
        self.addCleanup(service.stop)

        result = service.submit(
            ChannelActionRequest(
                channel="ops", action=ChannelAction.send_text, text="hello"
            )
        )

        self.assertFalse(result.accepted)
        self.assertIn("disabled", result.reason)
        self.assertEqual(factory.created, [])


class TestRuntimeComponentDegradation(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()
        register_kind(unavailable_test_kind())
        self.addCleanup(unregister_kind, "unavailable_test_kind")

    def test_channel_with_a_missing_component_is_unavailable(self):
        service, factory = build_service(
            {
                "broken": {
                    "kind": "unavailable_test_kind",
                    "credentials": {"token": "fake-token"},
                },
                "ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS},
            }
        )
        self.addCleanup(service.stop)

        status = service.status()
        broken = status["broken"]

        self.assertFalse(broken["available"])
        self.assertTrue(broken["enabled"])
        self.assertIsNotNone(broken["unavailable_reason"])
        self.assertIn("unavailable_test_kind", broken["unavailable_reason"])
        self.assertIn(
            "frigate_notification_channel_component_that_does_not_exist",
            broken["unavailable_reason"],
        )
        self.assertIn("install the test component", broken["unavailable_reason"])

        # no sender is built for a channel that cannot run
        self.assertNotIn("unavailable_test_kind", factory.senders)

        result = service.submit(
            ChannelActionRequest(
                channel="broken", action=ChannelAction.send_text, text="hello"
            )
        )
        self.assertFalse(result.accepted)
        self.assertIn("unavailable", result.reason)

    def test_other_channels_stay_available(self):
        service, factory = build_service(
            {
                "broken": {
                    "kind": "unavailable_test_kind",
                    "credentials": {"token": "fake-token"},
                },
                "ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS},
            }
        )
        self.addCleanup(service.stop)

        self.assertTrue(service.status()["ops"]["available"])
        self.assertIsNone(service.status()["ops"]["unavailable_reason"])

        result = service.submit(
            ChannelActionRequest(
                channel="ops", action=ChannelAction.send_text, text="hello"
            )
        )
        self.assertTrue(result.accepted)
        self.assertTrue(service.wait_idle(5))
        self.assertTrue(wait_for(lambda: factory.for_kind("telegram").call_count == 1))

    def test_unknown_kind_is_unavailable_with_a_readable_reason(self):
        service, _ = build_service(
            {"mystery": {"kind": "not_registered", "credentials": {}}}
        )
        self.addCleanup(service.stop)

        status = service.status()["mystery"]
        self.assertFalse(status["available"])
        self.assertIn("unknown kind 'not_registered'", status["unavailable_reason"])
        self.assertIn("telegram", status["unavailable_reason"])


class TestRequiredCredentialAvailability(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()

    def test_missing_required_credential_makes_a_channel_unavailable(self):
        service, factory = build_service(
            {"ops": {"kind": "telegram", "credentials": {"chat_id": "-100123"}}}
        )
        self.addCleanup(service.stop)

        status = service.status()["ops"]
        self.assertFalse(status["available"])
        self.assertIn("bot_token", status["unavailable_reason"])
        self.assertEqual(factory.created, [])

        result = service.submit(
            ChannelActionRequest(
                channel="ops", action=ChannelAction.send_text, text="hello"
            )
        )
        self.assertFalse(result.accepted)
        self.assertIn("bot_token", result.reason)


class TestWebPushCameraSelection(unittest.TestCase):
    """Web Push does not run through the channel manager, so it filters itself."""

    TRIGGERS = {"person": SimpleNamespace(actions=["notification"])}

    def _make_client(
        self, channels: list[str] | None, triggers: dict | None = None
    ) -> WebPushClient:
        client = WebPushClient.__new__(WebPushClient)
        camera = SimpleNamespace(
            name="front_door",
            notifications=SimpleNamespace(enabled=True, channels=channels),
            semantic_search=SimpleNamespace(triggers=triggers or {}),
        )
        client.config = SimpleNamespace(
            cameras={"front_door": camera},
            notifications=SimpleNamespace(enabled=True),
        )
        client.config_lock = threading.Lock()
        client.global_config_subscriber = SimpleNamespace(
            check_for_update=lambda: (None, None)
        )
        client.config_subscriber = SimpleNamespace(check_for_updates=lambda: {})
        client.is_camera_suspended = lambda camera: False
        client.send_alert = MagicMock()
        client.send_watchlist_hit = MagicMock()
        client.send_trigger = MagicMock()
        client.send_camera_monitoring = MagicMock()
        client.send_notification_test = MagicMock()
        return client

    @staticmethod
    def _review_payload() -> str:
        return json.dumps(
            {
                "type": "new",
                "before": {"camera": "front_door"},
                "after": {"camera": "front_door"},
            }
        )

    @staticmethod
    def _trigger_payload() -> str:
        return json.dumps({"camera": "front_door", "name": "person"})

    def test_no_push_after_excluding_web_push(self):
        client = self._make_client(["ops"], triggers=self.TRIGGERS)

        client.publish("reviews", self._review_payload())
        client.publish("watchlist_hit", json.dumps({"camera": "front_door"}))
        client.publish("triggers", self._trigger_payload())
        client.publish("camera_monitoring", json.dumps({"camera": "front_door"}))

        client.send_alert.assert_not_called()
        client.send_watchlist_hit.assert_not_called()
        client.send_trigger.assert_not_called()
        client.send_camera_monitoring.assert_not_called()

    def test_push_is_sent_when_web_push_is_selected(self):
        client = self._make_client(["ops", "web_push"], triggers=self.TRIGGERS)

        client.publish("reviews", self._review_payload())
        client.publish("triggers", self._trigger_payload())

        client.send_alert.assert_called_once()
        client.send_trigger.assert_called_once()

    def test_push_is_sent_without_a_camera_selection(self):
        client = self._make_client(None)

        client.publish("reviews", self._review_payload())
        client.publish("watchlist_hit", json.dumps({"camera": "front_door"}))

        client.send_alert.assert_called_once()
        client.send_watchlist_hit.assert_called_once()

    def test_test_notification_is_not_filtered_by_a_camera_selection(self):
        client = self._make_client(["ops"])

        client.publish("notification_test", "")

        client.send_notification_test.assert_called_once()


if __name__ == "__main__":
    unittest.main()
