"""TTL cache and cardinality controls for control-plane metrics and stats."""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

DEFAULT_METRICS_CACHE_TTL_SECONDS = 15.0
DEFAULT_METRICS_CACHE_MAX_ENTRIES = 256
MAX_EVENT_METRIC_SERIES = 2000
MAX_EVENT_LABELS_PER_CAMERA = 100

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class CacheLookup:
    """Result of a cache lookup with hit metadata."""

    value: Any
    hit: bool
    refreshed_at: float
    expires_at: float


@dataclass(slots=True)
class _CacheEntry:
    value: Any
    refreshed_at: float
    expires_at: float


class MetricsAggregationCache:
    """Thread-safe TTL cache for expensive metric and stats aggregation results."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_METRICS_CACHE_TTL_SECONDS,
        max_entries: int = DEFAULT_METRICS_CACHE_MAX_ENTRIES,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._ttl_seconds = float(ttl_seconds)
        self._max_entries = max_entries
        self._clock = time.monotonic if clock is None else clock
        self._lock = threading.Lock()
        self._entries: dict[tuple[object, ...], _CacheEntry] = {}
        self._hits = 0
        self._misses = 0
        self._refreshes = 0
        self._evictions = 0

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def get_or_compute(
        self,
        key: tuple[object, ...],
        loader: Callable[[], T],
    ) -> CacheLookup:
        """Return a cached value or compute and store a fresh one."""
        with self._lock:
            now = self._clock()
            entry = self._entries.get(key)
            if entry is not None and now < entry.expires_at:
                self._hits += 1
                return CacheLookup(
                    value=entry.value,
                    hit=True,
                    refreshed_at=entry.refreshed_at,
                    expires_at=entry.expires_at,
                )
            self._misses += 1
            value = loader()
            refreshed_at = self._clock()
            expires_at = refreshed_at + self._ttl_seconds
            self._entries[key] = _CacheEntry(
                value=value,
                refreshed_at=refreshed_at,
                expires_at=expires_at,
            )
            self._refreshes += 1
            self._evict_locked(refreshed_at)
            return CacheLookup(
                value=value,
                hit=False,
                refreshed_at=refreshed_at,
                expires_at=expires_at,
            )

    def _evict_locked(self, now: float) -> None:
        expired = [
            key for key, entry in self._entries.items() if now >= entry.expires_at
        ]
        for key in expired:
            self._entries.pop(key, None)
        while len(self._entries) > self._max_entries:
            oldest_key = min(
                self._entries,
                key=lambda key: self._entries[key].refreshed_at,
            )
            self._entries.pop(oldest_key, None)
            self._evictions += 1

    def invalidate(self, prefix: tuple[object, ...] | None = None) -> int:
        """Remove cached entries, optionally restricted to a key prefix."""
        with self._lock:
            if prefix is None:
                removed = len(self._entries)
                self._entries.clear()
                return removed
            keys = [
                key
                for key in self._entries
                if len(key) >= len(prefix) and key[: len(prefix)] == prefix
            ]
            for key in keys:
                self._entries.pop(key, None)
            return len(keys)

    def stats(self) -> dict[str, Any]:
        """Return observable cache counters and configured bounds."""
        with self._lock:
            now = self._clock()
            return {
                "ttl_seconds": self._ttl_seconds,
                "max_entries": self._max_entries,
                "entries": len(self._entries),
                "active_entries": sum(
                    1 for entry in self._entries.values() if now < entry.expires_at
                ),
                "hits": self._hits,
                "misses": self._misses,
                "refreshes": self._refreshes,
                "evictions": self._evictions,
            }


def bound_event_counts(
    rows: Sequence[Mapping[str, Any]],
    *,
    max_series: int = MAX_EVENT_METRIC_SERIES,
    max_labels_per_camera: int = MAX_EVENT_LABELS_PER_CAMERA,
) -> list[dict[str, Any]]:
    """Bound event metric label cardinality while preserving total counts."""
    if max_series < 1:
        raise ValueError("max_series must be at least 1")
    if max_labels_per_camera < 1:
        raise ValueError("max_labels_per_camera must be at least 1")

    counts: dict[tuple[str, str], float] = {}
    for row in rows:
        camera = row.get("camera")
        label = row.get("label")
        raw_count = row.get("Count", row.get("count", 0))
        camera_name = camera if isinstance(camera, str) and camera else "other"
        label_name = label if isinstance(label, str) and label else "other"
        try:
            count = float(raw_count or 0)
        except (TypeError, ValueError):
            continue
        if count < 0:
            continue
        key = (camera_name, label_name)
        counts[key] = counts.get(key, 0.0) + count

    by_camera: dict[str, list[tuple[str, float]]] = {}
    for (camera, label), count in counts.items():
        by_camera.setdefault(camera, []).append((label, count))

    limited: dict[tuple[str, str], float] = {}
    for camera, label_counts in by_camera.items():
        ordered = sorted(
            label_counts,
            key=lambda item: (-item[1], item[0]),
        )
        if len(ordered) <= max_labels_per_camera:
            for label, count in ordered:
                limited[(camera, label)] = count
            continue
        keep_count = max_labels_per_camera - 1
        kept = ordered[:keep_count]
        kept_labels = {label for label, _ in kept}
        overflow = 0.0
        for label, count in ordered:
            if label in kept_labels:
                continue
            overflow += count
        for label, count in kept:
            limited[(camera, label)] = count
        limited[(camera, "other")] = limited.get((camera, "other"), 0.0) + overflow

    if len(limited) > max_series:
        ordered_series = sorted(
            limited.items(),
            key=lambda item: (-item[1], item[0]),
        )
        kept_series = [
            item for item in ordered_series if item[0] != ("other", "other")
        ][: max_series - 1]
        kept_keys = {key for key, _ in kept_series}
        overflow_count = sum(
            count for key, count in limited.items() if key not in kept_keys
        )
        bounded = dict(kept_series)
        bounded[("other", "other")] = overflow_count
    else:
        bounded = limited

    result = [
        {"camera": camera, "label": label, "Count": count}
        for (camera, label), count in sorted(
            bounded.items(),
            key=lambda item: (-item[1], item[0]),
        )
    ]
    return result


def scope_global_stats(
    stats_data: Mapping[str, Any],
    *,
    camera_ids: Sequence[str],
    scope: Mapping[str, Any],
) -> dict[str, Any]:
    """Return a shallow-copied stats snapshot trimmed to scoped cameras."""
    scoped = dict(stats_data)
    selected = set(camera_ids)
    raw_cameras = stats_data.get("cameras")
    if isinstance(raw_cameras, Mapping):
        scoped["cameras"] = {
            key: copy.deepcopy(value)
            for key, value in raw_cameras.items()
            if key in selected
        }
    scoped["scope"] = dict(scope)
    scoped["scope"]["camera_ids"] = list(camera_ids)
    return scoped
