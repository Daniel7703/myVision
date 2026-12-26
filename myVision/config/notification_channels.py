"""Configuration models and validation for notification channels.

Channel instances are defined once at the top level. Routing rules reference a
channel by name, globally and per camera. A camera rule list for an event type
replaces the global rule list for that event type. A camera may also select the
channels it accepts at all; the delivery is the intersection of that selection
and the routing rules.

Credential values never reach a pydantic error payload: they are wrapped before
validation, so a rejected config can be logged without leaking them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from io import StringIO
from typing import Any, Self

import ruamel.yaml
from pydantic import Field, model_validator

from myVision.config.base import FrigateBaseModel
from myVision.const import REDACTED_CREDENTIAL_SENTINEL
from myVision.notification_channels.actions import PIPELINE_ACTIONS, ChannelAction
from myVision.notification_channels.errors import (
    ChannelConfigError,
    ChannelConfigProblem,
)
from myVision.notification_channels.events import NOTIFICATION_EVENT_TYPES
from myVision.notification_channels.kinds import register_first_batch_kinds
from myVision.notification_channels.registry import (
    ChannelKind,
    credential_problems,
    get_kind,
    known_kind_names,
    missing_required_credentials,
    unsupported_action_reason,
)
from myVision.util.config import redact_credential

# Config validation rejects an unknown kind, so the first batch has to be
# registered before any config is validated.
register_first_batch_kinds()

__all__ = [
    "ChannelInboundConfig",
    "ChannelRouteRule",
    "NotificationChannelConfig",
    "NotificationChannelsConfig",
    "NotificationRoutesConfig",
    "WEB_PUSH_CHANNEL",
    "mask_channel_credentials",
    "redact_channel_credentials_yaml",
    "redact_notification_channels",
    "resolve_route_rules",
    "restore_masked_channel_credentials",
    "sanitize_config_input",
    "validate_notification_channels",
]

# Keys whose channel credentials are masked before validation. The prefix also
# covers a mistyped singular or plural form of the section name.
CHANNEL_SECTION_PREFIX = "notification_channel"

# Deepest mapping level that is inspected for a channel section.
MAX_MASK_DEPTH = 6

# Reserved channel name a camera selection uses for browser push. Web Push does
# not run through the channel layer, so it is never a channel instance.
WEB_PUSH_CHANNEL = "web_push"


class _MaskedInput:
    """Wrapper that keeps a credential value out of pydantic error payloads.

    Pydantic echoes the rejected input in its errors, and a rejected config is
    logged with the full error. The wrapper is unwrapped again once the channel
    config is built, so a validated config holds the real values.
    """

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __repr__(self) -> str:
        return "<redacted credential>"


class _SanitizedConfig(dict):
    """Config mapping whose repr never shows a value.

    Pydantic echoes the input of a model level error, so a root level error
    would otherwise print the whole config, channel credentials included.
    """

    def __repr__(self) -> str:
        return "<config>"


def _wrap(value: Any) -> Any:
    return value if isinstance(value, _MaskedInput) else _MaskedInput(value)


def _mask_credentials(credentials: Any) -> Any:
    if not isinstance(credentials, dict):
        return _wrap(credentials)

    return {key: _wrap(value) for key, value in credentials.items()}


def _mask_allowed_senders(senders: Any) -> Any:
    """Return a sender allowlist with every value pydantic cannot accept wrapped."""
    if not isinstance(senders, list):
        return _wrap(senders)

    masked: list[Any] = []

    for sender in senders:
        if isinstance(sender, str):
            masked.append(sender)
        elif isinstance(sender, int) and not isinstance(sender, bool):
            # a platform sender id is numeric, so an unquoted id is accepted
            masked.append(str(sender))
        else:
            masked.append(_wrap(sender))

    return masked


def _mask_inbound(inbound: Any) -> Any:
    """Return an inbound block with every value pydantic cannot accept wrapped.

    The block declares no credential, so a value that does not match a declared
    field is a mistake. A credential pasted into the block by mistake must not
    reach a validation error payload either.
    """
    if not isinstance(inbound, dict):
        return _wrap(inbound)

    masked: dict[str, Any] = {}

    for key, value in inbound.items():
        if key == "enabled" and isinstance(value, bool):
            masked[key] = value
        elif key == "allowed_senders":
            masked[key] = _mask_allowed_senders(value)
        else:
            masked[key] = _wrap(value)

    return masked


def _mask_channel_entry(channel: Any) -> Any:
    if not isinstance(channel, dict):
        return _wrap(channel)

    if "credentials" not in channel:
        return channel

    return {**channel, "credentials": _mask_credentials(channel["credentials"])}


def _mask_section(section: Any) -> Any:
    if not isinstance(section, dict):
        return _wrap(section)

    channels = section.get("channels")

    if not isinstance(channels, dict):
        return section

    return {
        **section,
        "channels": {
            name: _mask_channel_entry(channel) for name, channel in channels.items()
        },
    }


def _looks_like_channel_section(value: Any) -> bool:
    """Return whether a mapping holds channel instances with credentials."""
    if not isinstance(value, dict):
        return False

    channels = value.get("channels")

    if not isinstance(channels, dict):
        return False

    return any(
        isinstance(channel, dict) and "credentials" in channel
        for channel in channels.values()
    )


def _mask_mapping(value: Any, depth: int) -> Any:
    if depth > MAX_MASK_DEPTH or not isinstance(value, dict):
        return value

    changed = False
    result: dict[Any, Any] = {}

    for key, item in value.items():
        masked = item

        if isinstance(key, str) and key.startswith(CHANNEL_SECTION_PREFIX):
            masked = _mask_section(item)
        elif _looks_like_channel_section(item):
            masked = _mask_section(item)
        elif isinstance(item, dict):
            masked = _mask_mapping(item, depth + 1)

        if masked is not item:
            changed = True

        result[key] = masked

    return result if changed else value


def mask_channel_credentials(data: Any) -> Any:
    """Return a raw config mapping with every channel credential value wrapped.

    Args:
        data: Raw config mapping handed to pydantic.

    Returns:
        A copy of the mapping with channel credential values wrapped, or the
        input unchanged when it holds no channel section.
    """
    if not isinstance(data, Mapping):
        return data

    return _mask_mapping(dict(data), 0)


def sanitize_config_input(data: Any) -> Any:
    """Return a config mapping that cannot leak a credential through an error.

    Credential values are wrapped, so a field level error echoes a placeholder
    instead of the value, and the mapping repr is sanitized, so a model level
    error cannot print the whole config.

    Args:
        data: Raw config mapping handed to pydantic.

    Returns:
        The sanitized mapping, or the input unchanged when it is not a mapping.
    """
    if not isinstance(data, Mapping):
        return data

    return _SanitizedConfig(mask_channel_credentials(data))


class ChannelRouteRule(FrigateBaseModel):
    """One routing rule: which channel performs which action for an event type."""

    channel: str = Field(
        title="Channel",
        description="Name of a channel defined in notification_channels.channels.",
    )
    action: ChannelAction = Field(
        default=ChannelAction.send_text,
        title="Action",
        description="Action the channel performs for this event type. A route can select send_text or send_attachment.",
    )
    target: str = Field(
        default="",
        title="Target",
        description="Destination inside the channel, such as a chat id. Leave empty to use the destination the channel credentials default to. Only channel kinds that declare target override support accept a target.",
    )


class NotificationRoutesConfig(FrigateBaseModel):
    """Routing rules by event type. An event type without rules selects no channel."""

    reviews: list[ChannelRouteRule] | None = Field(
        default=None,
        title="Reviews",
        description="Channels that receive review notifications for this scope.",
    )
    triggers: list[ChannelRouteRule] | None = Field(
        default=None,
        title="Triggers",
        description="Channels that receive semantic search trigger notifications for this scope.",
    )
    watchlist_hit: list[ChannelRouteRule] | None = Field(
        default=None,
        title="Tracked target hits",
        description="Channels that receive tracked target match notifications for this scope.",
    )
    camera_monitoring: list[ChannelRouteRule] | None = Field(
        default=None,
        title="Camera monitoring",
        description="Channels that receive camera monitoring notifications for this scope.",
    )
    notification_test: list[ChannelRouteRule] | None = Field(
        default=None,
        title="Test notifications",
        description="Channels that receive test notifications.",
    )

    @model_validator(mode="before")
    @classmethod
    def reject_unknown_event_types(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        unknown = [key for key in data if key not in NOTIFICATION_EVENT_TYPES]

        if not unknown:
            return data

        raise ChannelConfigError(
            [
                ChannelConfigProblem(
                    location=(str(key),),
                    message=(
                        f"route uses unknown event type '{key}'; valid event types: "
                        f"{', '.join(NOTIFICATION_EVENT_TYPES)}"
                    ),
                    summary={"event_type": str(key)},
                )
                for key in unknown
            ]
        ).as_validation_error()


class ChannelInboundConfig(FrigateBaseModel):
    """Inbound command settings of a single channel instance.

    The block never holds a credential: a kind that supports inbound reads its
    credentials from the channel ``credentials`` mapping.
    """

    enabled: bool = Field(
        default=False,
        title="Enable inbound commands",
        description="Whether a sender on the allowlist may drive the chat agent through this channel. Only a channel kind that declares inbound support can enable this.",
    )
    allowed_senders: list[str] = Field(
        default_factory=list,
        title="Allowed senders",
        description="Platform sender ids that may send commands to this channel. Every other sender is ignored. A numeric id may be written unquoted.",
    )


class NotificationChannelConfig(FrigateBaseModel):
    """A single globally defined channel instance."""

    kind: str = Field(
        title="Channel kind",
        description="Registered channel kind that implements this channel, such as telegram, discord or signed_webhook.",
    )
    enabled: bool = Field(
        default=True,
        title="Enabled",
        description="Whether the channel accepts deliveries. A disabled channel keeps its configuration and status but never sends.",
    )
    credentials: dict[str, Any] = Field(
        default_factory=dict,
        title="Credentials",
        description="Credential fields declared by the channel kind. Every field is validated against the declared name and type. Saved values are redacted when the configuration is read.",
    )
    inbound: ChannelInboundConfig = Field(
        default_factory=ChannelInboundConfig,
        title="Inbound commands",
        description="Settings that let allowlisted senders drive the chat agent through this channel. Enabling inbound requires a kind that declares inbound support, a non-empty sender allowlist and every required credential of the kind.",
    )
    max_attempts: int = Field(
        default=3,
        ge=1,
        le=10,
        title="Maximum attempts",
        description="Maximum number of send attempts for a single delivery, including the first attempt. A delivery that fails this many times enters the failed state and is not retried again.",
    )
    queue_size: int = Field(
        default=32,
        ge=1,
        le=1000,
        title="Queue size",
        description="Maximum number of pending deliveries for this channel. A new delivery is rejected with a readable reason while the queue is full.",
    )
    retry_backoff_seconds: float = Field(
        default=2.0,
        ge=0,
        le=300,
        title="Retry backoff",
        description="Seconds to wait before the second send attempt. The wait doubles with every further attempt.",
    )
    max_backoff_seconds: float = Field(
        default=60.0,
        ge=0,
        le=3600,
        title="Maximum retry backoff",
        description="Upper bound in seconds for the wait between two send attempts.",
    )
    reference_cache_size: int = Field(
        default=100,
        ge=1,
        le=1000,
        title="Message reference cache size",
        description="Number of sent message references kept in memory for reply and react actions. The oldest reference is dropped once the cache is full.",
    )

    @model_validator(mode="before")
    @classmethod
    def mask_credentials(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        masked = dict(data)

        if "credentials" in masked:
            masked["credentials"] = _mask_credentials(masked["credentials"])

        if "inbound" in masked:
            masked["inbound"] = _mask_inbound(masked["inbound"])

        return masked

    @model_validator(mode="after")
    def unwrap_credentials(self) -> Self:
        self.credentials = {
            key: value.value if isinstance(value, _MaskedInput) else value
            for key, value in self.credentials.items()
        }
        return self


class NotificationChannelsConfig(FrigateBaseModel):
    """The notification_channels config section."""

    channels: dict[str, NotificationChannelConfig] = Field(
        default_factory=dict,
        title="Channels",
        description="Globally defined channel instances, keyed by name. Credentials are stored once here and routes reference a channel by name.",
    )
    routes: NotificationRoutesConfig = Field(
        default_factory=NotificationRoutesConfig,
        title="Routes",
        description="Default routing rules by event type. A camera route for the same event type replaces the default rule list for that camera.",
    )


def resolve_route_rules(
    event_type: str,
    camera_routes: NotificationRoutesConfig | None,
    global_routes: NotificationRoutesConfig,
) -> list[ChannelRouteRule]:
    """Return the rules that apply to an event type.

    A camera rule list for the event type replaces the global rule list, even
    when the camera list is empty.

    Args:
        event_type: One of the notification event types.
        camera_routes: Routes of the camera the notification came from.
        global_routes: Default routes.

    Returns:
        The rules that apply, in configuration order.
    """
    if event_type not in NOTIFICATION_EVENT_TYPES:
        return []

    if camera_routes is not None:
        camera_rules = getattr(camera_routes, event_type)

        if camera_rules is not None:
            return list(camera_rules)

    return list(getattr(global_routes, event_type) or [])


def _route_problems(
    routes: NotificationRoutesConfig,
    channels: Mapping[str, NotificationChannelConfig],
    location: tuple[str, ...],
) -> list[ChannelConfigProblem]:
    problems: list[ChannelConfigProblem] = []

    for event_type in NOTIFICATION_EVENT_TYPES:
        for index, rule in enumerate(getattr(routes, event_type) or []):
            rule_location = (*location, event_type, index)
            channel = channels.get(rule.channel)

            if channel is None:
                defined = ", ".join(sorted(channels)) or "none"
                problems.append(
                    ChannelConfigProblem(
                        location=(*rule_location, "channel"),
                        message=(
                            f"route for event type '{event_type}' references unknown "
                            f"channel '{rule.channel}'; defined channels: {defined}"
                        ),
                        summary={"event_type": event_type, "channel": rule.channel},
                    )
                )
                continue

            if rule.action not in PIPELINE_ACTIONS:
                supported = ", ".join(
                    sorted(action.value for action in PIPELINE_ACTIONS)
                )
                problems.append(
                    ChannelConfigProblem(
                        location=(*rule_location, "action"),
                        message=(
                            f"route for event type '{event_type}' selects action "
                            f"'{rule.action.value}', which a notification route cannot "
                            f"use; routes support: {supported}"
                        ),
                        summary={
                            "event_type": event_type,
                            "channel": rule.channel,
                            "action": rule.action.value,
                        },
                    )
                )
                continue

            kind = get_kind(channel.kind)

            if kind is None:
                # the channel itself is already reported as unknown
                continue

            reason = unsupported_action_reason(kind, rule.action)

            if reason is not None:
                problems.append(
                    ChannelConfigProblem(
                        location=(*rule_location, "action"),
                        message=f"route for event type '{event_type}': {reason}",
                        summary={
                            "event_type": event_type,
                            "channel": rule.channel,
                            "action": rule.action.value,
                        },
                    )
                )

    return problems


def _inbound_problems(
    kind: ChannelKind,
    name: str,
    channel: NotificationChannelConfig,
    location: tuple[str, ...],
) -> list[ChannelConfigProblem]:
    """Return the reasons an enabled inbound block cannot be accepted."""
    if not channel.inbound.enabled:
        return []

    summary = {"channel": name, "kind": kind.name}

    if not kind.supports_inbound:
        return [
            ChannelConfigProblem(
                location=(*location, "inbound", "enabled"),
                message=(
                    f"channel '{name}' enables inbound commands but kind "
                    f"'{kind.name}' does not support inbound"
                ),
                summary=summary,
            )
        ]

    problems: list[ChannelConfigProblem] = []

    if not any(sender.strip() for sender in channel.inbound.allowed_senders):
        problems.append(
            ChannelConfigProblem(
                location=(*location, "inbound", "allowed_senders"),
                message=(
                    f"channel '{name}' enables inbound commands without a sender "
                    "allowlist; add at least one sender id"
                ),
                summary=summary,
            )
        )

    missing = missing_required_credentials(kind, channel.credentials)

    if missing:
        problems.append(
            ChannelConfigProblem(
                location=(*location, "inbound", "enabled"),
                message=(
                    f"channel '{name}' enables inbound commands but kind "
                    f"'{kind.name}' requires credential(s) that are not "
                    f"configured: {', '.join(missing)}"
                ),
                summary=summary,
            )
        )

    return problems


def _camera_selection_problems(
    selections: Mapping[str, Sequence[str] | None],
    channels: Mapping[str, NotificationChannelConfig],
) -> list[ChannelConfigProblem]:
    """Return the reasons a camera channel selection names an unknown channel."""
    problems: list[ChannelConfigProblem] = []

    for camera_name, selection in selections.items():
        if selection is None:
            continue

        for index, name in enumerate(selection):
            if name == WEB_PUSH_CHANNEL or name in channels:
                continue

            defined = ", ".join(sorted(channels)) or "none"
            problems.append(
                ChannelConfigProblem(
                    location=(
                        "cameras",
                        camera_name,
                        "notifications",
                        "channels",
                        index,
                    ),
                    message=(
                        f"camera '{camera_name}' notification channel selection "
                        f"references unknown channel '{name}'; defined channels: "
                        f"{defined}; reserved names: {WEB_PUSH_CHANNEL}"
                    ),
                    summary={"camera": camera_name, "channel": name},
                )
            )

    return problems


def validate_notification_channels(
    channels_config: NotificationChannelsConfig,
    camera_routes: Mapping[str, NotificationRoutesConfig],
    camera_selections: Mapping[str, Sequence[str] | None] | None = None,
) -> None:
    """Validate channels, routes and camera selections against the registry.

    Args:
        channels_config: The notification_channels section.
        camera_routes: Per-camera routes, keyed by camera name.
        camera_selections: Channels each camera accepts, keyed by camera name.
            None selects every channel for that camera.

    Raises:
        ChannelConfigError: A channel kind, credential field, inbound block,
            route rule or camera selection does not match what the registry
            declares. The problems never contain a credential value.
    """
    problems: list[ChannelConfigProblem] = []

    for name, channel in channels_config.channels.items():
        location = ("notification_channels", "channels", name)
        kind = get_kind(channel.kind)

        if kind is None:
            problems.append(
                ChannelConfigProblem(
                    location=(*location, "kind"),
                    message=(
                        f"channel '{name}' uses unknown kind '{channel.kind}'; "
                        f"registered kinds: {', '.join(known_kind_names())}"
                    ),
                    summary={"channel": name, "kind": channel.kind},
                )
            )
            continue

        problems.extend(
            credential_problems(
                kind, name, channel.credentials, (*location, "credentials")
            )
        )
        problems.extend(_inbound_problems(kind, name, channel, location))

    problems.extend(
        _route_problems(
            channels_config.routes,
            channels_config.channels,
            ("notification_channels", "routes"),
        )
    )

    for camera_name, routes in camera_routes.items():
        problems.extend(
            _route_problems(
                routes,
                channels_config.channels,
                ("cameras", camera_name, "notification_routes"),
            )
        )

    if camera_selections:
        problems.extend(
            _camera_selection_problems(camera_selections, channels_config.channels)
        )

    if problems:
        raise ChannelConfigError(problems)


def redact_notification_channels(section: dict[str, Any]) -> None:
    """Replace every saved channel credential with the redaction sentinel.

    Args:
        section: The dumped notification_channels section. Mutated in place.
    """
    channels = section.get("channels")

    if not isinstance(channels, dict):
        return

    for channel in channels.values():
        if not isinstance(channel, dict):
            continue

        credentials = channel.get("credentials")

        if not isinstance(credentials, dict):
            continue

        for key in list(credentials):
            redact_credential(credentials, key)


def _round_trip_yaml() -> ruamel.yaml.YAML:
    yaml = ruamel.yaml.YAML()
    yaml.preserve_quotes = True
    return yaml


def _yaml_channel_credentials(data: Any) -> dict[str, dict[str, Any]]:
    """Return channel credential mappings of a parsed config, keyed by channel."""
    if not isinstance(data, dict):
        return {}

    section = data.get("notification_channels")

    if not isinstance(section, dict):
        return {}

    channels = section.get("channels")

    if not isinstance(channels, dict):
        return {}

    credentials: dict[str, dict[str, Any]] = {}

    for name, channel in channels.items():
        if isinstance(channel, dict) and isinstance(channel.get("credentials"), dict):
            credentials[str(name)] = channel["credentials"]

    return credentials


def redact_channel_credentials_yaml(raw_config: str) -> str:
    """Return raw config YAML with every saved channel credential redacted.

    Args:
        raw_config: The saved config file text.

    Returns:
        The text with channel credential values replaced by the redaction
        sentinel. The text is returned unchanged when it holds no saved
        channel credential.

    Raises:
        ruamel.yaml.YAMLError: The text is not valid YAML.
    """
    yaml = _round_trip_yaml()
    data = yaml.load(raw_config)
    credentials = _yaml_channel_credentials(data)
    changed = False

    for channel_credentials in credentials.values():
        for key in list(channel_credentials):
            if channel_credentials[key] not in (None, ""):
                channel_credentials[key] = REDACTED_CREDENTIAL_SENTINEL
                changed = True

    if not changed:
        return raw_config

    buffer = StringIO()
    yaml.dump(data, buffer)
    return buffer.getvalue()


def restore_masked_channel_credentials(
    new_config: str, saved_config: str
) -> tuple[str, str | None]:
    """Replace redacted channel credentials in submitted YAML with saved values.

    Args:
        new_config: The submitted config file text.
        saved_config: The saved config file text the redacted values came from.

    Returns:
        The submitted text with every redacted credential replaced by its saved
        value, and None. When a redacted credential has no saved value the
        submitted text is returned unchanged with a readable error message.

    Raises:
        ruamel.yaml.YAMLError: Either text is not valid YAML.
    """
    yaml = _round_trip_yaml()
    new_data = yaml.load(new_config)
    new_credentials = _yaml_channel_credentials(new_data)
    masked = [
        (name, key)
        for name, channel_credentials in new_credentials.items()
        for key, value in channel_credentials.items()
        if value == REDACTED_CREDENTIAL_SENTINEL
    ]

    if not masked:
        return new_config, None

    saved_credentials = _yaml_channel_credentials(yaml.load(saved_config or "{}"))

    for name, key in masked:
        saved_value = saved_credentials.get(name, {}).get(key)

        if saved_value is None or saved_value == REDACTED_CREDENTIAL_SENTINEL:
            return new_config, (
                f"Channel '{name}' credential '{key}' holds the redacted placeholder "
                "but no saved value exists; enter the real value"
            )

        new_credentials[name][key] = saved_value

    buffer = StringIO()
    yaml.dump(new_data, buffer)
    return buffer.getvalue(), None
