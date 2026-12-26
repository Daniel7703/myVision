"""Tests for the notification channel config section, validation and routing."""

import unittest

from pydantic import ValidationError

from myVision.config import FrigateConfig
from myVision.config.notification_channels import redact_notification_channels
from myVision.notification_channels.actions import ChannelAction
from myVision.notification_channels.registry import (
    AttachmentLimits,
    ChannelKind,
    CredentialField,
    CredentialType,
    FailureSemantics,
    PlatformRequirements,
    register_kind,
    unregister_kind,
)
from myVision.test.notification_channel_helpers import build_service

SECRET = "SUPERSECRETTOKEN"

BASE_CONFIG = {
    "mqtt": {"host": "mqtt"},
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
    },
}

TELEGRAM_CHANNEL = {
    "kind": "telegram",
    "credentials": {"bot_token": SECRET, "chat_id": "-100123"},
}

DISCORD_CHANNEL = {
    "kind": "discord",
    "credentials": {"webhook_url": "https://discord.invalid/api/webhooks/1/fake"},
}

INBOUND_BLOCK = {"enabled": True, "allowed_senders": ["12345"]}


def config_with(**overrides) -> dict:
    """Return a copy of the base config with the given top-level sections."""
    data = {key: value for key, value in BASE_CONFIG.items()}
    data["cameras"] = {
        name: dict(camera) for name, camera in BASE_CONFIG["cameras"].items()
    }

    for key, value in overrides.items():
        if key == "camera_routes":
            for camera in data["cameras"].values():
                camera["notification_routes"] = value
        elif key == "camera_channels":
            for camera in data["cameras"].values():
                camera["notifications"] = {"channels": value}
        else:
            data[key] = value

    return data


def text_only_test_kind() -> ChannelKind:
    """Return a kind that declares no attachment support."""
    return ChannelKind(
        name="text_only_test_kind",
        description="Test kind that only sends text",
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
        platform_requirements=PlatformRequirements(required_components=()),
        failure_semantics=FailureSemantics(summary="Test only"),
        attachment_limits=AttachmentLimits(
            max_size_bytes=1024, formats=frozenset({"jpg"})
        ),
    )


class TestChannelConfigDefaults(unittest.TestCase):
    def test_default_config_has_an_empty_channel_layer(self):
        config = FrigateConfig(**config_with())

        self.assertEqual(config.notification_channels.channels, {})
        self.assertIsNone(config.notification_channels.routes.reviews)
        self.assertIsNone(config.notification_channels.routes.triggers)
        self.assertIsNone(config.notification_channels.routes.watchlist_hit)
        self.assertIsNone(config.notification_channels.routes.camera_monitoring)
        self.assertIsNone(config.notification_channels.routes.notification_test)
        self.assertIsNone(config.cameras["front_door"].notification_routes.reviews)

    def test_unconfigured_channel_layer_produces_no_channels(self):
        config = FrigateConfig(**config_with())
        service, factory = build_service({}, config=config)
        self.addCleanup(service.stop)

        self.assertEqual(service.channel_names, ())
        self.assertEqual(service.status(), {})
        self.assertEqual(factory.created, [])

    def test_channel_and_routes_parse(self):
        config = FrigateConfig(
            **config_with(
                notification_channels={
                    "channels": {"ops": TELEGRAM_CHANNEL},
                    "routes": {"reviews": [{"channel": "ops"}]},
                },
                camera_routes={"triggers": [{"channel": "ops", "action": "send_text"}]},
            )
        )

        channel = config.notification_channels.channels["ops"]
        self.assertEqual(channel.kind, "telegram")
        self.assertTrue(channel.enabled)
        self.assertEqual(channel.credentials["bot_token"], SECRET)
        self.assertEqual(channel.max_attempts, 3)
        self.assertEqual(channel.queue_size, 32)

        rule = config.notification_channels.routes.reviews[0]
        self.assertEqual(rule.channel, "ops")
        self.assertEqual(rule.action, ChannelAction.send_text)
        self.assertEqual(rule.target, "")

        camera_rule = config.cameras["front_door"].notification_routes.triggers[0]
        self.assertEqual(camera_rule.channel, "ops")

    def test_every_channel_field_is_optional(self):
        config = FrigateConfig(
            **config_with(
                notification_channels={"channels": {"ops": {"kind": "telegram"}}}
            )
        )

        channel = config.notification_channels.channels["ops"]
        self.assertEqual(channel.credentials, {})
        self.assertTrue(channel.enabled)
        self.assertEqual(channel.max_attempts, 3)
        self.assertEqual(channel.queue_size, 32)
        self.assertEqual(channel.retry_backoff_seconds, 2.0)
        self.assertEqual(channel.max_backoff_seconds, 60.0)
        self.assertEqual(channel.reference_cache_size, 100)


class TestCredentialValidation(unittest.TestCase):
    def assert_rejected(self, data: dict, expected: str) -> ValidationError:
        with self.assertRaises(ValidationError) as context:
            FrigateConfig(**data)

        error = context.exception
        message = str(error)
        self.assertIn(expected, message)
        self.assertNotIn(SECRET, message)
        self.assertNotIn(SECRET, repr(error.errors()))
        return error

    def test_credential_type_mismatch_is_rejected_with_the_field(self):
        data = config_with(
            notification_channels={
                "channels": {
                    "ops": {
                        "kind": "telegram",
                        "credentials": {"bot_token": SECRET, "chat_id": 12345},
                    }
                }
            }
        )

        error = self.assert_rejected(data, "credential 'chat_id' must be a string")
        self.assertIn(
            "notification_channels.channels.ops.credentials.chat_id", str(error)
        )

    def test_undeclared_credential_field_is_rejected(self):
        data = config_with(
            notification_channels={
                "channels": {
                    "ops": {
                        "kind": "telegram",
                        "credentials": {
                            "bot_token": SECRET,
                            "chat_id": "-100",
                            "not_declared": "value",
                        },
                    }
                }
            }
        )

        self.assert_rejected(data, "credential 'not_declared' is not declared")

    def test_unknown_kind_is_rejected(self):
        data = config_with(
            notification_channels={
                "channels": {"ops": {"kind": "carrier_pigeon", "credentials": {}}}
            }
        )

        self.assert_rejected(data, "unknown kind 'carrier_pigeon'")

    def test_missing_required_credential_leaves_the_channel_unavailable(self):
        config = FrigateConfig(
            **config_with(
                notification_channels={
                    "channels": {
                        "ops": {"kind": "telegram", "credentials": {"chat_id": "-100"}}
                    }
                }
            )
        )
        service, factory = build_service({}, config=config)
        self.addCleanup(service.stop)

        status = service.status()["ops"]
        self.assertFalse(status["available"])
        self.assertIn("bot_token", status["unavailable_reason"])
        self.assertEqual(factory.created, [])

    def test_optional_credential_can_be_omitted(self):
        config = FrigateConfig(
            **config_with(notification_channels={"channels": {"ops": TELEGRAM_CHANNEL}})
        )
        service, factory = build_service({}, config=config)
        self.addCleanup(service.stop)

        self.assertTrue(service.status()["ops"]["available"])

        result = service.submit(
            _text_request("ops"),
        )
        self.assertTrue(result.accepted)
        self.assertTrue(service.wait_idle(5))
        self.assertEqual(factory.for_kind("telegram").call_count, 1)

    def test_optional_credential_is_used_when_configured(self):
        config = FrigateConfig(
            **config_with(
                notification_channels={
                    "channels": {
                        "ops": {
                            "kind": "telegram",
                            "credentials": {
                                "bot_token": SECRET,
                                "chat_id": "-100",
                                "message_thread_id": 7,
                            },
                        }
                    }
                }
            )
        )
        service, factory = build_service({}, config=config)
        self.addCleanup(service.stop)

        self.assertTrue(service.status()["ops"]["available"])
        self.assertTrue(service.submit(_text_request("ops")).accepted)
        self.assertTrue(service.wait_idle(5))
        self.assertEqual(factory.for_kind("telegram").call_count, 1)


class TestRouteValidation(unittest.TestCase):
    def setUp(self):
        register_kind(text_only_test_kind())
        self.addCleanup(unregister_kind, "text_only_test_kind")

    def assert_rejected(self, data: dict, expected: str) -> ValidationError:
        with self.assertRaises(ValidationError) as context:
            FrigateConfig(**data)

        error = context.exception
        message = str(error)
        self.assertIn(expected, message)
        self.assertNotIn(SECRET, message)
        self.assertNotIn(SECRET, repr(error.errors()))
        return error

    def test_unknown_channel_in_a_route_is_rejected(self):
        data = config_with(
            notification_channels={
                "channels": {"ops": TELEGRAM_CHANNEL},
                "routes": {"reviews": [{"channel": "ghost"}]},
            }
        )

        self.assert_rejected(data, "references unknown channel 'ghost'")

    def test_unknown_channel_in_a_camera_route_is_rejected(self):
        data = config_with(
            notification_channels={"channels": {"ops": TELEGRAM_CHANNEL}},
            camera_routes={"reviews": [{"channel": "ghost"}]},
        )

        error = self.assert_rejected(data, "references unknown channel 'ghost'")
        self.assertIn(
            "cameras.front_door.notification_routes.reviews.0.channel", str(error)
        )

    def test_unknown_event_type_is_rejected(self):
        data = config_with(
            notification_channels={
                "channels": {"ops": TELEGRAM_CHANNEL},
                "routes": {"not_an_event": [{"channel": "ops"}]},
            }
        )

        self.assert_rejected(data, "unknown event type 'not_an_event'")

    def test_action_the_channel_does_not_declare_is_rejected(self):
        data = config_with(
            notification_channels={
                "channels": {
                    "ops": {
                        "kind": "text_only_test_kind",
                        "credentials": {"token": SECRET},
                    }
                },
                "routes": {
                    "reviews": [{"channel": "ops", "action": "send_attachment"}]
                },
            }
        )

        error = self.assert_rejected(data, "does not support action 'send_attachment'")
        self.assertIn("notification_channels.routes.reviews.0.action", str(error))

    def test_route_action_outside_the_pipeline_contract_is_rejected(self):
        data = config_with(
            notification_channels={
                "channels": {"ops": TELEGRAM_CHANNEL},
                "routes": {"reviews": [{"channel": "ops", "action": "reply"}]},
            }
        )

        self.assert_rejected(data, "which a notification route cannot use")

    def test_camera_rules_replace_the_global_rules(self):
        from myVision.config.notification_channels import resolve_route_rules

        config = FrigateConfig(
            **config_with(
                notification_channels={
                    "channels": {
                        "ops": TELEGRAM_CHANNEL,
                        "chat": {
                            "kind": "telegram",
                            "credentials": {"bot_token": SECRET, "chat_id": "-1"},
                        },
                    },
                    "routes": {"reviews": [{"channel": "ops"}]},
                },
                camera_routes={"reviews": [{"channel": "chat"}]},
            )
        )

        global_routes = config.notification_channels.routes
        camera_routes = config.cameras["front_door"].notification_routes

        camera_rules = resolve_route_rules("reviews", camera_routes, global_routes)
        self.assertEqual([rule.channel for rule in camera_rules], ["chat"])

        # an event type the camera does not route falls back to the global rules
        trigger_rules = resolve_route_rules("triggers", camera_routes, global_routes)
        self.assertEqual(trigger_rules, [])

    def test_empty_camera_rule_list_selects_no_channel(self):
        from myVision.config.notification_channels import resolve_route_rules

        config = FrigateConfig(
            **config_with(
                notification_channels={
                    "channels": {"ops": TELEGRAM_CHANNEL},
                    "routes": {"reviews": [{"channel": "ops"}]},
                },
                camera_routes={"reviews": []},
            )
        )

        rules = resolve_route_rules(
            "reviews",
            config.cameras["front_door"].notification_routes,
            config.notification_channels.routes,
        )
        self.assertEqual(rules, [])

    def test_global_rules_apply_without_camera_rules(self):
        from myVision.config.notification_channels import resolve_route_rules

        config = FrigateConfig(
            **config_with(
                notification_channels={
                    "channels": {"ops": TELEGRAM_CHANNEL},
                    "routes": {"reviews": [{"channel": "ops"}]},
                }
            )
        )

        rules = resolve_route_rules(
            "reviews",
            config.cameras["front_door"].notification_routes,
            config.notification_channels.routes,
        )
        self.assertEqual([rule.channel for rule in rules], ["ops"])


class TestCameraChannelSelection(unittest.TestCase):
    def assert_rejected(self, data: dict, expected: str) -> ValidationError:
        with self.assertRaises(ValidationError) as context:
            FrigateConfig(**data)

        error = context.exception
        message = str(error)
        self.assertIn(expected, message)
        self.assertNotIn(SECRET, message)
        self.assertNotIn(SECRET, repr(error.errors()))
        return error

    def test_unset_camera_selection_stays_unset(self):
        config = FrigateConfig(
            **config_with(notification_channels={"channels": {"ops": TELEGRAM_CHANNEL}})
        )

        self.assertIsNone(config.cameras["front_door"].notifications.channels)

    def test_selection_of_a_defined_channel_and_the_reserved_name_is_kept(self):
        config = FrigateConfig(
            **config_with(
                notification_channels={"channels": {"ops": TELEGRAM_CHANNEL}},
                camera_channels=["ops", "web_push"],
            )
        )

        self.assertEqual(
            config.cameras["front_door"].notifications.channels, ["ops", "web_push"]
        )

    def test_unknown_channel_in_a_camera_selection_is_rejected(self):
        data = config_with(
            notification_channels={"channels": {"ops": TELEGRAM_CHANNEL}},
            camera_channels=["ghost"],
        )

        error = self.assert_rejected(data, "references unknown channel 'ghost'")
        self.assertIn("cameras.front_door.notifications.channels.0", str(error))
        self.assertIn("reserved names: web_push", str(error))

    def test_unknown_channel_in_a_selection_without_channels_is_rejected(self):
        data = config_with(camera_channels=["web_push", "ops"])

        self.assert_rejected(data, "references unknown channel 'ops'")


class TestInboundValidation(unittest.TestCase):
    def assert_rejected(self, data: dict, expected: str) -> ValidationError:
        with self.assertRaises(ValidationError) as context:
            FrigateConfig(**data)

        error = context.exception
        message = str(error)
        self.assertIn(expected, message)
        self.assertNotIn(SECRET, message)
        self.assertNotIn(SECRET, repr(error.errors()))
        return error

    def channel(self, **overrides) -> dict:
        return {**TELEGRAM_CHANNEL, **overrides}

    def test_inbound_is_disabled_by_default(self):
        config = FrigateConfig(
            **config_with(notification_channels={"channels": {"ops": TELEGRAM_CHANNEL}})
        )

        inbound = config.notification_channels.channels["ops"].inbound
        self.assertFalse(inbound.enabled)
        self.assertEqual(inbound.allowed_senders, [])

    def test_inbound_of_a_supporting_kind_is_accepted(self):
        config = FrigateConfig(
            **config_with(
                notification_channels={
                    "channels": {"ops": self.channel(inbound=INBOUND_BLOCK)}
                }
            )
        )

        inbound = config.notification_channels.channels["ops"].inbound
        self.assertTrue(inbound.enabled)
        self.assertEqual(inbound.allowed_senders, ["12345"])

    def test_inbound_of_an_unsupported_kind_is_rejected(self):
        data = config_with(
            notification_channels={
                "channels": {"chat": {**DISCORD_CHANNEL, "inbound": INBOUND_BLOCK}}
            }
        )

        error = self.assert_rejected(data, "kind 'discord' does not support inbound")
        self.assertIn("notification_channels.channels.chat.inbound.enabled", str(error))

    def test_inbound_without_a_sender_allowlist_is_rejected(self):
        for senders in ([], ["  "]):
            with self.subTest(senders=senders):
                data = config_with(
                    notification_channels={
                        "channels": {
                            "ops": self.channel(
                                inbound={"enabled": True, "allowed_senders": senders}
                            )
                        }
                    }
                )

                self.assert_rejected(data, "without a sender allowlist")

    def test_inbound_without_a_required_credential_is_rejected(self):
        data = config_with(
            notification_channels={
                "channels": {
                    "ops": {
                        "kind": "telegram",
                        "credentials": {"chat_id": "-100123"},
                        "inbound": INBOUND_BLOCK,
                    }
                }
            }
        )

        error = self.assert_rejected(
            data, "requires credential(s) that are not configured: bot_token"
        )
        self.assertIn("notification_channels.channels.ops.inbound.enabled", str(error))

    def test_inbound_block_never_holds_a_credential(self):
        config = FrigateConfig(
            **config_with(
                notification_channels={
                    "channels": {"ops": self.channel(inbound=INBOUND_BLOCK)}
                }
            )
        )

        section = config.notification_channels.model_dump(mode="json")
        redact_notification_channels(section)

        self.assertEqual(
            section["channels"]["ops"]["inbound"],
            {"enabled": True, "allowed_senders": ["12345"]},
        )
        self.assertNotIn(SECRET, repr(section))

    def test_credential_pasted_into_the_inbound_block_is_rejected(self):
        data = config_with(
            notification_channels={
                "channels": {
                    "ops": self.channel(inbound={**INBOUND_BLOCK, "bot_token": SECRET})
                }
            }
        )

        self.assert_rejected(data, "Extra inputs are not permitted")


def _text_request(channel: str):
    from myVision.notification_channels.actions import ChannelActionRequest

    return ChannelActionRequest(
        channel=channel, action=ChannelAction.send_text, text="hello"
    )


if __name__ == "__main__":
    unittest.main()
