"""Helpers for the early GenAI behavior triage channel."""

import os
from typing import Any

from myVision.const import CACHE_DIR
from myVision.output.preview import is_camera_preview_frame

FAST_TRIAGE_FRAME_WAIT = 4.0
FAST_TRIAGE_FRAME_POLL = 0.25
FAST_TRIAGE_MIN_FRAMES = 4
FAST_TRIAGE_MAX_FRAMES = 6


def normalize_required_zones(required_zones: str | list[str] | None) -> list[str]:
    """Normalize a zone config into a list of non-empty names."""
    if isinstance(required_zones, str):
        return [zone.strip() for zone in required_zones.split(",") if zone.strip()]

    if isinstance(required_zones, list):
        return [zone.strip() for zone in required_zones if isinstance(zone, str)]

    return []


def should_start_fast_triage(
    review_data: dict[str, Any], required_zones: str | list[str] | None
) -> bool:
    """Check whether review data meets the early behavior trigger.

    The trigger is intentionally cheap: a person must be active, and either a
    limited zone is hit or at least two people are tracked. Distance and pose
    are not considered.
    """
    person_count = review_data.get("person_count") or 0

    if person_count < 1:
        return False

    zones = normalize_required_zones(required_zones)

    if not zones:
        return True

    person_zones = review_data.get("person_zones") or []

    if set(person_zones) & set(zones):
        return True

    return person_count >= 2


def list_recent_preview_frames(
    camera: str,
    start_time: float,
    max_frames: int = FAST_TRIAGE_MAX_FRAMES,
    preview_dir: str | None = None,
) -> list[tuple[str, float]]:
    """Return the newest preview frame paths captured after a review started."""
    directory = preview_dir or os.path.join(CACHE_DIR, "preview_frames")
    frames: list[tuple[float, str]] = []

    try:
        entries = os.scandir(directory)
    except FileNotFoundError:
        return []

    with entries:
        for entry in entries:
            if not entry.is_file() or not is_camera_preview_frame(entry.name, camera):
                continue

            if not entry.name.endswith(".webp"):
                continue

            try:
                timestamp = float(entry.name.rsplit("-", 1)[1].removesuffix(".webp"))
            except (IndexError, ValueError):
                continue

            if timestamp < start_time:
                continue

            frames.append((timestamp, entry.path))

    frames.sort(key=lambda frame: frame[0])
    return [(path, timestamp) for timestamp, path in frames[-max_frames:]]
