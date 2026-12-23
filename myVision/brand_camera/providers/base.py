"""Adapter contract every brand camera provider implements.

An adapter only talks to the interface its registry entry declares, never to a
reverse engineered or scraped one, and it never writes configuration: it turns
an account plus a device into data the rest of Frigate consumes. Every failure
is a classified :class:`BrandCameraError` whose message cannot carry a
credential.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field

from myVision.brand_camera.errors import BrandCameraError, BrandCameraFailure
from myVision.brand_camera.registry import (
    BrandCapability,
    CredentialKind,
    require_provider,
    unsupported_capability_reason,
)

# Credential kinds whose values are removed from every message and log line.
_SECRET_KINDS = frozenset(
    {CredentialKind.username, CredentialKind.password, CredentialKind.token}
)


@dataclass(frozen=True)
class BrandAccountCredentials:
    """The saved credentials of one configured brand account.

    Attributes:
        account_id: Identifier of the account in the configuration.
        provider: Identifier of the registered provider.
        values: Declared credential field values, keyed by field name.
    """

    account_id: str
    provider: str
    values: Mapping[str, str] = field(default_factory=dict)

    def get(self, name: str) -> str:
        """Return one credential value, or an empty string when it is unset."""
        value = self.values.get(name)
        return value if isinstance(value, str) else ""

    def secrets(self) -> tuple[str, ...]:
        """Return the values that must never appear in a message or a log."""
        provider = require_provider(self.provider)
        declared = {f.name: f.kind for f in provider.credential_fields}

        return tuple(
            value
            for name, value in self.values.items()
            if isinstance(value, str) and value and declared.get(name) in _SECRET_KINDS
        )


@dataclass(frozen=True)
class BrandDevice:
    """One camera a provider found for an account.

    Attributes:
        device_id: Stable identifier inside the account.
        name: Display name the provider reports.
        online: Whether the device currently reports itself online.
        available: Whether the device can be connected right now.
        constraint_message: Readable reason when a constraint is not met.
    """

    device_id: str
    name: str
    online: bool
    available: bool = True
    constraint_message: str | None = None


@dataclass(frozen=True)
class BrandStream:
    """A stream source go2rtc can consume directly.

    Attributes:
        source: Non restricted go2rtc source, such as an rtsp address.
        device_id: Stable identifier of the device inside the account.
        device_name: Display name the provider reports.
        codec: Video codec the provider reported, when it reports one.
        expires_at: Unix time the source stops working, when it is short lived.
        width: Stream width the provider reported, when it reports one.
        height: Stream height the provider reported, when it reports one.
    """

    source: str
    device_id: str
    device_name: str
    codec: str | None = None
    expires_at: float | None = None
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class BrandEventClip:
    """One event clip a provider can hand over.

    Attributes:
        clip_id: Identifier of the clip inside the account.
        name: Display name for the exported clip.
        started_at: Unix time the clip starts at.
        duration: Clip length in seconds, when the provider reports one.
    """

    clip_id: str
    name: str
    started_at: float
    duration: float | None = None


class BrandCameraAdapter(ABC):
    """Base class for provider adapters.

    Subclasses implement the capabilities their registry entry declares. The
    default implementations of the remaining operations refuse with a readable
    reason instead of returning an empty result.
    """

    provider_id: str

    def _unsupported(self, capability: BrandCapability) -> BrandCameraError:
        reason = unsupported_capability_reason(self.provider_id, capability)
        return BrandCameraError(
            BrandCameraFailure.capability_unsupported,
            reason or f"{self.provider_id} does not support {capability.value}",
            provider=self.provider_id,
        )

    @abstractmethod
    def discover(self, account: BrandAccountCredentials) -> list[BrandDevice]:
        """Return the cameras visible for an account.

        Args:
            account: Saved credentials of the account.

        Returns:
            The discovered devices. An account without devices raises a
            classified error instead of returning an empty list.

        Raises:
            BrandCameraError: The operation failed for a classified reason.
        """

    @abstractmethod
    def resolve_stream(
        self, account: BrandAccountCredentials, device_id: str
    ) -> BrandStream:
        """Return the live stream source of one device.

        Args:
            account: Saved credentials of the account.
            device_id: Stable identifier of the device inside the account.

        Returns:
            The stream source go2rtc can consume.

        Raises:
            BrandCameraError: The operation failed for a classified reason.
        """

    def event_clip(
        self, account: BrandAccountCredentials, device_id: str, clip_id: str
    ) -> BrandEventClip:
        """Return the metadata of one event clip.

        Args:
            account: Saved credentials of the account.
            device_id: Stable identifier of the device inside the account.
            clip_id: Identifier of the clip inside the account.

        Returns:
            The clip metadata.

        Raises:
            BrandCameraError: The provider does not declare event clips, or the
                operation failed for a classified reason.
        """
        raise self._unsupported(BrandCapability.event_clips)

    def download_event_clip(
        self,
        account: BrandAccountCredentials,
        device_id: str,
        clip_id: str,
        destination: str,
    ) -> None:
        """Download one event clip to a destination path.

        Args:
            account: Saved credentials of the account.
            device_id: Stable identifier of the device inside the account.
            clip_id: Identifier of the clip inside the account.
            destination: Path the clip must be written to.

        Raises:
            BrandCameraError: The provider does not declare event clips, or the
                download failed for a classified reason.
        """
        raise self._unsupported(BrandCapability.event_clips)


__all__ = [
    "BrandAccountCredentials",
    "BrandCameraAdapter",
    "BrandDevice",
    "BrandEventClip",
    "BrandStream",
]
