"""Helpers for event license plate evidence."""

from typing import Any

from myVision.util.builtin import to_relative_box
from myVision.util.image import normalize_box

PLATE_EVIDENCE_FIELDS = (
    "recognized_license_plate",
    "recognized_license_plate_score",
    "plate_frame_time",
    "plate_box",
    "plate_source",
    "plate_conflict",
    "plate_variants",
    "plate_crop",
)
MAX_PLATE_VARIANTS = 8


def empty_plate_evidence() -> dict[str, Any]:
    """Return plate evidence with every field present and unset."""
    return {
        "recognized_license_plate": None,
        "recognized_license_plate_score": None,
        "plate_frame_time": None,
        "plate_box": None,
        "plate_source": None,
        "plate_conflict": False,
        "plate_variants": [],
        "plate_crop": None,
    }


def compute_plate_source(
    plate_frame_time: float | None, snapshot_frame_time: float | None
) -> str:
    """Return where the plate observation came from relative to the snapshot."""
    if (
        plate_frame_time is not None
        and snapshot_frame_time is not None
        and abs(plate_frame_time - snapshot_frame_time) <= 0.5
    ):
        return "snapshot"

    return "best_observation"


def prepare_plate_evidence(
    evidence: dict[str, Any] | None,
    width: int,
    height: int,
    snapshot_frame_time: float | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate evidence and build fields for a single event data update.

    Returns ``(fields, rejection_reason)``. Empty evidence returns
    ``(None, None)`` so callers can leave any stored evidence untouched.
    """
    if not evidence:
        return None, None

    plate = evidence.get("recognized_license_plate")
    frame_time = evidence.get("plate_frame_time")
    plate_box = evidence.get("plate_box")

    if plate is None and frame_time is None and plate_box is None:
        return None, None

    if not plate:
        return None, "missing_plate"

    if frame_time is None:
        return None, "missing_frame_time"

    if plate_box is None:
        return None, "missing_plate_box"

    normalized_box = normalize_box(plate_box, width, height)

    if normalized_box is None:
        return None, "invalid_plate_box"

    try:
        frame_time_value = float(frame_time)
    except (TypeError, ValueError):
        return None, "invalid_frame_time"

    score = evidence.get("recognized_license_plate_score")

    if score is not None:
        try:
            score = float(score)
        except (TypeError, ValueError):
            score = None

    variants = evidence.get("plate_variants") or []

    return (
        {
            "recognized_license_plate": plate,
            "recognized_license_plate_score": score,
            "plate_frame_time": frame_time_value,
            "plate_box": to_relative_box(width, height, normalized_box),
            "plate_source": compute_plate_source(frame_time_value, snapshot_frame_time),
            "plate_conflict": bool(evidence.get("plate_conflict", False)),
            "plate_variants": [
                dict(variant)
                for variant in variants[:MAX_PLATE_VARIANTS]
                if isinstance(variant, dict)
            ],
            "plate_crop": evidence.get("plate_crop"),
        },
        None,
    )
