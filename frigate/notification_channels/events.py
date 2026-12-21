"""Event types a notification route can select.

The set mirrors the existing notification trigger points, no new event source
is introduced.
"""

from __future__ import annotations

NOTIFICATION_EVENT_TYPES: tuple[str, ...] = (
    "reviews",
    "triggers",
    "watchlist_hit",
    "camera_monitoring",
    "notification_test",
)
