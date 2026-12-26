"""Tests for the unified action contract, message references and attachments."""

import dataclasses
import json
import unittest

from myVision.api.notification_channels import get_notification_channel_kinds
from myVision.notification_channels.actions import (
    Attachment,
    AttachmentRequest,
    ChannelAction,
    ChannelActionRequest,
    ChannelActionResult,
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
    register_kind,
    unregister_kind,
)
from myVision.test.notification_channel_helpers import build_service, wait_for

TELEGRAM_CREDENTIALS = {"bot_token": "123456:fake-token", "chat_id": "-100123"}


def small_limit_kind() -> ChannelKind:
    """Return a kind with a small attachment limit and a single format."""
    return ChannelKind(
        name="small_limit_test_kind",
        description="Test kind with a small attachment limit",
        actions=frozenset(
            {
                ChannelAction.send_text,
                ChannelAction.send_attachment,
                ChannelAction.reply,
                ChannelAction.react,
            }
        ),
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
        supports_target_override=True,
    )


def attachment(name: str = "clip.jpg", size: int = 128) -> Attachment:
    return Attachment(
        filename=name,
        content_type="image/jpeg",
        data=b"x" * size,
        source="test artifact",
    )


class TestUnifiedActionContract(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()
        self.service, self.factory = build_service(
            {"ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS}}
        )
        self.addCleanup(self.service.stop)
        self.sender = self.factory.for_kind("telegram")

    def send_text(self) -> str:
        result = self.service.submit(
            ChannelActionRequest(
                channel="ops", action=ChannelAction.send_text, text="first message"
            )
        )
        self.assertTrue(result.accepted)
        self.assertTrue(self.service.wait_idle(5))
        return self.service.status()["ops"]["last_delivery"]["message_reference"]

    def test_four_actions_share_one_entry_and_one_structure(self):
        fields = [field.name for field in dataclasses.fields(ChannelActionRequest)]
        self.assertEqual(
            fields,
            [
                "channel",
                "action",
                "target",
                "text",
                "attachment",
                "attachment_request",
                "message_reference",
                "reaction",
                "origin",
                "camera",
                "event_type",
            ],
        )

        token = self.send_text()
        self.assertTrue(token)

        requests = [
            ChannelActionRequest(
                channel="ops", action=ChannelAction.send_text, text="hello"
            ),
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.send_attachment,
                text="look",
                attachment=attachment(),
            ),
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.reply,
                text="replying",
                message_reference=token,
            ),
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.react,
                message_reference=token,
                reaction="👍",
            ),
        ]

        results = [self.service.submit(request) for request in requests]

        for request, result in zip(requests, results):
            self.assertIsInstance(result, ChannelActionResult)
            self.assertTrue(result.accepted, result.reason)
            self.assertEqual(
                [field.name for field in dataclasses.fields(request)], fields
            )

        self.assertTrue(self.service.wait_idle(5))
        self.assertEqual(
            self.sender.actions,
            [
                ChannelAction.send_text,
                ChannelAction.send_text,
                ChannelAction.send_attachment,
                ChannelAction.reply,
                ChannelAction.react,
            ],
        )

    def test_result_carries_the_same_fields_for_every_action(self):
        token = self.send_text()
        result = self.service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.react,
                message_reference=token,
                reaction="👍",
            )
        )

        self.assertEqual(
            [field.name for field in dataclasses.fields(result)],
            [
                "accepted",
                "state",
                "reason",
                "delivery_id",
                "attempts",
                "message_reference",
            ],
        )
        self.assertEqual(result.state, DeliveryState.queued)


class TestMessageReferences(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()
        self.service, self.factory = build_service(
            {
                "ops": {"kind": "telegram", "credentials": TELEGRAM_CREDENTIALS},
                "other": {
                    "kind": "telegram",
                    "credentials": {"bot_token": "999:other-token", "chat_id": "-200"},
                },
            }
        )
        self.addCleanup(self.service.stop)

    def send_and_get_token(self, channel: str = "ops", text: str = "hello") -> str:
        result = self.service.submit(
            ChannelActionRequest(
                channel=channel, action=ChannelAction.send_text, text=text
            )
        )
        self.assertTrue(result.accepted)
        self.assertTrue(self.service.wait_idle(5))
        token = self.service.status()[channel]["last_delivery"]["message_reference"]
        self.assertTrue(token)
        return token

    def test_valid_reference_is_accepted(self):
        token = self.send_and_get_token()
        sender = self.factory.senders["telegram"]
        calls_before = sender.call_count

        result = self.service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.reply,
                text="reply",
                message_reference=token,
            )
        )

        self.assertTrue(result.accepted)
        self.assertTrue(self.service.wait_idle(5))
        self.assertEqual(sender.call_count, calls_before + 1)

        reply = sender.calls[-1]
        self.assertEqual(reply.action, ChannelAction.reply)
        self.assertIsNotNone(reply.reference)
        self.assertEqual(reply.reference.platform_message_id, "1000")

    def test_unknown_reference_is_rejected(self):
        sender = self.factory.senders["telegram"]
        calls_before = sender.call_count

        result = self.service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.reply,
                text="reply",
                message_reference="ops:999999",
            )
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.state, DeliveryState.failed)
        self.assertIn("unknown or expired", result.reason)
        self.assertEqual(sender.call_count, calls_before)

    def test_missing_reference_is_rejected(self):
        result = self.service.submit(
            ChannelActionRequest(
                channel="ops", action=ChannelAction.react, reaction="👍"
            )
        )

        self.assertFalse(result.accepted)
        self.assertIn("message reference", result.reason)
        self.assertEqual(self.factory.senders["telegram"].call_count, 0)

    def test_reference_of_another_channel_is_rejected(self):
        token = self.send_and_get_token("ops")
        sender = self.factory.senders["telegram"]
        calls_before = sender.call_count

        result = self.service.submit(
            ChannelActionRequest(
                channel="other",
                action=ChannelAction.reply,
                text="reply",
                message_reference=token,
            )
        )

        self.assertFalse(result.accepted)
        self.assertIn("belongs to channel 'ops'", result.reason)
        self.assertIn("channel 'other'", result.reason)
        self.assertEqual(sender.call_count, calls_before)

    def test_reference_cache_is_bounded_per_channel(self):
        service, factory = build_service(
            {
                "ops": {
                    "kind": "telegram",
                    "credentials": TELEGRAM_CREDENTIALS,
                    "reference_cache_size": 2,
                }
            }
        )
        self.addCleanup(service.stop)

        tokens = []
        for index in range(3):
            result = service.submit(
                ChannelActionRequest(
                    channel="ops",
                    action=ChannelAction.send_text,
                    text=f"message {index}",
                )
            )
            self.assertTrue(result.accepted)
            self.assertTrue(service.wait_idle(5))
            tokens.append(service.status()["ops"]["last_delivery"]["message_reference"])

        self.assertEqual(service.status()["ops"]["reference_cache_entries"], 2)
        self.assertEqual(service.status()["ops"]["reference_cache_size"], 2)

        sender = factory.for_kind("telegram")
        calls_before = sender.call_count

        expired = service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.reply,
                text="too old",
                message_reference=tokens[0],
            )
        )
        self.assertFalse(expired.accepted)
        self.assertIn("unknown or expired", expired.reason)

        newest = service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.reply,
                text="still known",
                message_reference=tokens[2],
            )
        )
        self.assertTrue(newest.accepted)
        self.assertTrue(service.wait_idle(5))
        self.assertEqual(sender.call_count, calls_before + 1)

    def test_react_requires_a_reaction(self):
        token = self.send_and_get_token()

        result = self.service.submit(
            ChannelActionRequest(
                channel="ops", action=ChannelAction.react, message_reference=token
            )
        )

        self.assertFalse(result.accepted)
        self.assertIn("react requires a reaction", result.reason)

    def test_send_actions_reject_a_message_reference(self):
        token = self.send_and_get_token()

        result = self.service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.send_text,
                text="hello",
                message_reference=token,
            )
        )

        self.assertFalse(result.accepted)
        self.assertIn("does not take a message reference", result.reason)


class TestAttachmentLimits(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()
        register_kind(small_limit_kind())
        self.addCleanup(unregister_kind, "small_limit_test_kind")
        self.service, self.factory = build_service(
            {"ops": {"kind": "small_limit_test_kind", "credentials": {"token": "fake"}}}
        )
        self.addCleanup(self.service.stop)
        self.sender = self.factory.for_kind("small_limit_test_kind")

    def test_attachment_within_the_limits_is_sent(self):
        result = self.service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.send_attachment,
                text="look",
                attachment=attachment(size=512),
            )
        )

        self.assertTrue(result.accepted, result.reason)
        self.assertTrue(self.service.wait_idle(5))
        self.assertEqual(self.sender.call_count, 1)
        sent = self.sender.calls[-1].attachment
        self.assertEqual(sent.data, b"x" * 512)
        self.assertEqual(sent.filename, "clip.jpg")

    def test_attachment_over_the_size_limit_is_rejected_before_enqueue(self):
        result = self.service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.send_attachment,
                text="look",
                attachment=attachment(size=2048),
            )
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.state, DeliveryState.failed)
        self.assertIn("2048 bytes", result.reason)
        self.assertIn("1024 bytes", result.reason)
        self.assertEqual(self.sender.call_count, 0)
        self.assertEqual(self.service.status()["ops"]["pending"], 0)

    def test_attachment_with_an_unsupported_format_is_rejected(self):
        result = self.service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.send_attachment,
                text="look",
                attachment=attachment(name="clip.mkv", size=16),
            )
        )

        self.assertFalse(result.accepted)
        self.assertIn("mkv", result.reason)
        self.assertIn("jpg", result.reason)
        self.assertEqual(self.sender.call_count, 0)
        self.assertEqual(self.service.status()["ops"]["pending"], 0)

    def test_send_attachment_without_a_source_is_rejected(self):
        result = self.service.submit(
            ChannelActionRequest(
                channel="ops", action=ChannelAction.send_attachment, text="look"
            )
        )

        self.assertFalse(result.accepted)
        self.assertIn("existing media artifact", result.reason)
        self.assertEqual(self.sender.call_count, 0)

    def test_attachment_request_that_cannot_be_resolved_is_rejected(self):
        result = self.service.submit(
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.send_attachment,
                text="look",
                attachment_request=AttachmentRequest(
                    kind="uri", camera="front_door", uri="/clips/review/missing.webp"
                ),
            )
        )

        self.assertFalse(result.accepted)
        self.assertEqual(result.state, DeliveryState.failed)
        self.assertTrue(result.reason)
        self.assertEqual(self.sender.call_count, 0)

    def test_no_degraded_or_placeholder_content_is_sent(self):
        for request in (
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.send_attachment,
                text="look",
                attachment=attachment(size=4096),
            ),
            ChannelActionRequest(
                channel="ops",
                action=ChannelAction.send_attachment,
                text="look",
                attachment=attachment(name="clip.gif", size=16),
            ),
        ):
            self.service.submit(request)

        self.assertTrue(wait_for(lambda: self.service.status()["ops"]["pending"] == 0))
        self.assertEqual(self.sender.call_count, 0)


class TestKindTemplateContract(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()

    def test_kinds_endpoint_returns_template_defaults_and_inbound_support(self):
        response = get_notification_channel_kinds()
        kinds = {kind["name"]: kind for kind in json.loads(response.body)}

        self.assertEqual(sorted(kinds), ["discord", "signed_webhook", "telegram"])

        telegram = kinds["telegram"]
        self.assertTrue(telegram["supports_inbound"])
        self.assertFalse(kinds["discord"]["supports_inbound"])
        self.assertFalse(kinds["signed_webhook"]["supports_inbound"])

        for kind in kinds.values():
            self.assertTrue(kind["delivery_defaults"])

        fields = {field["name"]: field for field in telegram["credential_fields"]}
        self.assertEqual(fields["api_base_url"]["default"], "https://api.telegram.org")
        self.assertIsNone(fields["bot_token"]["default"])

        hook_fields = {
            field["name"]: field
            for field in kinds["signed_webhook"]["credential_fields"]
        }
        self.assertEqual(
            hook_fields["signature_header"]["default"], "X-Frigate-Signature"
        )


if __name__ == "__main__":
    unittest.main()
