"""Internal metadata repository contract for single-node and cluster adapters."""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field
from typing import Any, Protocol


class MetadataRepositoryError(RuntimeError):
    """Raised when a metadata repository operation fails."""


class InvalidRepositoryQuery(MetadataRepositoryError, ValueError):
    """Raised when an event query is invalid or has a bad cursor."""


@dataclass(frozen=True, slots=True)
class SiteRecord:
    site_id: str
    name: str
    semantic_search_enabled: bool | None = None
    retention_days: int | None = None
    capacity_budget: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CameraRecord:
    camera_id: str
    site_id: str
    display_name: str | None = None
    camera_groups: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EdgeNodeRecord:
    node_id: str
    site_id: str | None
    version: str = "0.0.0"
    capabilities: frozenset[str] = frozenset()
    capacity: dict[str, Any] = field(default_factory=dict)
    healthy: bool = True
    registered_at: float = 0.0


@dataclass(frozen=True, slots=True)
class EventRecord:
    event_id: str
    site_id: str
    camera_id: str
    label: str
    start_time: float
    end_time: float | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    has_clip: bool = False
    has_snapshot: bool = False


@dataclass(frozen=True, slots=True)
class EventQuery:
    """Query for events ordered newest first by (start_time, event_id).

    ``None`` means unrestricted while an empty set matches no records.
    Time bounds use overlap semantics against an event's start and end time.
    """

    site_ids: frozenset[str] | None = None
    camera_ids: frozenset[str] | None = None
    labels: frozenset[str] | None = None
    start_time: float | None = None
    end_time: float | None = None
    limit: int = 50
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class EventPage:
    items: tuple[EventRecord, ...]
    next_cursor: str | None = None


class MetadataRepository(Protocol):
    """Persistence boundary for sites, nodes, cameras, and event metadata."""

    def upsert_site(self, site: SiteRecord) -> None: ...

    def get_site(self, site_id: str) -> SiteRecord | None: ...

    def list_sites(self) -> list[SiteRecord]: ...

    def upsert_camera(self, camera: CameraRecord) -> None: ...

    def get_camera(self, camera_id: str) -> CameraRecord | None: ...

    def list_cameras(self, *, site_id: str | None = None) -> list[CameraRecord]: ...

    def upsert_node(self, node: EdgeNodeRecord) -> None: ...

    def get_node(self, node_id: str) -> EdgeNodeRecord | None: ...

    def list_nodes(self, *, site_id: str | None = None) -> list[EdgeNodeRecord]: ...

    def save_event(self, event: EventRecord) -> None: ...

    def get_event(self, event_id: str) -> EventRecord | None: ...

    def list_events(self, query: EventQuery) -> EventPage: ...

    def delete_event(self, event_id: str) -> bool: ...

    def close(self) -> None: ...


def encode_event_cursor(start_time: float, event_id: str) -> str:
    """Encode the last event sort key as an opaque pagination cursor."""
    payload = json.dumps([start_time, event_id], separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii")


def decode_event_cursor(cursor: str) -> tuple[float, str]:
    """Decode an opaque event cursor and reject malformed tokens."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        payload = json.loads(raw)
        if (
            not isinstance(payload, list)
            or len(payload) != 2
            or isinstance(payload[0], bool)
            or not isinstance(payload[1], str)
        ):
            raise ValueError("cursor payload must be [start_time, event_id]")
        return float(payload[0]), payload[1]
    except (
        binascii.Error,
        TypeError,
        ValueError,
        UnicodeDecodeError,
    ) as exc:
        raise InvalidRepositoryQuery("Invalid event cursor") from exc


def validate_event_query(query: EventQuery) -> tuple[float, str] | None:
    """Validate common query constraints and return the decoded cursor key."""
    if query.limit <= 0:
        raise InvalidRepositoryQuery("Event query limit must be positive")
    if query.cursor is None:
        return None
    return decode_event_cursor(query.cursor)
