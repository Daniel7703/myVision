"""Registry of supported channel kinds and their declared capabilities.

A channel kind declares everything the channel layer needs to know about it in
one place: the actions it supports, the credential fields it reads, the runtime
components it requires, how it reports failures, the attachment limits it
accepts, the creation template it fills in and whether it can receive commands.
Config validation, capability gating, availability checks and the admin API all
read these declarations, so a kind is described exactly once.
"""

from __future__ import annotations

import importlib.util
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from myVision.notification_channels.actions import ChannelAction
from myVision.notification_channels.errors import ChannelConfigProblem

logger = logging.getLogger(__name__)


class CredentialType(str, Enum):
    """Value type a credential field declares."""

    string = "string"
    integer = "integer"
    boolean = "boolean"


def matches_credential_type(value: Any, declared: CredentialType) -> bool:
    """Return whether a configured value has the declared credential type."""
    if declared is CredentialType.string:
        return isinstance(value, str)
    if declared is CredentialType.integer:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, bool)


@dataclass(frozen=True)
class CredentialField:
    """A single credential a channel kind reads.

    Attributes:
        name: Key inside the channel's ``credentials`` mapping.
        type: Declared value type.
        required: Whether the channel is unusable without the field.
        sensitive: Whether the value is a secret.
        description: Readable description shown to admins.
        default: Value the creation template fills in, None when the field has
            no default. A default is never a secret.
    """

    name: str
    type: CredentialType
    required: bool
    sensitive: bool
    description: str = ""
    default: Any = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type.value,
            "required": self.required,
            "sensitive": self.sensitive,
            "description": self.description,
            "default": self.default,
        }


@dataclass(frozen=True)
class RuntimeComponent:
    """A runtime component a channel kind needs before it can be used.

    Attributes:
        name: Readable component name.
        description: What the component is used for.
        install_method: How an operator installs it when it is missing.
        probe: Returns whether the component is available right now.
    """

    name: str
    description: str
    install_method: str
    probe: Callable[[], bool]

    def is_available(self) -> bool:
        try:
            return bool(self.probe())
        except (ImportError, OSError, ValueError) as err:
            logger.debug("Probe for runtime component %s failed: %s", self.name, err)
            return False

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "install_method": self.install_method,
            "available": self.is_available(),
        }


def python_module_component(module: str, install_method: str) -> RuntimeComponent:
    """Declare an importable Python module as a runtime component."""
    return RuntimeComponent(
        name=f"python module {module}",
        description=f"Python module '{module}'",
        install_method=install_method,
        probe=lambda: importlib.util.find_spec(module) is not None,
    )


@dataclass(frozen=True)
class PlatformRequirements:
    """Where a channel kind can run and what it needs at runtime.

    Attributes:
        required_components: Components that must be available for the kind to
            be usable.
        notes: Readable notes about the platform the kind targets.
    """

    required_components: tuple[RuntimeComponent, ...]
    notes: str = ""

    def missing_components(self) -> tuple[RuntimeComponent, ...]:
        return tuple(
            component
            for component in self.required_components
            if not component.is_available()
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "notes": self.notes,
            "required_components": [
                component.as_dict() for component in self.required_components
            ],
        }


@dataclass(frozen=True)
class FailureSemantics:
    """How a channel kind reports failures.

    Every failure is retried up to the configured attempt limit. The
    classification only shapes the readable reason, it never changes the bound.

    Attributes:
        summary: Readable description of how failures are reported.
        permanent_statuses: HTTP status codes the platform reports for a
            request that will not succeed when repeated unchanged.
    """

    summary: str
    permanent_statuses: frozenset[int] = frozenset()

    def is_permanent(self, status_code: int) -> bool:
        return status_code in self.permanent_statuses

    def as_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary,
            "permanent_statuses": sorted(self.permanent_statuses),
            "retries": "bounded by the channel max_attempts setting",
        }


@dataclass(frozen=True)
class AttachmentLimits:
    """Attachment limits a channel kind accepts.

    Attributes:
        max_size_bytes: Largest attachment the platform accepts.
        formats: Lowercase file extensions the platform accepts.
    """

    max_size_bytes: int
    formats: frozenset[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "max_size_bytes": self.max_size_bytes,
            "formats": sorted(self.formats),
        }


@dataclass(frozen=True)
class ChannelKind:
    """Everything the channel layer knows about one kind of channel.

    Attributes:
        name: Registry name referenced by channel configuration.
        description: Readable description shown to admins.
        actions: Actions the kind supports.
        credential_fields: Credential fields the kind reads.
        platform_requirements: Runtime components and platform notes.
        failure_semantics: How the kind reports failures.
        attachment_limits: Attachment size and format limits.
        supports_target_override: Whether a request may name a destination
            other than the one the credentials default to.
        delivery_defaults: Creation template for the delivery parameters of a
            channel instance, keyed by configuration field name.
        supports_inbound: Whether the kind can receive commands from a sender
            and drive the chat agent with them.
    """

    name: str
    description: str
    actions: frozenset[ChannelAction]
    credential_fields: tuple[CredentialField, ...]
    platform_requirements: PlatformRequirements
    failure_semantics: FailureSemantics
    attachment_limits: AttachmentLimits
    supports_target_override: bool = False
    delivery_defaults: Mapping[str, Any] = field(default_factory=dict)
    supports_inbound: bool = False

    def credential_field(self, name: str) -> CredentialField | None:
        return next(
            (field for field in self.credential_fields if field.name == name), None
        )

    def supports(self, action: ChannelAction) -> bool:
        return action in self.actions

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "actions": sorted(action.value for action in self.actions),
            "credential_fields": [field.as_dict() for field in self.credential_fields],
            "platform_requirements": self.platform_requirements.as_dict(),
            "failure_semantics": self.failure_semantics.as_dict(),
            "attachment_limits": self.attachment_limits.as_dict(),
            "supports_target_override": self.supports_target_override,
            "delivery_defaults": dict(self.delivery_defaults),
            "supports_inbound": self.supports_inbound,
        }


_KINDS: dict[str, ChannelKind] = {}


def register_kind(kind: ChannelKind) -> None:
    """Add a channel kind to the registry.

    Raises:
        ValueError: A different kind is already registered under the name.
    """
    existing = _KINDS.get(kind.name)

    if existing is not None and existing != kind:
        raise ValueError(f"channel kind '{kind.name}' is already registered")

    _KINDS[kind.name] = kind


def unregister_kind(name: str) -> None:
    """Remove a channel kind from the registry if it is registered."""
    _KINDS.pop(name, None)


def get_kind(name: str) -> ChannelKind | None:
    """Return the registered kind, or None when the name is unknown."""
    return _KINDS.get(name)


def list_kinds() -> list[ChannelKind]:
    """Return every registered kind, ordered by name."""
    return [_KINDS[name] for name in sorted(_KINDS)]


def known_kind_names() -> tuple[str, ...]:
    """Return the names of every registered kind, ordered by name."""
    return tuple(sorted(_KINDS))


def unsupported_action_reason(kind: ChannelKind, action: ChannelAction) -> str | None:
    """Return why the kind refuses an action, or None when it supports it."""
    if kind.supports(action):
        return None

    supported = ", ".join(sorted(supported.value for supported in kind.actions))
    return (
        f"channel kind '{kind.name}' does not support action '{action.value}'; "
        f"supported actions: {supported}"
    )


def missing_component_reason(kind: ChannelKind) -> str | None:
    """Return why the kind cannot run, or None when every component is present."""
    missing = kind.platform_requirements.missing_components()

    if not missing:
        return None

    names = ", ".join(component.name for component in missing)
    installs = "; ".join(
        f"{component.name}: {component.install_method}" for component in missing
    )
    return (
        f"channel kind '{kind.name}' requires runtime components that are not "
        f"available: {names} ({installs})"
    )


def credential_problems(
    kind: ChannelKind,
    channel_name: str,
    credentials: Mapping[str, Any],
    location: tuple[str, ...],
) -> list[ChannelConfigProblem]:
    """Return the reasons configured credentials do not match the declaration.

    Args:
        kind: Kind the channel instance declares.
        channel_name: Name of the channel instance.
        credentials: Configured credential values.
        location: Config key path of the credentials mapping.

    Returns:
        One problem per undeclared field and per field whose value does not
        have the declared type. Messages never contain a credential value.
    """
    problems: list[ChannelConfigProblem] = []

    for name in credentials:
        if kind.credential_field(name) is not None:
            continue

        declared = ", ".join(
            credential_field.name for credential_field in kind.credential_fields
        )
        problems.append(
            ChannelConfigProblem(
                location=(*location, name),
                message=(
                    f"channel '{channel_name}' credential '{name}' is not declared by "
                    f"kind '{kind.name}'; declared credentials: {declared}"
                ),
                summary={"channel": channel_name, "credential": name},
            )
        )

    for credential_field in kind.credential_fields:
        if credential_field.name not in credentials:
            continue

        if matches_credential_type(
            credentials[credential_field.name], credential_field.type
        ):
            continue

        problems.append(
            ChannelConfigProblem(
                location=(*location, credential_field.name),
                message=(
                    f"channel '{channel_name}' credential '{credential_field.name}' "
                    f"must be a {credential_field.type.value}"
                ),
                summary={"channel": channel_name, "credential": credential_field.name},
            )
        )

    return problems


def missing_required_credentials(
    kind: ChannelKind, credentials: Mapping[str, Any]
) -> tuple[str, ...]:
    """Return the names of required credential fields that are not configured."""
    return tuple(
        field.name
        for field in kind.credential_fields
        if field.required
        and (field.name not in credentials or credentials[field.name] == "")
    )
