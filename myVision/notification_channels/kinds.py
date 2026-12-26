"""Declarations for the first batch of channel kinds.

The first batch needs no additional installation: every kind sends through the
HTTPS client that already ships with Frigate. The declarations are kept apart
from the senders so config validation can read them without importing the
delivery code.
"""

from __future__ import annotations

from typing import Any

from myVision.notification_channels.actions import ChannelAction
from myVision.notification_channels.registry import (
    AttachmentLimits,
    ChannelKind,
    CredentialField,
    CredentialType,
    FailureSemantics,
    PlatformRequirements,
    python_module_component,
    register_kind,
)

# Frigate already depends on requests, so nothing has to be installed for the
# first batch. The declaration still exists so a missing client degrades the
# kind the same way a missing component degrades any future kind.
HTTPS_CLIENT = python_module_component(
    "requests",
    "Ships with Frigate, no additional installation is required",
)

NO_INSTALL_NOTES = (
    "Runs inside the Frigate process and uses the HTTPS client that ships with "
    "Frigate, so no additional installation is required."
)

# Client errors a platform reports for a request that will not succeed when it
# is repeated unchanged. Rate limiting (429) and timeouts (408) stay transient.
PERMANENT_CLIENT_ERRORS = frozenset({400, 401, 403, 404, 405, 410, 413, 415, 422})

IMAGE_FORMATS = frozenset({"jpg", "jpeg", "png", "webp"})

# Values the senders apply when the credential is not configured, so the
# creation template offers exactly what the sender would use anyway. The
# declarations stay apart from the senders on purpose, so these are repeated
# here and kept in sync by a test.
TELEGRAM_BASE_URL = "https://api.telegram.org"
SIGNATURE_HEADER = "X-Frigate-Signature"


def delivery_defaults(**overrides: Any) -> dict[str, Any]:
    """Return the delivery parameter template of a kind.

    Args:
        overrides: Delivery parameters a kind sets differently from the
            channel model defaults.

    Returns:
        The template keyed by channel configuration field name.
    """
    return {
        "max_attempts": 3,
        "queue_size": 32,
        "retry_backoff_seconds": 2.0,
        "max_backoff_seconds": 60.0,
        "reference_cache_size": 100,
        **overrides,
    }


TELEGRAM = ChannelKind(
    name="telegram",
    description="Telegram Bot API channel",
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
            name="bot_token",
            type=CredentialType.string,
            required=True,
            sensitive=True,
            description="Bot token issued by BotFather",
        ),
        CredentialField(
            name="chat_id",
            type=CredentialType.string,
            required=True,
            sensitive=False,
            description="Chat the bot posts to when a request names no target",
        ),
        CredentialField(
            name="message_thread_id",
            type=CredentialType.integer,
            required=False,
            sensitive=False,
            description="Forum topic the bot posts to",
        ),
        CredentialField(
            name="api_base_url",
            type=CredentialType.string,
            required=False,
            sensitive=False,
            description="Base URL of a self-hosted Bot API server",
            default=TELEGRAM_BASE_URL,
        ),
    ),
    platform_requirements=PlatformRequirements(
        required_components=(HTTPS_CLIENT,),
        notes=NO_INSTALL_NOTES,
    ),
    failure_semantics=FailureSemantics(
        summary=(
            "A rejected request, an invalid bot token, a blocked bot and an "
            "unknown chat are reported as permanent; rate limiting, network "
            "errors and server errors are reported as transient. Every failure "
            "is retried up to the configured attempt limit."
        ),
        permanent_statuses=PERMANENT_CLIENT_ERRORS,
    ),
    attachment_limits=AttachmentLimits(
        max_size_bytes=10 * 1024 * 1024,
        formats=IMAGE_FORMATS,
    ),
    supports_target_override=True,
    delivery_defaults=delivery_defaults(),
    supports_inbound=True,
)

DISCORD = ChannelKind(
    name="discord",
    description="Discord incoming webhook channel",
    actions=frozenset({ChannelAction.send_text, ChannelAction.send_attachment}),
    credential_fields=(
        CredentialField(
            name="webhook_url",
            type=CredentialType.string,
            required=True,
            sensitive=True,
            description="Incoming webhook URL of the destination channel",
        ),
    ),
    platform_requirements=PlatformRequirements(
        required_components=(HTTPS_CLIENT,),
        notes=NO_INSTALL_NOTES,
    ),
    failure_semantics=FailureSemantics(
        summary=(
            "A rejected payload, an invalid webhook and an unknown webhook are "
            "reported as permanent; rate limiting, network errors and server "
            "errors are reported as transient. Every failure is retried up to "
            "the configured attempt limit."
        ),
        permanent_statuses=PERMANENT_CLIENT_ERRORS,
    ),
    attachment_limits=AttachmentLimits(
        # Discord rejects larger uploads on unboosted servers, so the declared
        # limit is the smallest limit a webhook can hit
        max_size_bytes=8 * 1024 * 1024,
        formats=IMAGE_FORMATS | {"gif"},
    ),
    supports_target_override=False,
    delivery_defaults=delivery_defaults(),
    supports_inbound=False,
)

SIGNED_WEBHOOK = ChannelKind(
    name="signed_webhook",
    description="Generic webhook channel with an HMAC signature header",
    actions=frozenset({ChannelAction.send_text, ChannelAction.send_attachment}),
    credential_fields=(
        CredentialField(
            name="url",
            type=CredentialType.string,
            required=True,
            sensitive=True,
            description="HTTPS URL the payload is posted to",
        ),
        CredentialField(
            name="secret",
            type=CredentialType.string,
            required=True,
            sensitive=True,
            description="Shared secret used to sign the request body",
        ),
        CredentialField(
            name="signature_header",
            type=CredentialType.string,
            required=False,
            sensitive=False,
            description="Header the signature is sent in",
            default=SIGNATURE_HEADER,
        ),
    ),
    platform_requirements=PlatformRequirements(
        required_components=(HTTPS_CLIENT,),
        notes=NO_INSTALL_NOTES,
    ),
    failure_semantics=FailureSemantics(
        summary=(
            "Client errors are reported as permanent; rate limiting, network "
            "errors and server errors are reported as transient. Every failure "
            "is retried up to the configured attempt limit."
        ),
        permanent_statuses=PERMANENT_CLIENT_ERRORS,
    ),
    attachment_limits=AttachmentLimits(
        max_size_bytes=10 * 1024 * 1024,
        formats=IMAGE_FORMATS | {"gif"},
    ),
    supports_target_override=False,
    delivery_defaults=delivery_defaults(),
    supports_inbound=False,
)

FIRST_BATCH_KINDS: tuple[ChannelKind, ...] = (TELEGRAM, DISCORD, SIGNED_WEBHOOK)


def register_first_batch_kinds() -> None:
    """Register every kind of the first batch.

    Registering is idempotent, so callers that need the declarations can call
    this instead of relying on an import side effect.
    """
    for kind in FIRST_BATCH_KINDS:
        register_kind(kind)


register_first_batch_kinds()
