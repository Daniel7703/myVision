"""Tests for the notification channel kind registry."""

import unittest

from myVision.notification_channels.actions import ChannelAction
from myVision.notification_channels.kinds import (
    DISCORD,
    FIRST_BATCH_KINDS,
    IMAGE_FORMATS,
    SIGNED_WEBHOOK,
    TELEGRAM,
    register_first_batch_kinds,
)
from myVision.notification_channels.registry import (
    AttachmentLimits,
    ChannelKind,
    CredentialField,
    CredentialType,
    FailureSemantics,
    PlatformRequirements,
    RuntimeComponent,
    get_kind,
    known_kind_names,
    list_kinds,
    python_module_component,
    register_kind,
    unregister_kind,
)

EXPECTED_FIRST_BATCH = ("discord", "signed_webhook", "telegram")


class TestKindRegistry(unittest.TestCase):
    def setUp(self):
        register_first_batch_kinds()

    def test_enumerates_every_registered_kind(self):
        self.assertEqual(known_kind_names(), EXPECTED_FIRST_BATCH)

        kinds = list_kinds()
        self.assertEqual([kind.name for kind in kinds], list(EXPECTED_FIRST_BATCH))
        self.assertEqual(len(kinds), len(FIRST_BATCH_KINDS))

        for name in EXPECTED_FIRST_BATCH:
            self.assertIsNotNone(get_kind(name))

        self.assertIsNone(get_kind("does_not_exist"))

    def test_every_kind_declares_actions_credentials_and_limits(self):
        for kind in list_kinds():
            with self.subTest(kind=kind.name):
                self.assertTrue(kind.actions)
                self.assertTrue(kind.credential_fields)
                self.assertTrue(kind.platform_requirements.notes)
                self.assertTrue(kind.failure_semantics.summary)
                self.assertGreater(kind.attachment_limits.max_size_bytes, 0)
                self.assertTrue(kind.attachment_limits.formats)

                for action in kind.actions:
                    self.assertIsInstance(action, ChannelAction)

                for field in kind.credential_fields:
                    self.assertIsInstance(field, CredentialField)
                    self.assertIsInstance(field.type, CredentialType)
                    self.assertIsInstance(field.required, bool)
                    self.assertIsInstance(field.sensitive, bool)
                    self.assertTrue(field.description)
                    self.assertTrue(field.name)

                self.assertTrue(
                    any(field.required for field in kind.credential_fields),
                    "a kind without a required credential could not be configured",
                )
                self.assertTrue(
                    any(field.sensitive for field in kind.credential_fields),
                    "a kind without a sensitive credential has nothing to redact",
                )

    def test_declared_credential_types_cover_the_declared_fields(self):
        for kind in list_kinds():
            with self.subTest(kind=kind.name):
                for field in kind.credential_fields:
                    self.assertIs(kind.credential_field(field.name), field)

                self.assertIsNone(kind.credential_field("not_declared"))

    def test_first_batch_needs_no_additional_installation(self):
        for kind in FIRST_BATCH_KINDS:
            with self.subTest(kind=kind.name):
                components = kind.platform_requirements.required_components
                self.assertTrue(components)

                for component in components:
                    self.assertTrue(component.install_method)
                    self.assertTrue(
                        component.is_available(),
                        f"first batch component {component.name} must ship with Frigate",
                    )

                self.assertEqual(kind.platform_requirements.missing_components(), ())

    def test_kind_declaration_is_serializable_for_admins(self):
        declared = TELEGRAM.as_dict()

        self.assertEqual(declared["name"], "telegram")
        self.assertEqual(
            declared["actions"],
            ["react", "reply", "send_attachment", "send_text"],
        )
        self.assertEqual(
            [field["name"] for field in declared["credential_fields"]],
            ["bot_token", "chat_id", "message_thread_id", "api_base_url"],
        )
        self.assertEqual(
            declared["attachment_limits"]["formats"], sorted(IMAGE_FORMATS)
        )
        self.assertTrue(declared["platform_requirements"]["required_components"])
        self.assertTrue(declared["failure_semantics"]["summary"])
        self.assertTrue(declared["supports_target_override"])

    def test_kind_declaration_exposes_the_creation_template(self):
        declared = TELEGRAM.as_dict()
        fields = {field["name"]: field for field in declared["credential_fields"]}

        self.assertEqual(fields["api_base_url"]["default"], "https://api.telegram.org")
        self.assertIsNone(fields["bot_token"]["default"])
        self.assertEqual(
            declared["delivery_defaults"],
            {
                "max_attempts": 3,
                "queue_size": 32,
                "retry_backoff_seconds": 2.0,
                "max_backoff_seconds": 60.0,
                "reference_cache_size": 100,
            },
        )

    def test_every_kind_declares_a_template_and_inbound_support(self):
        for kind in list_kinds():
            with self.subTest(kind=kind.name):
                declared = kind.as_dict()

                self.assertIn("supports_inbound", declared)
                self.assertIs(declared["supports_inbound"], kind.supports_inbound)
                self.assertTrue(declared["delivery_defaults"])

                for field in kind.credential_fields:
                    self.assertIn("default", field.as_dict())

                    # a template must never ship a secret
                    if field.sensitive:
                        self.assertIsNone(field.default)

    def test_only_telegram_declares_inbound_support(self):
        self.assertTrue(TELEGRAM.supports_inbound)
        self.assertFalse(DISCORD.supports_inbound)
        self.assertFalse(SIGNED_WEBHOOK.supports_inbound)

    def test_template_defaults_match_the_senders_and_the_channel_model(self):
        from myVision.config.notification_channels import NotificationChannelConfig
        from myVision.notification_channels.senders import (
            DEFAULT_SIGNATURE_HEADER,
            DEFAULT_TELEGRAM_BASE_URL,
        )

        self.assertEqual(
            TELEGRAM.credential_field("api_base_url").default,
            DEFAULT_TELEGRAM_BASE_URL,
        )
        self.assertEqual(
            SIGNED_WEBHOOK.credential_field("signature_header").default,
            DEFAULT_SIGNATURE_HEADER,
        )

        for kind in FIRST_BATCH_KINDS:
            with self.subTest(kind=kind.name):
                for name, value in kind.delivery_defaults.items():
                    self.assertEqual(
                        NotificationChannelConfig.model_fields[name].default, value
                    )

    def test_first_batch_kinds_declare_the_expected_actions(self):
        self.assertEqual(
            TELEGRAM.actions,
            frozenset(
                {
                    ChannelAction.send_text,
                    ChannelAction.send_attachment,
                    ChannelAction.reply,
                    ChannelAction.react,
                }
            ),
        )
        self.assertEqual(
            DISCORD.actions,
            frozenset({ChannelAction.send_text, ChannelAction.send_attachment}),
        )
        self.assertEqual(
            SIGNED_WEBHOOK.actions,
            frozenset({ChannelAction.send_text, ChannelAction.send_attachment}),
        )

    def test_registering_the_same_kind_again_is_idempotent(self):
        register_kind(TELEGRAM)
        register_first_batch_kinds()
        self.assertEqual(known_kind_names(), EXPECTED_FIRST_BATCH)

    def test_registering_a_conflicting_kind_is_rejected(self):
        conflicting = ChannelKind(
            name="telegram",
            description="Conflicting declaration",
            actions=frozenset({ChannelAction.send_text}),
            credential_fields=(
                CredentialField(
                    name="bot_token",
                    type=CredentialType.string,
                    required=True,
                    sensitive=True,
                    description="Bot token",
                ),
            ),
            platform_requirements=PlatformRequirements(required_components=()),
            failure_semantics=FailureSemantics(summary="Conflict"),
            attachment_limits=AttachmentLimits(
                max_size_bytes=1024, formats=frozenset({"jpg"})
            ),
        )

        with self.assertRaises(ValueError):
            register_kind(conflicting)

        self.assertIs(get_kind("telegram"), TELEGRAM)

    def test_unregistering_removes_a_kind(self):
        kind = ChannelKind(
            name="temporary_kind",
            description="Temporary kind",
            actions=frozenset({ChannelAction.send_text}),
            credential_fields=(
                CredentialField(
                    name="token",
                    type=CredentialType.string,
                    required=True,
                    sensitive=True,
                    description="Token",
                ),
            ),
            platform_requirements=PlatformRequirements(required_components=()),
            failure_semantics=FailureSemantics(summary="Temporary"),
            attachment_limits=AttachmentLimits(
                max_size_bytes=1024, formats=frozenset({"jpg"})
            ),
        )

        try:
            register_kind(kind)
            self.assertIs(get_kind("temporary_kind"), kind)
        finally:
            unregister_kind("temporary_kind")

        self.assertIsNone(get_kind("temporary_kind"))
        self.assertEqual(known_kind_names(), EXPECTED_FIRST_BATCH)

    def test_missing_runtime_component_is_reported(self):
        component = python_module_component(
            "frigate_notification_channel_component_that_does_not_exist",
            "pip install nothing, this component only exists in tests",
        )
        self.assertFalse(component.is_available())

        requirements = PlatformRequirements(required_components=(component,))
        self.assertEqual(requirements.missing_components(), (component,))

    def test_probe_failure_is_reported_as_unavailable(self):
        def failing_probe() -> bool:
            raise OSError("probe failed")

        component = RuntimeComponent(
            name="failing component",
            description="Component whose probe raises",
            install_method="not installable",
            probe=failing_probe,
        )
        self.assertFalse(component.is_available())


if __name__ == "__main__":
    unittest.main()
