"""Compatibility matrix between single-node and cluster scale adapters."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class AdapterMode(str, Enum):
    """Deployment mode of an adapter implementation."""

    SINGLE_NODE = "single-node"
    CLUSTER = "cluster"


class CompatibilityArea(str, Enum):
    """External semantic area covered by the compatibility matrix."""

    CONFIG_QUERY = "config-query"
    EVENT_QUERY = "event-query"
    MEDIA_LOCATION = "media-location"
    VECTOR_QUERY = "vector-query"


class AdapterStatus(str, Enum):
    """Implementation status of a matrix entry."""

    IMPLEMENTED = "implemented"
    NOT_IMPLEMENTED = "not_implemented"


@dataclass(frozen=True)
class CompatibilityEntry:
    """One compatibility matrix cell."""

    area: CompatibilityArea
    mode: AdapterMode
    status: AdapterStatus
    notes: str


COMPATIBILITY_MATRIX: tuple[CompatibilityEntry, ...] = (
    CompatibilityEntry(
        area=CompatibilityArea.CONFIG_QUERY,
        mode=AdapterMode.SINGLE_NODE,
        status=AdapterStatus.IMPLEMENTED,
        notes="Reference in-memory configuration query adapter.",
    ),
    CompatibilityEntry(
        area=CompatibilityArea.EVENT_QUERY,
        mode=AdapterMode.SINGLE_NODE,
        status=AdapterStatus.IMPLEMENTED,
        notes="Reference metadata repository adapter.",
    ),
    CompatibilityEntry(
        area=CompatibilityArea.MEDIA_LOCATION,
        mode=AdapterMode.SINGLE_NODE,
        status=AdapterStatus.IMPLEMENTED,
        notes="Reference local media locator adapter.",
    ),
    CompatibilityEntry(
        area=CompatibilityArea.VECTOR_QUERY,
        mode=AdapterMode.SINGLE_NODE,
        status=AdapterStatus.IMPLEMENTED,
        notes=(
            "SQLite eventvector vector store adapter and in-memory reference adapter."
        ),
    ),
    CompatibilityEntry(
        area=CompatibilityArea.CONFIG_QUERY,
        mode=AdapterMode.CLUSTER,
        status=AdapterStatus.NOT_IMPLEMENTED,
        notes=(
            "Pending control-plane versioned configuration resource adapter; "
            "see tasks 2.3 and 9.3."
        ),
    ),
    CompatibilityEntry(
        area=CompatibilityArea.EVENT_QUERY,
        mode=AdapterMode.CLUSTER,
        status=AdapterStatus.NOT_IMPLEMENTED,
        notes=(
            "Pending PostgreSQL metadata repository adapter; see tasks 2.1, 5.3 "
            "and 9.4."
        ),
    ),
    CompatibilityEntry(
        area=CompatibilityArea.MEDIA_LOCATION,
        mode=AdapterMode.CLUSTER,
        status=AdapterStatus.NOT_IMPLEMENTED,
        notes=(
            "Pending edge media index and authorization adapter; see tasks 5.4 and 5.6."
        ),
    ),
    CompatibilityEntry(
        area=CompatibilityArea.VECTOR_QUERY,
        mode=AdapterMode.CLUSTER,
        status=AdapterStatus.IMPLEMENTED,
        notes=(
            "Cluster vector store contract adapter over remote vector service "
            "transport."
        ),
    ),
)


def matrix_entry(
    area: CompatibilityArea,
    mode: AdapterMode,
) -> CompatibilityEntry:
    """Return the matrix entry for ``area`` and ``mode``."""
    for entry in COMPATIBILITY_MATRIX:
        if entry.area == area and entry.mode == mode:
            return entry
    raise KeyError(f"missing compatibility entry for {area.value}/{mode.value}")
