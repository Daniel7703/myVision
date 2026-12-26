"""Internal media location and playback authorization contract."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote


class MediaLocatorError(RuntimeError):
    """Raised when media lookup or authorization fails."""


class MediaNotFoundError(MediaLocatorError):
    """Raised when no media location is registered for the identifier."""


class MediaAccessDeniedError(MediaLocatorError):
    """Raised when a subject is not allowed to access the media."""


class MediaUnavailableError(MediaLocatorError):
    """Raised when media exists but is unavailable for playback."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"Media unavailable: {reason}")


@dataclass(frozen=True, slots=True)
class MediaLocation:
    media_id: str
    event_id: str
    camera_id: str
    kind: str
    node_id: str | None
    uri: str
    available: bool = True
    unavailable_reason: str | None = None
    expires_at: float | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "media_id": self.media_id,
            "event_id": self.event_id,
            "camera_id": self.camera_id,
            "kind": self.kind,
            "node_id": self.node_id,
            "uri": self.uri,
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True, slots=True)
class MediaAccessGrant:
    media_id: str
    subject: str
    url: str
    expires_at: float
    node_id: str | None
    kind: str

    def to_dict(self) -> dict[str, object]:
        return {
            "media_id": self.media_id,
            "subject": self.subject,
            "url": self.url,
            "expires_at": self.expires_at,
            "node_id": self.node_id,
            "kind": self.kind,
        }


class MediaAccessPolicy(Protocol):
    def can_access(self, subject: str, location: MediaLocation) -> bool: ...


class MediaLocator(Protocol):
    """Tracks media locations and issues short-lived playback grants."""

    def put(self, location: MediaLocation) -> None: ...

    def get(self, media_id: str) -> MediaLocation | None: ...

    def update_availability(
        self,
        media_id: str,
        *,
        available: bool,
        reason: str | None = None,
    ) -> None: ...

    def set_node_availability(
        self,
        node_id: str,
        *,
        available: bool,
        reason: str | None = None,
    ) -> None: ...

    def issue_access(
        self,
        media_id: str,
        subject: str,
        policy: MediaAccessPolicy,
        *,
        ttl_seconds: int = 300,
        now: float | None = None,
    ) -> MediaAccessGrant: ...

    def close(self) -> None: ...


def build_media_access_url(
    location: MediaLocation, subject: str, expires_at: float
) -> str:
    """Build a placeholder signed URL used by reference adapters."""
    separator = "&" if "?" in location.uri else "?"
    encoded_subject = quote(subject, safe="")
    return (
        f"{location.uri}{separator}subject={encoded_subject}&expires={int(expires_at)}"
    )
