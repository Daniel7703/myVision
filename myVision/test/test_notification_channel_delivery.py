"""Tests for per-channel queues, delivery states, bounded retries and isolation."""

import threading
import time
import unittest

from myVision.notification_channels.actions import (
    ChannelAction,
    ChannelActionRequest,
    DeliveryState,
)
from myVision.notification_channels.kinds import register_first_batch_kinds
from myVision.test.notification_channel_helpers import build_service, wait_for

TELEGRAM_CREDENTIALS = {"bot_token": "123456:fake-token", "chat_id": "-100123"}
DISCORD_CREDENTIALS = {"webhook_url": "https://discord.invalid/api/webhooks/1/fake"}

FAST_RETRY = {"retry_backoff_seconds": 0.02, "max_backoff_seconds": 0.05}


def text_request(channel: str, text: str = "hello") -> ChannelActionRequest:
    return ChannelActionRequest(
        channel=channel, action=ChannelAction.send_text, text=text
    )


class TestChannelQueues(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()

    def test_every_channel_owns_a_worker_thread(self):
        service, _ = build_service(
            {
                "ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS},
                "chat": {"kind": "discord", "credentials": DISCORD_CREDENTIALS},
            }
        )
        self.addCleanup(service.stop)

        names = {thread.name for thread in threading.enumerate()}
        self.assertIn("notification-channel-ops", names)
        self.assertIn("notification-channel-chat", names)

        service.stop()

        self.assertTrue(
            wait_for(
                lambda: (
                    not any(
                        thread.name.startswith("notification-channel-")
                        for thread in threading.enumerate()
                    )
                )
            )
        )

    def test_submit_returns_before_the_send_completes(self):
        service, factory = build_service(
            {"ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS}}
        )
        self.addCleanup(service.stop)
        sender = factory.for_kind("telegram")
        sender.block = threading.Event()

        started = time.monotonic()
        result = service.submit(text_request("ops"))
        elapsed = time.monotonic() - started

        self.assertTrue(result.accepted)
        self.assertEqual(result.state, DeliveryState.queued)
        self.assertLess(elapsed, 2.0)
        self.assertTrue(sender.entered.wait(5))

        # the publisher is free while the send is still running
        self.assertEqual(service.status()["ops"]["pending"], 1)

        sender.release()
        self.assertTrue(service.wait_idle(5))
        self.assertEqual(service.status()["ops"]["last_delivery"]["state"], "sent")

    def test_full_queue_rejects_with_a_readable_reason(self):
        service, factory = build_service(
            {
                "ops": {
                    "kind": "telegram",
                    "credentials": TELEGRAM_CREDENTIALS,
                    "queue_size": 2,
                }
            }
        )
        self.addCleanup(service.stop)
        sender = factory.for_kind("telegram")
        sender.block = threading.Event()

        self.assertTrue(service.submit(text_request("ops", "first")).accepted)
        self.assertTrue(sender.entered.wait(5))
        self.assertTrue(service.submit(text_request("ops", "second")).accepted)

        started = time.monotonic()
        rejected = service.submit(text_request("ops", "third"))
        elapsed = time.monotonic() - started

        self.assertFalse(rejected.accepted)
        self.assertEqual(rejected.state, DeliveryState.failed)
        self.assertIn("queue is full", rejected.reason)
        self.assertIn("2 pending deliveries", rejected.reason)
        self.assertLess(elapsed, 2.0)
        self.assertEqual(sender.call_count, 1)

        status = service.status()["ops"]
        self.assertEqual(status["queue_size"], 2)
        self.assertEqual(status["pending"], 2)
        self.assertEqual(status["last_delivery"]["state"], "failed")
        self.assertEqual(status["last_delivery"]["action"], "send_text")

        sender.release()
        self.assertTrue(service.wait_idle(5))
        self.assertEqual(sender.call_count, 2)

    def test_rejected_delivery_is_never_sent(self):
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

        sender.release()
        self.assertTrue(service.wait_idle(5))
        self.assertEqual(sender.call_count, 1)


class TestDeliveryStates(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()

    def test_state_moves_from_queued_to_sent(self):
        service, factory = build_service(
            {"ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS}}
        )
        self.addCleanup(service.stop)
        sender = factory.for_kind("telegram")
        sender.block = threading.Event()

        result = service.submit(text_request("ops"))
        self.assertEqual(result.state, DeliveryState.queued)
        self.assertEqual(service.status()["ops"]["last_delivery"]["state"], "queued")

        sender.release()
        self.assertTrue(service.wait_idle(5))

        last = service.status()["ops"]["last_delivery"]
        self.assertEqual(last["state"], "sent")
        self.assertEqual(last["attempts"], 1)
        self.assertIsNone(last["reason"])
        self.assertTrue(last["message_reference"])

    def test_failed_send_is_retried_and_can_succeed(self):
        service, factory = build_service(
            {
                "ops": {
                    "kind": "telegram",
                    "credentials": TELEGRAM_CREDENTIALS,
                    "max_attempts": 3,
                    **FAST_RETRY,
                }
            }
        )
        self.addCleanup(service.stop)
        sender = factory.for_kind("telegram")
        sender.failures_remaining = 1
        sender.failure_reason = "platform unavailable"

        self.assertTrue(service.submit(text_request("ops")).accepted)
        self.assertTrue(
            wait_for(
                lambda: service.status()["ops"]["last_delivery"]["state"] == "retrying"
            )
        )

        retrying = service.status()["ops"]["last_delivery"]
        self.assertEqual(retrying["state"], "retrying")
        self.assertIn("platform unavailable", retrying["reason"])

        self.assertTrue(service.wait_idle(5))
        last = service.status()["ops"]["last_delivery"]
        self.assertEqual(last["state"], "sent")
        self.assertEqual(last["attempts"], 2)
        self.assertEqual(sender.call_count, 2)

    def test_exhausted_retries_end_in_a_terminal_failure(self):
        service, factory = build_service(
            {
                "ops": {
                    "kind": "telegram",
                    "credentials": TELEGRAM_CREDENTIALS,
                    "max_attempts": 3,
                    **FAST_RETRY,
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
        self.assertEqual(last["attempts"], 3)
        self.assertIn("platform rejected the request", last["reason"])
        self.assertEqual(sender.call_count, 3)

        # the terminal state is not retried again
        time.sleep(0.3)
        self.assertEqual(sender.call_count, 3)
        self.assertEqual(service.status()["ops"]["pending"], 0)

    def test_attempt_limit_is_configurable(self):
        service, factory = build_service(
            {
                "ops": {
                    "kind": "telegram",
                    "credentials": TELEGRAM_CREDENTIALS,
                    "max_attempts": 1,
                    **FAST_RETRY,
                }
            }
        )
        self.addCleanup(service.stop)
        sender = factory.for_kind("telegram")
        sender.failures_remaining = 5

        self.assertTrue(service.submit(text_request("ops")).accepted)
        self.assertTrue(service.wait_idle(5))

        self.assertEqual(sender.call_count, 1)
        self.assertEqual(service.status()["ops"]["last_delivery"]["attempts"], 1)
        self.assertEqual(service.status()["ops"]["last_delivery"]["state"], "failed")

    def test_recent_deliveries_are_reported(self):
        service, factory = build_service(
            {"ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS}}
        )
        self.addCleanup(service.stop)

        for index in range(3):
            self.assertTrue(
                service.submit(text_request("ops", f"message {index}")).accepted
            )

        self.assertTrue(service.wait_idle(5))

        status = service.status()["ops"]
        self.assertEqual(len(status["recent_deliveries"]), 3)
        self.assertEqual(
            [record["state"] for record in status["recent_deliveries"]],
            ["sent", "sent", "sent"],
        )


class TestChannelIsolation(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()

    def test_slow_channel_does_not_block_another_channel(self):
        service, factory = build_service(
            {
                "slow": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS},
                "fast": {"kind": "discord", "credentials": DISCORD_CREDENTIALS},
            }
        )
        self.addCleanup(service.stop)

        slow = factory.for_kind("telegram")
        slow.block = threading.Event()
        fast = factory.for_kind("discord")

        self.assertTrue(service.submit(text_request("slow")).accepted)
        self.assertTrue(slow.entered.wait(5))

        started = time.monotonic()
        self.assertTrue(service.submit(text_request("fast")).accepted)
        self.assertTrue(
            wait_for(
                lambda: service.status()["fast"]["last_delivery"]["state"] == "sent"
            )
        )
        elapsed = time.monotonic() - started

        self.assertEqual(fast.call_count, 1)
        self.assertLess(elapsed, 2.0)
        # the slow channel is still waiting for its platform
        self.assertEqual(service.status()["slow"]["pending"], 1)

        slow.release()
        self.assertTrue(service.wait_idle(5))

    def test_failing_channel_does_not_block_the_publisher(self):
        service, factory = build_service(
            {
                "broken": {
                    "kind": "telegram",
                    "credentials": TELEGRAM_CREDENTIALS,
                    "max_attempts": 2,
                    **FAST_RETRY,
                },
                "ok": {"kind": "discord", "credentials": DISCORD_CREDENTIALS},
            }
        )
        self.addCleanup(service.stop)
        factory.for_kind("telegram").failures_remaining = 10

        started = time.monotonic()
        results = [
            service.submit(text_request("broken")),
            service.submit(text_request("ok")),
            service.submit(text_request("broken")),
        ]
        elapsed = time.monotonic() - started

        self.assertTrue(all(result.accepted for result in results))
        self.assertLess(elapsed, 2.0)
        self.assertTrue(service.wait_idle(10))

        self.assertEqual(service.status()["ok"]["last_delivery"]["state"], "sent")
        self.assertEqual(service.status()["broken"]["last_delivery"]["state"], "failed")

    def test_one_channel_queue_does_not_affect_another(self):
        service, factory = build_service(
            {
                "tiny": {
                    "kind": "telegram",
                    "credentials": TELEGRAM_CREDENTIALS,
                    "queue_size": 1,
                },
                "roomy": {"kind": "discord", "credentials": DISCORD_CREDENTIALS},
            }
        )
        self.addCleanup(service.stop)
        factory.for_kind("telegram").block = threading.Event()

        self.assertTrue(service.submit(text_request("tiny", "first")).accepted)
        self.assertTrue(factory.for_kind("telegram").entered.wait(5))
        self.assertFalse(service.submit(text_request("tiny", "second")).accepted)

        for index in range(3):
            self.assertTrue(
                service.submit(text_request("roomy", f"message {index}")).accepted
            )

        self.assertTrue(wait_for(lambda: factory.for_kind("discord").call_count == 3))

        factory.for_kind("telegram").release()
        self.assertTrue(service.wait_idle(5))

    def test_stopping_a_service_releases_every_worker(self):
        service, factory = build_service(
            {
                "ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS},
                "chat": {"kind": "discord", "credentials": DISCORD_CREDENTIALS},
            }
        )

        service.stop()

        self.assertTrue(
            wait_for(
                lambda: (
                    not any(
                        thread.name.startswith("notification-channel-")
                        for thread in threading.enumerate()
                    )
                )
            )
        )
        self.assertTrue(all(sender.closed for sender in factory.senders.values()))


if __name__ == "__main__":
    unittest.main()
