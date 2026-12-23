"""Tests that keep the notification channel documentation in sync with the code."""

import re
import threading
import unittest
from pathlib import Path
from typing import Any

import ruamel.yaml

from myVision.config import FrigateConfig
from myVision.config.notification_channels import NotificationChannelConfig
from myVision.notification_channels.actions import (
    ChannelAction,
    ChannelActionRequest,
    DeliveryState,
)
from myVision.notification_channels.events import NOTIFICATION_EVENT_TYPES
from myVision.notification_channels.kinds import register_first_batch_kinds
from myVision.notification_channels.registry import list_kinds
from myVision.test.notification_channel_helpers import build_service, wait_for

DOC_PATH = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "docs"
    / "configuration"
    / "notification_channels.md"
)

YAML_BLOCK = re.compile(r"```yaml\n(.*?)```", re.DOTALL)

TELEGRAM_CREDENTIALS = {"bot_token": "123456:fake-token", "chat_id": "-100123"}

BASE_CONFIG: dict[str, Any] = {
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

# Fields of a channel whose documented default has to match the model default.
DOCUMENTED_DEFAULTS = (
    "enabled",
    "max_attempts",
    "queue_size",
    "retry_backoff_seconds",
    "max_backoff_seconds",
    "reference_cache_size",
)

STATUS_KEYS = (
    "available",
    "unavailable_reason",
    "pending",
    "queue_size",
    "last_delivery",
    "recent_deliveries",
)

DELIVERY_KEYS = ("state", "attempts", "reason", "message_reference")


def merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Return `base` with `override` merged into it, mapping by mapping."""
    result = dict(base)

    for key, value in override.items():
        current = result.get(key)

        if isinstance(value, dict) and isinstance(current, dict):
            result[key] = merge(current, value)
        else:
            result[key] = value

    return result


def text_request(channel: str, text: str = "hello") -> ChannelActionRequest:
    return ChannelActionRequest(
        channel=channel, action=ChannelAction.send_text, text=text
    )


class TestDocumentationExamples(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()
        self.doc = DOC_PATH.read_text(encoding="utf-8")

    def test_every_yaml_example_is_a_valid_configuration(self):
        blocks = YAML_BLOCK.findall(self.doc)
        self.assertGreaterEqual(len(blocks), 3)

        yaml = ruamel.yaml.YAML(typ="safe")
        # the examples build on each other, so every block is validated against
        # the configuration the blocks before it produced
        data = dict(BASE_CONFIG)

        for block in blocks:
            parsed = yaml.load(block)
            self.assertIsInstance(parsed, dict, block)
            data = merge(data, parsed)
            config = FrigateConfig(**data)
            self.assertIn("front_door", config.cameras)

    def test_doc_names_every_registered_kind(self):
        for kind in list_kinds():
            self.assertIn(f"`{kind.name}`", self.doc)

    def test_doc_names_every_event_type(self):
        for event_type in NOTIFICATION_EVENT_TYPES:
            self.assertIn(f"`{event_type}`", self.doc)

    def test_doc_names_every_delivery_state(self):
        for state in DeliveryState:
            self.assertIn(f"`{state.value}`", self.doc)

    def test_documented_defaults_match_the_model(self):
        for name in DOCUMENTED_DEFAULTS:
            default = NotificationChannelConfig.model_fields[name].default
            row = next(
                line for line in self.doc.splitlines() if line.startswith(f"| `{name}`")
            )
            expected = {str(default)}

            if isinstance(default, bool):
                expected.add(str(default).lower())
            elif isinstance(default, float):
                expected.add(str(int(default)))

            self.assertTrue(
                any(f"`{value}`" in row for value in expected),
                f"documented default of {name} does not match {default}",
            )


class TestDocumentedBehavior(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()
        self.doc = DOC_PATH.read_text(encoding="utf-8")

    def test_documented_status_keys_exist(self):
        service, factory = build_service(
            {"ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS}}
        )
        self.addCleanup(service.stop)

        self.assertTrue(service.submit(text_request("ops")).accepted)
        self.assertTrue(service.wait_idle(5))

        status = service.status()["ops"]

        for key in STATUS_KEYS:
            self.assertIn(key, status)
            self.assertIn(f"`{key}`", self.doc)

        for key in DELIVERY_KEYS:
            self.assertIn(key, status["last_delivery"])
            self.assertIn(f"`{key}`", self.doc)

        self.assertEqual(status["last_delivery"]["state"], "sent")

    def test_documented_queue_full_scenario_is_observable(self):
        self.assertIn("queue is full", self.doc)

        service, factory = build_service(
            {
                "ops": {
                    "kind": "telegram",
                    "credentials": TELEGRAM_CREDENTIALS,
                    "queue_size": 1,
                }
            }
        )
        self.addCleanup(service.stop)
        sender = factory.for_kind("telegram")
        sender.block = threading.Event()

        self.assertTrue(service.submit(text_request("ops", "first")).accepted)
        self.assertTrue(sender.entered.wait(5))
        self.assertFalse(service.submit(text_request("ops", "second")).accepted)

        last = service.status()["ops"]["last_delivery"]
        self.assertEqual(last["state"], "failed")
        self.assertIn("queue is full", last["reason"])

        sender.release()
        self.assertTrue(service.wait_idle(5))

    def test_documented_retry_exhaustion_scenario_is_observable(self):
        self.assertIn("`max_attempts`", self.doc)
        self.assertIn("`retry_backoff_seconds`", self.doc)
        self.assertIn("`max_backoff_seconds`", self.doc)

        service, factory = build_service(
            {
                "ops": {
                    "kind": "telegram",
                    "credentials": TELEGRAM_CREDENTIALS,
                    "max_attempts": 2,
                    "retry_backoff_seconds": 0.02,
                    "max_backoff_seconds": 0.05,
                }
            }
        )
        self.addCleanup(service.stop)
        sender = factory.for_kind("telegram")
        sender.failures_remaining = 10
        sender.failure_reason = "platform rejected the request"

        self.assertTrue(service.submit(text_request("ops")).accepted)
        self.assertTrue(service.wait_idle(10))

        last = service.status()["ops"]["last_delivery"]
        self.assertEqual(last["state"], "failed")
        self.assertEqual(last["attempts"], 2)
        self.assertIn("platform rejected the request", last["reason"])
        self.assertEqual(sender.call_count, 2)

    def test_documented_unavailable_scenario_is_observable(self):
        service, factory = build_service(
            {
                "ops": {
                    "kind": "telegram",
                    "credentials": {"chat_id": "-100123"},
                }
            }
        )
        self.addCleanup(service.stop)

        status = service.status()["ops"]
        self.assertFalse(status["available"])
        self.assertIn("bot_token", status["unavailable_reason"])

        result = service.submit(text_request("ops"))
        self.assertFalse(result.accepted)
        self.assertIn("bot_token", result.reason)
        self.assertEqual(factory.created, [])
        self.assertTrue(wait_for(lambda: service.status()["ops"]["pending"] == 0))


if __name__ == "__main__":
    unittest.main()
