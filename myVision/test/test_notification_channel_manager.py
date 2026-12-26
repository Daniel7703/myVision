"""Tests for the channel manager: topic routing, pre-gates and attachments."""

import json
import os
import tempfile
import unittest
from types import SimpleNamespace

from myVision.comms.base_communicator import Communicator
from myVision.config import FrigateConfig
from myVision.notification_channels.actions import ChannelAction
from myVision.notification_channels.attachments import AttachmentResolver
from myVision.notification_channels.kinds import register_first_batch_kinds
from myVision.notification_channels.manager import NotificationChannelManager
from myVision.test.notification_channel_helpers import (
    FakeSenderFactory,
    build_service,
    wait_for,
)

TELEGRAM_CREDENTIALS = {"bot_token": "123456:fake-token", "chat_id": "-100123"}
DISCORD_CREDENTIALS = {"webhook_url": "https://discord.invalid/api/webhooks/1/fake"}
WEBHOOK_CREDENTIALS = {
    "url": "https://hooks.invalid/frigate",
    "secret": "fake-secret",
}

CHANNELS = {
    "ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS},
    "chat": {"kind": "discord", "credentials": DISCORD_CREDENTIALS},
    "hook": {"kind": "signed_webhook", "credentials": WEBHOOK_CREDENTIALS},
}


def camera_config(name: str, **overrides) -> dict:
    camera = {
        "ffmpeg": {
            "inputs": [{"path": f"rtsp://10.0.0.1:554/{name}", "roles": ["detect"]}]
        },
        "detect": {"height": 1080, "width": 1920, "fps": 5},
    }
    camera.update(overrides)
    return camera


def review_payload(
    camera: str = "front_door",
    review_id: str = "review-1",
    thumb_path: str | None = None,
    state: str = "new",
) -> str:
    after = {
        "id": review_id,
        "camera": camera,
        "severity": "alert",
        "thumb_path": thumb_path,
        "data": {
            "objects": ["person"],
            "sub_labels": [],
            "audio": [],
            "zones": ["front_yard"],
        },
    }
    before = dict(after)
    return json.dumps({"type": state, "before": before, "after": after})


class TestChannelManagerBase(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()
        self.media_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_dir.cleanup)

    def build_config(
        self,
        *,
        channels: dict | None = None,
        routes: dict | None = None,
        front_door_routes: dict | None = None,
        back_yard_routes: dict | None = None,
        front_door_notifications: bool = True,
        back_yard_notifications: bool = True,
        front_door_channels: list[str] | None = None,
        back_yard_channels: list[str] | None = None,
        triggers: dict | None = None,
    ) -> FrigateConfig:
        front_door = camera_config("front_door")
        back_yard = camera_config("back_yard")

        if front_door_routes is not None:
            front_door["notification_routes"] = front_door_routes

        if back_yard_routes is not None:
            back_yard["notification_routes"] = back_yard_routes

        if front_door_channels is not None:
            front_door["notifications"] = {"channels": front_door_channels}

        if back_yard_channels is not None:
            back_yard["notifications"] = {"channels": back_yard_channels}

        if triggers is not None:
            front_door["semantic_search"] = {"triggers": triggers}

        data = {
            "mqtt": {"host": "mqtt"},
            "cameras": {"front_door": front_door, "back_yard": back_yard},
            "notifications": {"enabled": True},
        }

        if channels is not None or routes is not None:
            data["notification_channels"] = {
                "channels": channels if channels is not None else CHANNELS,
                "routes": routes or {},
            }

        config = FrigateConfig(**data)
        config.cameras["front_door"].notifications.enabled = front_door_notifications
        config.cameras["back_yard"].notifications.enabled = back_yard_notifications
        return config

    def build_manager(
        self,
        config: FrigateConfig,
        *,
        factory: FakeSenderFactory | None = None,
        attachment_resolver: AttachmentResolver | None = None,
    ) -> tuple[NotificationChannelManager, FakeSenderFactory]:
        factory = factory or FakeSenderFactory()
        service, factory = build_service(
            {},
            config=config,
            sender_factory=factory,
            base_dir=self.media_dir.name,
            attachment_resolver=attachment_resolver,
        )
        self.addCleanup(service.stop)
        manager = NotificationChannelManager(config, None, channel_service=service)
        manager.start()
        return manager, factory

    def sent_actions(self, factory: FakeSenderFactory) -> dict[str, int]:
        """Return the send call count per kind, for kinds that were called."""
        return {
            kind: sender.call_count
            for kind, sender in factory.senders.items()
            if sender.call_count
        }


class TestManagerIntegration(TestChannelManagerBase):
    def test_manager_is_a_communicator(self):
        config = self.build_config()
        manager, _ = self.build_manager(config)

        self.assertIsInstance(manager, Communicator)
        self.assertIsNone(manager.subscribe(lambda *args: None))

    def test_unconfigured_channels_produce_no_send(self):
        config = self.build_config()
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload())
        manager.publish("triggers", json.dumps({"name": "x", "camera": "front_door"}))
        manager.publish("watchlist_hit", json.dumps({"camera": "front_door"}))
        manager.publish("camera_monitoring", json.dumps({"camera": "front_door"}))
        manager.publish("notification_test", "Test notification")

        self.assertEqual(factory.created, [])
        self.assertEqual(manager.channel_service.channel_names, ())
        self.assertEqual(manager.channel_service.status(), {})

    def test_unrelated_topics_are_ignored(self):
        config = self.build_config(routes={"reviews": [{"channel": "ops"}]})
        manager, factory = self.build_manager(config)

        manager.publish("camera_activity", json.dumps({"camera": "front_door"}))
        manager.publish("config/notifications", "{}")

        self.assertEqual(self.sent_actions(factory), {})

    def test_publish_does_not_wait_for_the_send(self):
        config = self.build_config(routes={"reviews": [{"channel": "ops"}]})
        manager, factory = self.build_manager(config)
        sender = factory.for_kind("telegram")
        sender.block = __import__("threading").Event()

        manager.publish("reviews", review_payload())

        self.assertTrue(wait_for(lambda: sender.call_count == 1))
        self.assertEqual(self.sent_actions(factory).get("discord", 0), 0)

        sender.release()
        self.assertTrue(manager.channel_service.wait_idle(5))


class TestManagerRouting(TestChannelManagerBase):
    def test_only_the_selected_channel_receives_content(self):
        config = self.build_config(routes={"reviews": [{"channel": "ops"}]})
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload())
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {"telegram": 1})
        sent = factory.for_kind("telegram").calls[-1]
        self.assertEqual(sent.action, ChannelAction.send_text)
        self.assertIn("Person", sent.text)
        self.assertIn("Front Door", sent.text)

    def test_unselected_channels_receive_nothing(self):
        config = self.build_config(
            routes={
                "reviews": [{"channel": "ops"}],
                "triggers": [{"channel": "chat"}],
            },
            triggers={
                "package": {
                    "data": "a package",
                    "actions": ["notification"],
                }
            },
        )
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload())
        manager.publish(
            "triggers",
            json.dumps(
                {
                    "name": "package",
                    "camera": "front_door",
                    "event_id": "event-1",
                    "type": "description",
                    "score": 0.9,
                }
            ),
        )
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {"telegram": 1, "discord": 1})
        self.assertEqual(factory.for_kind("signed_webhook").call_count, 0)

    def test_camera_route_replaces_the_global_route(self):
        config = self.build_config(
            routes={"reviews": [{"channel": "ops"}]},
            back_yard_routes={"reviews": [{"channel": "chat"}]},
        )
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload(camera="back_yard"))
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {"discord": 1})
        self.assertEqual(factory.for_kind("telegram").call_count, 0)

        manager.publish("reviews", review_payload(camera="front_door"))
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(factory.for_kind("telegram").call_count, 1)
        self.assertEqual(factory.for_kind("discord").call_count, 1)

    def test_camera_notifications_disabled_blocks_every_channel(self):
        config = self.build_config(
            routes={"reviews": [{"channel": "ops"}, {"channel": "chat"}]},
            front_door_notifications=False,
        )
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload(camera="front_door"))
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {})

    def test_suspended_camera_blocks_every_channel(self):
        config = self.build_config(
            routes={"reviews": [{"channel": "ops"}, {"channel": "chat"}]}
        )
        manager, factory = self.build_manager(config)
        manager.attach_dispatcher(
            SimpleNamespace(
                web_push_client=SimpleNamespace(
                    is_camera_suspended=lambda camera: camera == "front_door"
                )
            )
        )

        manager.publish("reviews", review_payload(camera="front_door"))
        manager.publish("reviews", review_payload(camera="back_yard"))
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {"telegram": 1, "discord": 1})

    def test_trigger_without_the_notification_action_is_not_routed(self):
        config = self.build_config(
            routes={"triggers": [{"channel": "ops"}]},
            triggers={"package": {"data": "a package", "actions": ["sub_label"]}},
        )
        manager, factory = self.build_manager(config)

        manager.publish(
            "triggers",
            json.dumps({"name": "package", "camera": "front_door", "score": 0.9}),
        )
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {})

    def test_notification_test_uses_the_global_gate(self):
        config = self.build_config(routes={"notification_test": [{"channel": "ops"}]})
        manager, factory = self.build_manager(config)

        manager.publish("notification_test", "Test notification")
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {"telegram": 1})
        self.assertEqual(
            factory.for_kind("telegram").calls[-1].text, "Test notification"
        )

    def test_notification_test_is_blocked_when_no_camera_has_notifications(self):
        config = self.build_config(
            routes={"notification_test": [{"channel": "ops"}]},
            front_door_notifications=False,
            back_yard_notifications=False,
        )
        config.notifications.enabled = False
        manager, factory = self.build_manager(config)

        manager.publish("notification_test", "Test notification")
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {})

    def test_other_event_types_are_routed_by_their_own_rules(self):
        config = self.build_config(
            routes={
                "watchlist_hit": [{"channel": "hook"}],
                "camera_monitoring": [{"channel": "chat"}],
            }
        )
        manager, factory = self.build_manager(config)

        manager.publish(
            "watchlist_hit",
            json.dumps(
                {
                    "target_id": "t1",
                    "target_name": "Alice",
                    "kind": "face",
                    "camera": "front_door",
                    "event_id": "event-1",
                    "object_id": "obj-1",
                    "value": "alice",
                    "score": 0.91,
                }
            ),
        )
        manager.publish(
            "camera_monitoring",
            json.dumps(
                {
                    "camera": "front_door",
                    "condition": "blocked",
                    "message": "The camera view is blocked",
                    "reasoning": "dark frame",
                    "job_id": "job-1",
                }
            ),
        )
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(
            self.sent_actions(factory), {"signed_webhook": 1, "discord": 1}
        )
        self.assertIn("Alice", factory.for_kind("signed_webhook").calls[-1].text)
        self.assertIn("blocked", factory.for_kind("discord").calls[-1].text)

    def test_undecodable_payload_is_ignored(self):
        config = self.build_config(routes={"reviews": [{"channel": "ops"}]})
        manager, factory = self.build_manager(config)

        manager.publish("reviews", "not json")
        manager.publish("reviews", json.dumps({"type": "new"}))

        self.assertEqual(self.sent_actions(factory), {})


class TestManagerCameraSelection(TestChannelManagerBase):
    def test_selection_narrows_the_routed_channels(self):
        config = self.build_config(
            routes={"reviews": [{"channel": "ops"}, {"channel": "chat"}]},
            front_door_channels=["ops"],
        )
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload(camera="front_door"))
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {"telegram": 1})
        self.assertEqual(factory.for_kind("discord").call_count, 0)

    def test_camera_without_a_selection_receives_every_routed_channel(self):
        config = self.build_config(
            routes={"reviews": [{"channel": "ops"}, {"channel": "chat"}]},
            front_door_channels=["ops"],
        )
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload(camera="back_yard"))
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {"telegram": 1, "discord": 1})

    def test_empty_selection_blocks_every_channel(self):
        config = self.build_config(
            routes={"reviews": [{"channel": "ops"}, {"channel": "chat"}]},
            front_door_channels=[],
        )
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload(camera="front_door"))
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {})

    def test_selection_does_not_change_a_camera_route(self):
        config = self.build_config(
            routes={"reviews": [{"channel": "ops"}]},
            front_door_routes={"reviews": [{"channel": "chat"}, {"channel": "hook"}]},
            front_door_channels=["hook"],
        )
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload(camera="front_door"))
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {"signed_webhook": 1})
        self.assertEqual(factory.for_kind("discord").call_count, 0)

    def test_notification_test_is_not_filtered_by_a_camera_selection(self):
        config = self.build_config(
            routes={"notification_test": [{"channel": "ops"}, {"channel": "chat"}]},
            front_door_channels=["ops"],
            back_yard_channels=[],
        )
        manager, factory = self.build_manager(config)

        manager.publish("notification_test", "Test notification")
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {"telegram": 1, "discord": 1})


class TestManagerAttachments(TestChannelManagerBase):
    def write_thumb(
        self, camera: str = "front_door", review_id: str = "review-1"
    ) -> str:
        directory = os.path.join(self.media_dir.name, "clips", "review")
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"thumb-{camera}-{review_id}.webp")
        with open(path, "wb") as file:
            file.write(b"thumbnail-bytes")
        return path

    def test_attachment_reuses_the_review_thumbnail_of_the_notification(self):
        thumb_path = self.write_thumb()
        config = self.build_config(
            routes={"reviews": [{"channel": "ops", "action": "send_attachment"}]}
        )
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload(thumb_path=thumb_path))
        self.assertTrue(manager.channel_service.wait_idle(5))

        sender = factory.for_kind("telegram")
        self.assertEqual(sender.call_count, 1)
        attachment = sender.calls[-1].attachment
        self.assertIsNotNone(attachment)
        self.assertEqual(attachment.data, b"thumbnail-bytes")
        self.assertEqual(attachment.filename, "thumb-front_door-review-1.webp")
        # the artifact is the one Web Push links to
        self.assertEqual(
            attachment.source,
            "review thumbnail file",
        )

    def test_missing_artifact_fails_the_delivery_with_a_readable_reason(self):
        missing = os.path.join(
            self.media_dir.name, "clips", "review", "thumb-front_door-missing.webp"
        )
        config = self.build_config(
            routes={"reviews": [{"channel": "ops", "action": "send_attachment"}]}
        )
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload(thumb_path=missing))
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {})
        status = manager.channel_service.status()["ops"]
        self.assertEqual(status["last_delivery"]["state"], "failed")
        self.assertIn("could not be read", status["last_delivery"]["reason"])

    def test_artifact_outside_the_media_directory_is_rejected(self):
        outside = os.path.join(self.media_dir.name, "..", "outside.webp")
        config = self.build_config(
            routes={"reviews": [{"channel": "ops", "action": "send_attachment"}]}
        )
        manager, factory = self.build_manager(config)

        manager.publish("reviews", review_payload(thumb_path=outside))
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {})
        reason = manager.channel_service.status()["ops"]["last_delivery"]["reason"]
        self.assertIn("outside the media directory", reason)

    def test_artifact_of_another_camera_is_rejected(self):
        thumb_path = self.write_thumb(camera="back_yard")
        config = self.build_config(
            routes={"reviews": [{"channel": "ops", "action": "send_attachment"}]}
        )
        manager, factory = self.build_manager(config)

        manager.publish(
            "reviews",
            review_payload(camera="front_door", thumb_path=thumb_path),
        )
        self.assertTrue(manager.channel_service.wait_idle(5))

        self.assertEqual(self.sent_actions(factory), {})
        reason = manager.channel_service.status()["ops"]["last_delivery"]["reason"]
        self.assertIn("belongs to camera 'back_yard'", reason)

    def test_event_attachment_uses_the_event_thumbnail(self):
        import base64

        event = SimpleNamespace(
            id="event-1",
            camera="front_door",
            thumbnail=base64.b64encode(b"event-thumbnail").decode("ascii"),
        )
        resolver = AttachmentResolver(
            self.build_config(),
            base_dir=self.media_dir.name,
            event_loader=lambda event_id: event if event_id == "event-1" else None,
        )
        config = self.build_config(
            routes={"triggers": [{"channel": "ops", "action": "send_attachment"}]},
            triggers={"package": {"data": "a package", "actions": ["notification"]}},
        )
        manager, factory = self.build_manager(config, attachment_resolver=resolver)

        manager.publish(
            "triggers",
            json.dumps(
                {
                    "name": "package",
                    "camera": "front_door",
                    "event_id": "event-1",
                    "type": "description",
                    "score": 0.9,
                }
            ),
        )
        self.assertTrue(manager.channel_service.wait_idle(5))

        sender = factory.for_kind("telegram")
        self.assertEqual(sender.call_count, 1)
        attachment = sender.calls[-1].attachment
        self.assertEqual(attachment.data, b"event-thumbnail")
        self.assertEqual(attachment.source, "event thumbnail")

    def test_role_without_camera_access_cannot_produce_an_attachment(self):
        thumb_path = self.write_thumb()
        config = self.build_config(
            routes={"reviews": [{"channel": "ops", "action": "send_attachment"}]}
        )
        config.auth.roles = {"admin": [], "restricted": ["back_yard"]}
        resolver = AttachmentResolver(config, base_dir=self.media_dir.name)
        manager, factory = self.build_manager(config, attachment_resolver=resolver)

        from myVision.notification_channels.actions import (
            AttachmentRequest,
            ChannelActionRequest,
        )

        result = manager.channel_service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.send_attachment,
                text="look",
                attachment_request=AttachmentRequest(
                    kind="review_path",
                    camera="front_door",
                    review_thumb_path=thumb_path,
                ),
                origin="admin",
            ),
            role="restricted",
        )

        self.assertFalse(result.accepted)
        self.assertIn("does not have access to camera 'front_door'", result.reason)
        self.assertEqual(self.sent_actions(factory), {})

    def test_admin_role_may_produce_the_same_attachment(self):
        thumb_path = self.write_thumb()
        config = self.build_config(
            routes={"reviews": [{"channel": "ops", "action": "send_attachment"}]}
        )
        resolver = AttachmentResolver(config, base_dir=self.media_dir.name)
        manager, factory = self.build_manager(config, attachment_resolver=resolver)

        from myVision.notification_channels.actions import (
            AttachmentRequest,
            ChannelActionRequest,
        )

        result = manager.channel_service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.send_attachment,
                text="look",
                attachment_request=AttachmentRequest(
                    kind="review_path",
                    camera="front_door",
                    review_thumb_path=thumb_path,
                ),
                origin="admin",
            ),
            role="admin",
        )

        self.assertTrue(result.accepted, result.reason)
        self.assertTrue(manager.channel_service.wait_idle(5))
        self.assertEqual(factory.for_kind("telegram").call_count, 1)


if __name__ == "__main__":
    unittest.main()
