"""Static registry of supported brand camera providers.

A provider is declared exactly once, here: which capabilities it supports,
which scope discovery uses, which credential fields an account needs, which
documented interface the adapter talks to and which constraints an
administrator has to know before connecting a camera. Config validation,
capability gating, the admin API and the settings UI all read these
declarations, so an unregistered provider is refused everywhere with the same
readable reason.

The module deliberately imports nothing from Frigate beyond the shared error
types: config validation and credential redaction import it, and they must not
pull a provider adapter or the config models into an import cycle.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from myVision.brand_camera.errors import UnknownProviderError


class BrandCapability(str, Enum):
    """A capability a provider can declare support for."""

    discovery = "discovery"
    live_stream = "live_stream"
    event_clips = "event_clips"


class DiscoveryScope(str, Enum):
    """Where a provider looks for the cameras of an account."""

    account = "account"
    lan = "lan"


class CredentialKind(str, Enum):
    """Value kind a declared credential field holds."""

    username = "username"
    password = "password"
    token = "token"
    host = "host"
    region = "region"


class InterfaceSource(str, Enum):
    """Kind of interface an adapter is allowed to use."""

    official_cloud_api = "official_cloud_api"
    vendor_documented_local_interface = "vendor_documented_local_interface"


@dataclass(frozen=True)
class CredentialField:
    """One credential field an account of a provider has to provide.

    Every declared field is a credential: it is masked in every response and
    export, and only an explicit admin reveal returns the saved value.
    """

    name: str
    title: str
    kind: CredentialKind
    required: bool
    description: str


@dataclass(frozen=True)
class ProviderInterface:
    """The documented interface an adapter is allowed to call."""

    source: InterfaceSource
    documentation: str
    endpoints: tuple[str, ...]
    min_version: str | None = None


@dataclass(frozen=True)
class ProviderConstraints:
    """What an administrator has to know before connecting a camera."""

    supported_models: tuple[str, ...]
    required_firmware: str
    network_requirements: tuple[str, ...]
    capability_gaps: tuple[str, ...]
    known_limitations: tuple[str, ...]
    stream_source_ttl_seconds: int | None = None


@dataclass(frozen=True)
class BrandProvider:
    """One registered provider and everything declared about it."""

    id: str
    display_name: str
    capabilities: frozenset[BrandCapability]
    discovery_scope: DiscoveryScope
    credential_fields: tuple[CredentialField, ...]
    interface: ProviderInterface
    constraints: ProviderConstraints


_REOLINK = BrandProvider(
    id="reolink",
    display_name="Reolink",
    capabilities=frozenset({BrandCapability.discovery, BrandCapability.live_stream}),
    discovery_scope=DiscoveryScope.lan,
    credential_fields=(
        CredentialField(
            name="host",
            title="Host",
            kind=CredentialKind.host,
            required=True,
            description=(
                "Hostname or IP address of the Reolink camera or NVR, without a "
                "scheme, path or credentials. An explicit port applies to the "
                "HTTP endpoint; the RTSP main stream always uses port 554."
            ),
        ),
        CredentialField(
            name="username",
            title="Username",
            kind=CredentialKind.username,
            required=True,
            description="Local device account user name used for the CGI login.",
        ),
        CredentialField(
            name="password",
            title="Password",
            kind=CredentialKind.password,
            required=True,
            description="Local device account password used for the CGI login.",
        ),
    ),
    interface=ProviderInterface(
        source=InterfaceSource.vendor_documented_local_interface,
        documentation=(
            "Reolink HTTP CGI API (POST /cgi-bin/api.cgi with the Login, "
            "GetDevInfo, GetChannelStatus and GetEnc commands) and the "
            "documented RTSP main stream path."
        ),
        endpoints=(
            "POST /cgi-bin/api.cgi?cmd=Login",
            "POST /cgi-bin/api.cgi?cmd=GetDevInfo",
            "POST /cgi-bin/api.cgi?cmd=GetChannelStatus",
            "POST /cgi-bin/api.cgi?cmd=GetEnc",
            "rtsp://<host>:554/<codec>Preview_<channel>_main",
        ),
        min_version=None,
    ),
    constraints=ProviderConstraints(
        supported_models=(
            "Reolink IP cameras and NVRs that answer the documented CGI "
            "commands and expose an RTSP main stream",
        ),
        required_firmware=(
            "Firmware that exposes the documented /cgi-bin/api.cgi commands. "
            "The adapter verifies every response and refuses a device that "
            "does not answer them."
        ),
        network_requirements=(
            "The server must reach the device host over HTTP and RTSP.",
            "RTSP port 554 must be open on the device.",
            "No cloud account and no outbound internet access is used.",
        ),
        capability_gaps=(
            "Event clips are not supported. The adapter does not download "
            "clips through an undocumented interface.",
        ),
        known_limitations=(
            "One account describes one device host. An NVR is discovered as "
            "one device per channel.",
            "The resolved stream source embeds the account credentials and "
            "stays valid until those credentials change.",
            "Sub streams, PTZ control and two way audio are not exposed.",
        ),
        stream_source_ttl_seconds=None,
    ),
)


_PROVIDERS: tuple[BrandProvider, ...] = (_REOLINK,)

_BY_ID: dict[str, BrandProvider] = {provider.id: provider for provider in _PROVIDERS}

_CAPABILITY_TITLES: dict[BrandCapability, str] = {
    BrandCapability.discovery: "camera discovery",
    BrandCapability.live_stream: "live stream",
    BrandCapability.event_clips: "event clips",
}


def list_providers() -> tuple[BrandProvider, ...]:
    """Return every registered provider in registration order."""
    return _PROVIDERS


def known_provider_ids() -> tuple[str, ...]:
    """Return the identifier of every registered provider."""
    return tuple(provider.id for provider in _PROVIDERS)


def get_provider(provider_id: str) -> BrandProvider | None:
    """Return one provider, or None when the identifier is not registered."""
    return _BY_ID.get(provider_id)


def require_provider(provider_id: str) -> BrandProvider:
    """Return one provider or raise for an unregistered identifier.

    Args:
        provider_id: Identifier the caller asked for.

    Returns:
        The registered provider.

    Raises:
        UnknownProviderError: The identifier is not in the registry.
    """
    provider = _BY_ID.get(provider_id)

    if provider is None:
        supported = ", ".join(known_provider_ids()) or "none"
        raise UnknownProviderError(
            f"Brand '{provider_id}' is not supported; supported brands: {supported}"
        )

    return provider


def provider_capabilities(provider_id: str) -> frozenset[BrandCapability]:
    """Return the capabilities a provider declares.

    Args:
        provider_id: Identifier of a registered provider.

    Returns:
        The declared capabilities.

    Raises:
        UnknownProviderError: The identifier is not in the registry.
    """
    return require_provider(provider_id).capabilities


def provider_constraints(provider_id: str) -> ProviderConstraints:
    """Return the constraints a provider declares.

    Args:
        provider_id: Identifier of a registered provider.

    Returns:
        The declared constraints.

    Raises:
        UnknownProviderError: The identifier is not in the registry.
    """
    return require_provider(provider_id).constraints


def credential_fields(provider_id: str) -> tuple[CredentialField, ...]:
    """Return the credential fields an account of a provider declares.

    Args:
        provider_id: Identifier of a registered provider.

    Returns:
        The declared credential fields.

    Raises:
        UnknownProviderError: The identifier is not in the registry.
    """
    return require_provider(provider_id).credential_fields


def credential_field_names(provider_id: object) -> tuple[str, ...]:
    """Return the credential field names of a provider, or an empty tuple.

    Redaction uses this on values that may come from an unvalidated config, so
    an unknown identifier answers with no declared field instead of raising.

    Args:
        provider_id: Identifier read from a configuration value.

    Returns:
        The declared credential field names, or an empty tuple.
    """
    if not isinstance(provider_id, str):
        return ()

    provider = _BY_ID.get(provider_id)

    if provider is None:
        return ()

    return tuple(field.name for field in provider.credential_fields)


def supports(provider_id: str, capability: BrandCapability) -> bool:
    """Return whether a provider declares a capability.

    Args:
        provider_id: Identifier of a registered provider.
        capability: Capability the caller wants to use.

    Returns:
        True when the provider declares the capability.

    Raises:
        UnknownProviderError: The identifier is not in the registry.
    """
    return capability in require_provider(provider_id).capabilities


def unsupported_capability_reason(
    provider_id: str, capability: BrandCapability
) -> str | None:
    """Return a readable reason when a provider does not declare a capability.

    Args:
        provider_id: Identifier of a registered provider.
        capability: Capability the caller wants to use.

    Returns:
        None when the provider declares the capability, otherwise a readable
        reason naming the provider and the missing capability.

    Raises:
        UnknownProviderError: The identifier is not in the registry.
    """
    provider = require_provider(provider_id)

    if capability in provider.capabilities:
        return None

    title = _CAPABILITY_TITLES.get(capability, capability.value)
    return f"{provider.display_name} does not support {title}"


def require_capability(provider_id: str, capability: BrandCapability) -> None:
    """Raise when a provider does not declare a capability.

    Args:
        provider_id: Identifier of a registered provider.
        capability: Capability the caller wants to use.

    Raises:
        UnknownProviderError: The identifier is not in the registry.
        CapabilityNotDeclaredError: The provider does not declare the
            capability. The reason is readable and names the provider.
    """
    reason = unsupported_capability_reason(provider_id, capability)

    if reason is not None:
        raise CapabilityNotDeclaredError(reason)


class CapabilityNotDeclaredError(ValueError):
    """A provider does not declare the capability an operation needs."""


__all__ = [
    "BrandCapability",
    "BrandProvider",
    "CapabilityNotDeclaredError",
    "CredentialField",
    "CredentialKind",
    "DiscoveryScope",
    "InterfaceSource",
    "ProviderConstraints",
    "ProviderInterface",
    "credential_field_names",
    "credential_fields",
    "get_provider",
    "known_provider_ids",
    "list_providers",
    "provider_capabilities",
    "provider_constraints",
    "require_capability",
    "require_provider",
    "supports",
    "unsupported_capability_reason",
]
