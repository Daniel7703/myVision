"""Tests that channel credentials never reach logs, reasons or status output."""

import logging
import unittest

import requests

from myVision.notification_channels.actions import (
    ChannelAction,
    ChannelActionRequest,
)
from myVision.notification_channels.errors import ChannelSendError
from myVision.notification_channels.kinds import register_first_batch_kinds
from myVision.notification_channels.redaction import (
    CREDENTIAL_PLACEHOLDER,
    CredentialRedactingFilter,
    CredentialRedactor,
    install_log_redaction,
    remove_log_redaction,
)
from myVision.notification_channels.registry import get_kind
from myVision.notification_channels.senders import (
    DiscordSender,
    SignedWebhookSender,
    TelegramSender,
)
from myVision.test.notification_channel_helpers import build_service, wait_for

BOT_TOKEN = "123456789:SUPERSECRETBOTTOKEN"
CHAT_ID = "-1009876543210"
WEBHOOK_URL = "https://discord.invalid/api/webhooks/1/SUPERSECRETWEBHOOK"
SIGNING_SECRET = "SUPERSECRETSIGNINGSECRET"
WEBHOOK_TARGET = "https://hooks.invalid/frigate?token=SUPERSECRETTARGETTOKEN"


class StubResponse:
    def __init__(self, status_code: int = 200, body: dict | None = None) -> None:
        self.status_code = status_code
        self._body = body if body is not None else {}

    def json(self) -> dict:
        return self._body


class StubSession:
    """Session that records requests and returns a canned answer."""

    def __init__(
        self, response: StubResponse | None = None, error: Exception | None = None
    ) -> None:
        self.response = response or StubResponse()
        self.error = error
        self.requests: list[tuple[str, str, dict]] = []
        self.closed = False

    def request(self, method: str, url: str, **kwargs):
        self.requests.append((method, url, kwargs))

        if self.error is not None:
            raise self.error

        return self.response

    def close(self) -> None:
        self.closed = True


class TestCredentialRedactor(unittest.TestCase):
    def test_known_values_are_replaced(self):
        redactor = CredentialRedactor([BOT_TOKEN, CHAT_ID, 12345])

        text = f"failed to reach chat {CHAT_ID} with token {BOT_TOKEN}"
        scrubbed = redactor.scrub(text)

        self.assertNotIn(BOT_TOKEN, scrubbed)
        self.assertNotIn(CHAT_ID, scrubbed)
        self.assertIn(CREDENTIAL_PLACEHOLDER, scrubbed)

    def test_longest_value_is_replaced_as_a_whole(self):
        redactor = CredentialRedactor(["abcd", "abcdefgh"])

        self.assertEqual(
            redactor.scrub("value abcdefgh here"),
            f"value {CREDENTIAL_PLACEHOLDER} here",
        )

    def test_short_and_non_string_values_are_ignored(self):
        redactor = CredentialRedactor(["ab", 42, None])

        self.assertEqual(redactor.scrub("ab 42 None"), "ab 42 None")

    def test_log_filter_scrubs_message_and_arguments(self):
        redactor = CredentialRedactor([BOT_TOKEN])
        log_filter = CredentialRedactingFilter(redactor)
        record = logging.LogRecord(
            name="myVision.notification_channels.test",
            level=logging.WARNING,
            pathname=__file__,
            lineno=1,
            msg=f"request failed for {BOT_TOKEN}",
            args=({"token": BOT_TOKEN},),
            exc_info=None,
        )

        self.assertTrue(log_filter.filter(record))
        self.assertNotIn(BOT_TOKEN, record.getMessage())
        self.assertNotIn(BOT_TOKEN, str(record.args))

    def test_installed_filters_can_be_removed(self):
        redactor = CredentialRedactor([BOT_TOKEN])
        installed = install_log_redaction(redactor)

        try:
            logger = logging.getLogger("myVision.notification_channels.delivery")
            self.assertTrue(
                any(
                    isinstance(log_filter, CredentialRedactingFilter)
                    for log_filter in logger.filters
                )
            )
        finally:
            remove_log_redaction(installed)

        logger = logging.getLogger("myVision.notification_channels.delivery")
        self.assertFalse(
            any(
                isinstance(log_filter, CredentialRedactingFilter)
                for log_filter in logger.filters
            )
        )


class TestSendersDoNotLeakCredentials(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()

    def test_telegram_request_failure_hides_the_token(self):
        session = StubSession(
            error=requests.ConnectionError(
                f"HTTPSConnectionPool: failed for url https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
            )
        )
        sender = TelegramSender(
            get_kind("telegram"),
            {"bot_token": BOT_TOKEN, "chat_id": CHAT_ID},
            session_factory=lambda: session,
        )

        from myVision.notification_channels.senders import OutgoingAction

        with self.assertNoLogs("myVision.notification_channels", level="DEBUG"):
            with self.assertRaises(ChannelSendError) as context:
                sender.perform(
                    OutgoingAction(
                        action=ChannelAction.send_text, target="", text="hello"
                    )
                )

        self.assertNotIn(BOT_TOKEN, context.exception.reason)
        self.assertNotIn("api.telegram.org", context.exception.reason)
        self.assertIn("telegram", context.exception.reason)
        self.assertIn("ConnectionError", context.exception.reason)

        # the request itself still carried the credential
        self.assertIn(BOT_TOKEN, session.requests[0][1])
        sender.close()
        self.assertTrue(session.closed)

    def test_discord_request_failure_hides_the_webhook_url(self):
        session = StubSession(
            error=requests.ConnectionError(f"failed to connect to {WEBHOOK_URL}")
        )
        sender = DiscordSender(
            get_kind("discord"),
            {"webhook_url": WEBHOOK_URL},
            session_factory=lambda: session,
        )

        from myVision.notification_channels.senders import OutgoingAction

        with self.assertRaises(ChannelSendError) as context:
            sender.perform(
                OutgoingAction(action=ChannelAction.send_text, target="", text="hello")
            )

        self.assertNotIn(WEBHOOK_URL, context.exception.reason)
        self.assertNotIn("SUPERSECRETWEBHOOK", context.exception.reason)
        self.assertIn("discord", context.exception.reason)
        sender.close()

    def test_signed_webhook_request_failure_hides_url_and_secret(self):
        session = StubSession(
            error=requests.Timeout(f"timed out posting to {WEBHOOK_TARGET}")
        )
        sender = SignedWebhookSender(
            get_kind("signed_webhook"),
            {"url": WEBHOOK_TARGET, "secret": SIGNING_SECRET},
            session_factory=lambda: session,
        )

        from myVision.notification_channels.senders import OutgoingAction

        with self.assertRaises(ChannelSendError) as context:
            sender.perform(
                OutgoingAction(action=ChannelAction.send_text, target="", text="hello")
            )

        self.assertNotIn(WEBHOOK_TARGET, context.exception.reason)
        self.assertNotIn(SIGNING_SECRET, context.exception.reason)
        self.assertIn("signed_webhook", context.exception.reason)
        sender.close()

    def test_platform_error_body_does_not_log_credentials(self):
        session = StubSession(
            response=StubResponse(
                status_code=401,
                body={"ok": False, "description": "Unauthorized"},
            )
        )
        sender = TelegramSender(
            get_kind("telegram"),
            {"bot_token": BOT_TOKEN, "chat_id": CHAT_ID},
            session_factory=lambda: session,
        )

        from myVision.notification_channels.senders import OutgoingAction

        with self.assertNoLogs("myVision.notification_channels", level="DEBUG"):
            with self.assertRaises(ChannelSendError) as context:
                sender.perform(
                    OutgoingAction(
                        action=ChannelAction.send_text, target="", text="hello"
                    )
                )

        self.assertIn("401", context.exception.reason)
        self.assertTrue(context.exception.permanent)

        sender.close()


class TestDeliveryChainDoesNotLeakCredentials(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()
        self.service, self.factory = build_service(
            {
                "ops": {
                    "kind": "telegram",
                    "credentials": {"bot_token": BOT_TOKEN, "chat_id": CHAT_ID},
                    "max_attempts": 1,
                }
            }
        )
        self.addCleanup(self.service.stop)

    def test_failure_reason_and_logs_are_scrubbed(self):
        sender = self.factory.for_kind("telegram")
        sender.failures_remaining = 1
        sender.failure_reason = (
            f"telegram rejected the request for chat {CHAT_ID} with token {BOT_TOKEN}"
        )

        with self.assertLogs("myVision.notification_channels", level="DEBUG") as logs:
            result = self.service.submit(
                ChannelActionRequest(
                    channel="ops", action=ChannelAction.send_text, text="hello"
                )
            )
            self.assertTrue(result.accepted)
            self.assertTrue(self.service.wait_idle(5))

        status = self.service.status()["ops"]
        reason = status["last_delivery"]["reason"]

        self.assertEqual(status["last_delivery"]["state"], "failed")
        self.assertNotIn(BOT_TOKEN, reason)
        self.assertNotIn(CHAT_ID, reason)
        self.assertIn(CREDENTIAL_PLACEHOLDER, reason)

        for line in logs.output:
            self.assertNotIn(BOT_TOKEN, line)
            self.assertNotIn(CHAT_ID, line)

    def test_unexpected_sender_error_does_not_leak(self):
        sender = self.factory.for_kind("telegram")
        sender.unexpected_error = RuntimeError(f"boom with token {BOT_TOKEN}")

        with self.assertLogs("myVision.notification_channels", level="DEBUG") as logs:
            self.service.submit(
                ChannelActionRequest(
                    channel="ops", action=ChannelAction.send_text, text="hello"
                )
            )
            self.assertTrue(self.service.wait_idle(5))

        reason = self.service.status()["ops"]["last_delivery"]["reason"]
        self.assertIn("RuntimeError", reason)
        self.assertNotIn(BOT_TOKEN, reason)

        for line in logs.output:
            self.assertNotIn(BOT_TOKEN, line)

    def test_rejection_reason_is_scrubbed(self):
        with self.assertLogs("myVision.notification_channels", level="DEBUG") as logs:
            result = self.service.submit(
                ChannelActionRequest(
                    channel="ops",
                    action=ChannelAction.send_attachment,
                    text=f"look at {BOT_TOKEN}",
                )
            )

        self.assertFalse(result.accepted)
        self.assertNotIn(BOT_TOKEN, result.reason)

        for line in logs.output:
            self.assertNotIn(BOT_TOKEN, line)

    def test_status_never_contains_a_credential(self):
        sender = self.factory.for_kind("telegram")
        sender.failures_remaining = 1
        sender.failure_reason = f"failed with {BOT_TOKEN}"

        self.service.submit(
            ChannelActionRequest(
                channel="ops", action=ChannelAction.send_text, text="hello"
            )
        )
        self.assertTrue(self.service.wait_idle(5))
        self.assertTrue(wait_for(lambda: self.service.status()["ops"]["pending"] == 0))

        rendered = repr(self.service.status())
        self.assertNotIn(BOT_TOKEN, rendered)
        self.assertNotIn(CHAT_ID, rendered)


if __name__ == "__main__":
    unittest.main()
