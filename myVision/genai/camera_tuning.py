"""Whitelist and validation for camera tuning by the chat agent.

The chat agent may read and change a small set of motion, detect, object
filter, and review parameters. Everything else on a camera stays out of
reach, including zones, masks, ffmpeg, recording, live playback, onvif, and
credentials.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

import yaml

__all__ = [
    "CameraTuningError",
    "TUNABLE_SECTIONS",
    "Trial",
    "TrialExistsError",
    "TrialRegistry",
    "build_camera_config_data",
    "build_camera_health",
    "build_config_patch",
    "get_trial_registry",
    "restart_fields_for_changes",
    "read_camera_tunable_value",
    "read_camera_tunables",
    "validate_camera_changes",
]

TUNABLE_SECTIONS = ("motion", "detect", "objects", "review")

_AREA_MAX_PIXELS = 24_000_000
_AREA_MAX_FRACTION = 0.99
_PATH_PATTERN = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$")
_OBJECT_PATH_PATTERN = re.compile(
    r"^objects\.filters\.([A-Za-z0-9_-]+)\.(threshold|min_score|min_area|max_area)$"
)


class CameraTuningError(ValueError):
    """A tuning request that is outside the whitelist or its bounds."""


@dataclass(frozen=True)
class TunableField:
    """One leaf of the camera tuning whitelist."""

    path: str
    section: str
    value_type: str
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class ObjectTunableField:
    """An object filter leaf that is expanded for every configured label."""

    path_template: str
    section: str
    field: str
    value_type: str
    minimum: float | None = None
    maximum: float | None = None


_TUNABLE_FIELDS: tuple[TunableField, ...] = (
    TunableField("motion.threshold", "motion", "int", 1, 255),
    TunableField("motion.contour_area", "motion", "int", 1, 10000),
    TunableField("motion.improve_contrast", "motion", "bool"),
    TunableField("detect.fps", "detect", "int", 1, 10),
    TunableField("detect.width", "detect", "int", 64, 4096),
    TunableField("detect.height", "detect", "int", 64, 4096),
    TunableField("review.alerts.cutoff_time", "review", "int", 10, 600),
    TunableField("review.detections.cutoff_time", "review", "int", 10, 600),
)

_OBJECT_FIELDS: tuple[ObjectTunableField, ...] = (
    ObjectTunableField(
        "objects.filters.{label}.threshold",
        "objects",
        "threshold",
        "float",
        0.0,
        1.0,
    ),
    ObjectTunableField(
        "objects.filters.{label}.min_score",
        "objects",
        "min_score",
        "float",
        0.0,
        1.0,
    ),
    ObjectTunableField(
        "objects.filters.{label}.min_area",
        "objects",
        "min_area",
        "area",
    ),
    ObjectTunableField(
        "objects.filters.{label}.max_area",
        "objects",
        "max_area",
        "area",
    ),
)


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_area(value: Any, path: str) -> int | float:
    if _is_int(value):
        if 0 <= value <= _AREA_MAX_PIXELS:
            return cast(int, value)
        raise CameraTuningError(
            f"{path} must be between 0 and {_AREA_MAX_PIXELS} pixels"
        )

    if isinstance(value, float):
        if 0.0 <= value <= _AREA_MAX_FRACTION:
            return value
        raise CameraTuningError(
            f"{path} must be between 0.0 and {_AREA_MAX_FRACTION} as a fraction"
        )

    raise CameraTuningError(f"{path} must be a pixel count or a fraction")


def _validate_value(spec: TunableField | ObjectTunableField, value: Any) -> Any:
    path = spec.path if isinstance(spec, TunableField) else spec.path_template

    if spec.value_type == "bool":
        if not _is_bool(value):
            raise CameraTuningError(f"{path} must be true or false")
        return value

    if spec.value_type == "int":
        if not _is_int(value):
            raise CameraTuningError(f"{path} must be an integer")
        if spec.minimum is not None and value < spec.minimum:
            raise CameraTuningError(
                f"{path} must be between {spec.minimum} and {spec.maximum}"
            )
        if spec.maximum is not None and value > spec.maximum:
            raise CameraTuningError(
                f"{path} must be between {spec.minimum} and {spec.maximum}"
            )
        return value

    if spec.value_type == "float":
        if not _is_number(value):
            raise CameraTuningError(f"{path} must be a number")
        numeric = float(value)
        if spec.minimum is not None and numeric < spec.minimum:
            raise CameraTuningError(
                f"{path} must be between {spec.minimum} and {spec.maximum}"
            )
        if spec.maximum is not None and numeric > spec.maximum:
            raise CameraTuningError(
                f"{path} must be between {spec.minimum} and {spec.maximum}"
            )
        return numeric

    if spec.value_type == "area":
        return _validate_area(value, path)

    raise CameraTuningError(f"{path} has an unsupported value type")


def _normalize_path(path: Any) -> str:
    if not isinstance(path, str) or not path:
        raise CameraTuningError("Every change needs a non-empty path")

    if path.startswith(("/", "\\")) or path.endswith(("/", "\\")):
        raise CameraTuningError(f"{path} must be a relative dotted path")

    if "[" in path or "]" in path:
        raise CameraTuningError(f"{path} must not use array indexing")

    if not _PATH_PATTERN.fullmatch(path):
        raise CameraTuningError(f"{path} is not a valid dotted config path")

    return path


def _object_spec(path: str) -> ObjectTunableField | None:
    match = _OBJECT_PATH_PATTERN.fullmatch(path)
    if not match:
        return None

    for spec in _OBJECT_FIELDS:
        if spec.path_template.format(label=match.group(1)) == path:
            return spec
    return None


def _spec_for_path(path: str) -> TunableField | ObjectTunableField:
    for spec in _TUNABLE_FIELDS:
        if spec.path == path:
            return spec

    object_spec = _object_spec(path)
    if object_spec is not None:
        return object_spec

    raise CameraTuningError(f"{path} is not an allowed camera tuning field")


def _get_object_filter(camera_config: Any, label: str) -> Any:
    filters = getattr(getattr(camera_config, "objects", None), "filters", None)
    if not isinstance(filters, dict) or label not in filters:
        available = ", ".join(sorted(filters)) if isinstance(filters, dict) else ""
        hint = f" Configured labels: {available}." if available else ""
        raise CameraTuningError(
            f"Object filter '{label}' is not configured for this camera.{hint}"
        )

    return filters[label]


def _get_value(camera_config: Any, path: str) -> Any:
    parts = path.split(".")

    if parts[0] == "motion":
        motion = getattr(camera_config, "motion", None)
        if motion is None:
            return None
        return getattr(motion, parts[1], None)

    if parts[0] == "detect":
        detect = getattr(camera_config, "detect", None)
        if detect is None:
            return None
        return getattr(detect, parts[1], None)

    if parts[0] == "review":
        review = getattr(camera_config, "review", None)
        if review is None:
            return None
        group = getattr(review, parts[1], None)
        if group is None:
            return None
        return getattr(group, parts[2], None)

    if parts[0] == "objects":
        filter_config = _get_object_filter(camera_config, parts[2])
        return getattr(filter_config, parts[3], None)

    raise CameraTuningError(f"{path} is not an allowed camera tuning field")


def read_camera_tunable_value(camera_config: Any, path: str) -> Any:
    """Return the current value of one whitelisted leaf."""
    _spec_for_path(_normalize_path(path))
    return _get_value(camera_config, path)


def read_camera_tunables(
    camera: str, camera_config: Any, section: str | None = None
) -> dict[str, Any]:
    """Return the whitelisted configuration of one camera."""
    if section is not None and section not in TUNABLE_SECTIONS:
        raise CameraTuningError(
            "section must be one of: " + ", ".join(TUNABLE_SECTIONS)
        )

    sections: dict[str, dict[str, Any]] = {}

    def add(path: str, spec: TunableField | ObjectTunableField, bucket: dict) -> None:
        value = _get_value(camera_config, path)
        entry: dict[str, Any] = {"value": value}
        if spec.minimum is not None:
            entry["min"] = spec.minimum
        if spec.maximum is not None:
            entry["max"] = spec.maximum
        bucket[path.rsplit(".", 1)[-1]] = entry

    if section in (None, "motion"):
        motion_bucket: dict[str, Any] = {}
        for spec in _TUNABLE_FIELDS:
            if spec.section == "motion":
                add(spec.path, spec, motion_bucket)
        sections["motion"] = motion_bucket

    if section in (None, "detect"):
        detect_bucket: dict[str, Any] = {}
        for spec in _TUNABLE_FIELDS:
            if spec.section == "detect":
                add(spec.path, spec, detect_bucket)
        sections["detect"] = detect_bucket

    if section in (None, "objects"):
        objects_bucket: dict[str, Any] = {}
        filters = getattr(getattr(camera_config, "objects", None), "filters", None)
        if isinstance(filters, dict):
            for label in sorted(filters):
                label_bucket: dict[str, Any] = {}
                for object_spec in _OBJECT_FIELDS:
                    path = object_spec.path_template.format(label=label)
                    add(path, object_spec, label_bucket)
                objects_bucket[label] = label_bucket
        sections["objects"] = objects_bucket

    if section in (None, "review"):
        review_bucket: dict[str, Any] = {}
        for spec in _TUNABLE_FIELDS:
            if spec.section == "review":
                parts = spec.path.split(".")
                review_bucket.setdefault(parts[1], {})
                value = _get_value(camera_config, spec.path)
                entry: dict[str, Any] = {"value": value}
                if spec.minimum is not None:
                    entry["min"] = spec.minimum
                if spec.maximum is not None:
                    entry["max"] = spec.maximum
                review_bucket[parts[1]][parts[2]] = entry
        sections["review"] = review_bucket

    return {"camera": camera, "sections": sections}


def validate_camera_changes(
    camera_config: Any, changes: dict[str, Any]
) -> dict[str, Any]:
    """Validate tuning changes against the whitelist and its bounds."""
    if not isinstance(changes, dict) or not changes:
        raise CameraTuningError("changes must be a non-empty object")

    validated: dict[str, Any] = {}

    for raw_path, value in changes.items():
        path = _normalize_path(raw_path)
        spec = _spec_for_path(path)

        if path.startswith("objects.filters."):
            match = _OBJECT_PATH_PATTERN.fullmatch(path)
            assert match is not None
            _get_object_filter(camera_config, match.group(1))

        validated[path] = _validate_value(spec, value)

    has_width = "detect.width" in validated
    has_height = "detect.height" in validated
    if has_width != has_height:
        raise CameraTuningError(
            "detect.width and detect.height must be changed together"
        )

    for path in list(validated):
        if not path.endswith(".min_area") and not path.endswith(".max_area"):
            continue

        label = path.split(".")[2]
        min_path = f"objects.filters.{label}.min_area"
        max_path = f"objects.filters.{label}.max_area"

        if min_path in validated or max_path in validated:
            effective_min = validated.get(min_path, _get_value(camera_config, min_path))
            effective_max = validated.get(max_path, _get_value(camera_config, max_path))

            if _is_number(effective_min) and _is_number(effective_max):
                if effective_max < effective_min:
                    raise CameraTuningError(
                        f"{max_path} must be greater than or equal to {min_path}"
                    )

    return validated


def build_camera_config_data(camera: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Shape validated changes like the config_data body used by /config/set."""
    camera_data: dict[str, Any] = {}

    for path, value in changes.items():
        parts = path.split(".")
        cursor = camera_data.setdefault(parts[0], {})

        if parts[0] == "objects":
            filters = cursor.setdefault("filters", {})
            label = cursor = filters.setdefault(parts[2], {})
            label[parts[3]] = value
            continue

        for part in parts[1:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[parts[-1]] = value

    return {"cameras": {camera: camera_data}}


def build_camera_health(
    camera: str,
    latest_stats: dict[str, Any],
    history: list[dict[str, Any]],
    review_counts: dict[str, int],
    window_minutes: int,
    now: float | None = None,
) -> dict[str, Any]:
    """Summarize the recent health of one camera from existing snapshots.

    This only reads data Frigate already collects. It never starts a
    sampler and never returns images or log text.
    """
    now_epoch = time.time() if now is None else now
    window_start = now_epoch - window_minutes * 60
    cameras = latest_stats.get("cameras")
    camera_stats = cameras.get(camera, {}) if isinstance(cameras, dict) else {}

    detectors = latest_stats.get("detectors")
    inference_speeds = []
    if isinstance(detectors, dict):
        for detector in detectors.values():
            speed = (
                detector.get("inference_speed") if isinstance(detector, dict) else None
            )
            if isinstance(speed, (int, float)) and not isinstance(speed, bool):
                inference_speeds.append(float(speed))

    current = {
        "camera_fps": camera_stats.get("camera_fps"),
        "process_fps": camera_stats.get("process_fps"),
        "skipped_pct": camera_stats.get("skipped_pct"),
        "dropped_pct": camera_stats.get("dropped_pct"),
        "detection_fps": camera_stats.get("detection_fps"),
        "connection_quality": camera_stats.get("connection_quality"),
        "reconnects_last_hour": camera_stats.get("reconnects_last_hour"),
        "stalls_last_hour": camera_stats.get("stalls_last_hour"),
        "detector_inference_ms": (
            round(sum(inference_speeds) / len(inference_speeds), 2)
            if inference_speeds
            else None
        ),
    }

    samples: list[dict[str, Any]] = []
    oldest_timestamp: float | None = None
    for snapshot in history:
        service = snapshot.get("service")
        timestamp = service.get("last_updated") if isinstance(service, dict) else None
        if not isinstance(timestamp, (int, float)) or isinstance(timestamp, bool):
            continue
        timestamp = float(timestamp)
        if oldest_timestamp is None or timestamp < oldest_timestamp:
            oldest_timestamp = timestamp
        if timestamp < window_start:
            continue
        snapshot_cameras = snapshot.get("cameras")
        snapshot_camera = (
            snapshot_cameras.get(camera) if isinstance(snapshot_cameras, dict) else None
        )
        if not isinstance(snapshot_camera, dict):
            continue
        samples.append(
            {
                "time": datetime.fromtimestamp(timestamp, UTC).isoformat(),
                "camera_fps": snapshot_camera.get("camera_fps"),
                "detection_fps": snapshot_camera.get("detection_fps"),
            }
        )

    return {
        "camera": camera,
        "window_minutes": window_minutes,
        "current": current,
        "samples": samples,
        "reviews": {
            "total": review_counts.get("total", 0),
            "alerts": review_counts.get("alerts", 0),
            "detections": review_counts.get("detections", 0),
        },
        "history_complete": (
            oldest_timestamp is not None and oldest_timestamp <= window_start + 30
        ),
    }


@dataclass(frozen=True)
class Trial:
    """One temporary set of camera settings applied in memory."""

    trial_id: str
    run_id: str
    conversation_id: str
    camera: str
    baseline: dict[str, Any]
    applied: dict[str, Any]
    created_at: float
    expires_at: float
    restore: dict[str, dict[str, Any]] | None = None


class TrialExistsError(CameraTuningError):
    """A run already has an active trial for the camera."""

    def __init__(self, camera: str, trial_id: str) -> None:
        super().__init__(
            f"A trial is already active for camera '{camera}' in this run: {trial_id}"
        )
        self.camera = camera
        self.trial_id = trial_id


class TrialRegistry:
    """Process-local trials, one active trial per run and camera."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._trials: dict[str, Trial] = {}

    def create(
        self,
        *,
        run_id: str,
        conversation_id: str,
        camera: str,
        baseline: dict[str, Any],
        applied: dict[str, Any],
        timeout_minutes: int,
        restore: dict[str, dict[str, Any]] | None = None,
        now: float | None = None,
    ) -> Trial:
        """Register a trial, rejecting a second one for the same camera."""
        created_at = time.time() if now is None else now
        with self._lock:
            for trial in self._trials.values():
                if trial.run_id == run_id and trial.camera == camera:
                    raise TrialExistsError(camera, trial.trial_id)

            trial = Trial(
                trial_id=uuid.uuid4().hex,
                run_id=run_id,
                conversation_id=conversation_id,
                camera=camera,
                baseline=dict(baseline),
                applied=dict(applied),
                created_at=created_at,
                expires_at=created_at + timeout_minutes * 60,
                restore=restore,
            )
            self._trials[trial.trial_id] = trial
            return trial

    def get(self, trial_id: str) -> Trial | None:
        """Return one trial by id."""
        with self._lock:
            return self._trials.get(trial_id)

    def for_run(self, run_id: str) -> list[Trial]:
        """Return the active trials of one run, oldest first."""
        with self._lock:
            trials = [
                trial for trial in self._trials.values() if trial.run_id == run_id
            ]
        return sorted(trials, key=lambda trial: trial.created_at)

    def expire(self, now: float | None = None) -> list[Trial]:
        """Remove and return trials whose deadline has passed."""
        current = time.time() if now is None else now
        with self._lock:
            expired = [
                trial for trial in self._trials.values() if trial.expires_at <= current
            ]
            for trial in expired:
                self._trials.pop(trial.trial_id, None)
        return sorted(expired, key=lambda trial: trial.created_at)

    def remove(self, trial_id: str) -> Trial | None:
        """Remove and return one trial."""
        with self._lock:
            return self._trials.pop(trial_id, None)

    def clear(self) -> None:
        """Forget every trial, used by tests."""
        with self._lock:
            self._trials.clear()


_TRIAL_REGISTRY = TrialRegistry()


def get_trial_registry() -> TrialRegistry:
    """Return the process-wide trial registry."""
    return _TRIAL_REGISTRY


_RESTART_FIELDS = frozenset({"detect.fps", "detect.width", "detect.height"})


def restart_fields_for_changes(changes: dict[str, Any]) -> list[str]:
    """Return the changed paths that require a camera restart to apply."""
    return [path for path in changes if path in _RESTART_FIELDS]


def build_config_patch(
    camera: str,
    camera_config: Any,
    changes: dict[str, Any],
    *,
    rationale: str = "",
    observations: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a reviewable patch from validated changes and current values.

    The patch is only a description of a possible change. Nothing is written
    to the configuration file here.
    """
    validated = validate_camera_changes(camera_config, changes)
    created_at = now or datetime.now(UTC)

    rows = []
    baseline = {}
    for path, after in validated.items():
        before = read_camera_tunable_value(camera_config, path)
        baseline[path] = before
        rows.append(
            {
                "path": path,
                "before": before,
                "after": after,
                "reason": rationale,
            }
        )

    restart_fields = restart_fields_for_changes(validated)
    observations = observations if isinstance(observations, dict) else {}
    title = f"Camera tuning patch for {camera}"
    preview = {
        "format": "yaml",
        "category": "config_patch",
        "title": title,
        "camera": camera,
        "rationale": rationale,
        "changes": rows,
        "baseline": baseline,
        "observations": observations,
        "requires_restart": bool(restart_fields),
        "restart_fields": restart_fields,
        "status": "pending",
        "created_at": created_at.isoformat(),
    }
    document = {
        "camera": camera,
        "created_at": created_at.isoformat(),
        "rationale": rationale,
        "observations": observations,
        "requires_restart": preview["requires_restart"],
        "restart_fields": restart_fields,
        "changes": {
            row["path"]: {"before": row["before"], "after": row["after"]}
            for row in rows
        },
    }
    stamp = created_at.strftime("%Y%m%d-%H%M%S")
    return {
        "name": f"camera-tuning-{camera}-{stamp}.yaml",
        "data": yaml.safe_dump(document, sort_keys=False).encode("utf-8"),
        "preview": preview,
    }
