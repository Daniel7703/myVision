"""Status of the frame privacy transform, per camera, surface and component.

Every stage instance keeps what it actually applied in its own process and
writes it into the existing stats channel, the per camera metrics proxies the
main process already aggregates. The admin only status endpoint reads that
channel as a snapshot, so no status channel is added and no status is ever
claimed that an output path did not produce.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from myVision.notices import raise_notice, resolve_notice

if TYPE_CHECKING:
    from myVision.config import CameraConfig, FrigateConfig
    from myVision.config.frame_privacy import FramePrivacySettings

logger = logging.getLogger(__name__)

__all__ = [
    "NOTICE_DEGRADED",
    "NOTICE_UNTRANSFORMABLE",
    "FramePrivacyStatusStore",
    "StatsChannel",
    "build_status_payload",
    "get_store",
    "install_camera_channel",
    "install_stats_channel",
    "install_stats_channel_from_tracking",
    "report_status",
    "resolve_saved_settings",
    "sanitize_reason",
]

NOTICE_DEGRADED = "frame_privacy_degraded"
NOTICE_UNTRANSFORMABLE = "frame_privacy_untransformable"

# A surface reports the worst state of its components. A degraded component
# outranks an untransformable one, and a surface that still waits for its
# first frame outranks one that applied a transform.
_STATE_RANK: dict[str, int] = {
    "off": 0,
    "applied": 1,
    "pending": 2,
    "untransformable": 3,
    "degraded": 4,
}

# Anything that looks like an absolute host path never leaves this process
_ABSOLUTE_PATH = re.compile(r"(?<![\w.])/(?:[\w.-]+/)*[\w.-]+")


def sanitize_reason(reason: Any) -> str | None:
    """Return a reason that never carries an absolute host path.

    Args:
        reason: The reason a transform was not applied

    Returns:
        The reason with every absolute path replaced, or None when there is
        no reason
    """
    if reason is None:
        return None

    text = str(reason).strip()

    if not text:
        return None

    return _ABSOLUTE_PATH.sub("<path>", text)


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def normalize_entry(update: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return one report with only the fields the status contract holds.

    Args:
        update: The report of a single component

    Returns:
        The normalized entry, or None when the report names no component
    """
    camera = update.get("camera")
    surface = update.get("surface")
    component = update.get("component")

    if not (
        isinstance(camera, str)
        and isinstance(surface, str)
        and isinstance(component, str)
    ):
        return None

    return {
        "camera": camera,
        "surface": surface,
        "component": component,
        "state": str(update.get("state") or "off"),
        "transformed": bool(update.get("transformed")),
        "reason": sanitize_reason(update.get("reason")),
        "scope": str(update.get("scope") or "none"),
        "kind": update.get("kind"),
        "on_demand": bool(update.get("on_demand")),
        "transformed_frames": _as_int(update.get("transformed_frames")),
        "reused_frames": _as_int(update.get("reused_frames")),
        "skipped_frames": _as_int(update.get("skipped_frames")),
        "transform_fps": _as_float(update.get("transform_fps")),
        "updated_at": update.get("updated_at"),
    }


class FramePrivacyStatusStore:
    """The latest reported status of every component of this process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str, str], dict[str, Any]] = {}

    def apply(self, update: Mapping[str, Any]) -> None:
        """Store one status report.

        Args:
            update: The report of a single component
        """
        entry = normalize_entry(update)

        if entry is None:
            logger.warning("Ignoring frame privacy status without a component")
            return

        key = (entry["camera"], entry["surface"], entry["component"])

        with self._lock:
            self._entries[key] = entry

    def entries(self, camera: str | None = None) -> list[dict[str, Any]]:
        """Return a copy of every stored report, optionally of one camera."""
        with self._lock:
            values = [
                dict(entry)
                for key, entry in self._entries.items()
                if camera is None or key[0] == camera
            ]

        return values

    def clear(self) -> None:
        """Drop every stored report."""
        with self._lock:
            self._entries.clear()


class StatsChannel:
    """Reads and writes reports through the existing stats tracking proxies.

    Every process that produces an output frame writes its own components
    into the per camera metrics the main process already aggregates, so no
    separate status channel exists.
    """

    def __init__(self, camera_metrics: Any, camera: str | None = None) -> None:
        """Create a channel.

        Args:
            camera_metrics: The shared camera metrics mapping, or the metrics
                of the single camera a process serves
            camera: Name of the only camera a process serves, if any
        """
        self._camera_metrics = camera_metrics
        self._camera = camera

    def _statuses(self, camera: str) -> Any | None:
        """Return the proxy holding the components of one camera."""
        if self._camera is not None:
            if camera != self._camera:
                return None

            metrics = self._camera_metrics
        else:
            metrics = self._camera_metrics.get(camera)

        if metrics is None:
            return None

        return getattr(metrics, "frame_privacy", None)

    def write(self, entry: Mapping[str, Any]) -> None:
        """Write one component report.

        Args:
            entry: The normalized report of a single component
        """
        statuses = self._statuses(str(entry["camera"]))

        if statuses is None:
            return

        statuses[f"{entry['surface']}|{entry['component']}"] = dict(entry)

    def read(self) -> list[dict[str, Any]]:
        """Return every component report the channel currently holds."""
        if self._camera is not None:
            cameras = [self._camera]
        else:
            cameras = [name for name, _ in list(self._camera_metrics.items())]

        entries: list[dict[str, Any]] = []

        for camera in cameras:
            statuses = self._statuses(str(camera))

            if statuses is None:
                continue

            for entry in list(statuses.values()):
                normalized = normalize_entry(entry)

                if normalized is not None:
                    entries.append(normalized)

        return entries


_store = FramePrivacyStatusStore()
_channel: StatsChannel | None = None
_channel_lock = threading.Lock()


def install_stats_channel(camera_metrics: Any) -> None:
    """Send this process's reports through the shared camera metrics.

    Args:
        camera_metrics: The shared camera metrics mapping of the running app
    """
    global _channel

    with _channel_lock:
        _channel = StatsChannel(camera_metrics)


def install_stats_channel_from_tracking(stats_tracking: Any) -> bool:
    """Send this process's reports through the camera metrics of a stats tracking mapping.

    A process whose stats tracking holds no shared camera metrics keeps
    reporting into its own store, so nothing changes for a process or a test
    that runs without stats.

    Args:
        stats_tracking: The stats tracking mapping of the running app

    Returns:
        Whether a channel was installed
    """
    if stats_tracking is None:
        return False

    getter = getattr(stats_tracking, "get", None)

    if not callable(getter):
        return False

    camera_metrics = getter("camera_metrics")

    if camera_metrics is None:
        return False

    install_stats_channel(camera_metrics)

    return True


def install_camera_channel(camera: str, camera_metrics: Any) -> None:
    """Send this process's reports for one camera through its metrics.

    Args:
        camera: Name of the camera this process serves
        camera_metrics: The metrics of that camera
    """
    global _channel

    with _channel_lock:
        _channel = StatsChannel(camera_metrics, camera=camera)


def clear_stats_channel() -> None:
    """Stop writing reports to the stats channel."""
    global _channel

    with _channel_lock:
        _channel = None


def get_store() -> FramePrivacyStatusStore:
    """Return the store this process keeps its own reports in."""
    return _store


def report_status(update: dict[str, Any]) -> None:
    """Report what one component actually applied.

    The report lands in this process's store and, once a stats channel is
    installed, in the shared camera metrics the main process aggregates. A
    report never raises and never blocks the caller for long.

    Args:
        update: The report of a single component
    """
    try:
        entry = normalize_entry(update)

        if entry is None:
            return

        _store.apply(entry)
        channel = _channel

        if channel is not None:
            channel.write(entry)
    except Exception:
        # a status report must never take an output path down
        logger.debug("Failed to report frame privacy status")


def raise_degraded_notice(
    camera: str, surface: str, component: str, reason: str
) -> None:
    """Raise the readable notice of a surface that is not transformed."""
    raise_notice(
        NOTICE_DEGRADED,
        scope=camera,
        params={
            "surface": surface,
            "component": component,
            "reason": sanitize_reason(reason) or "unknown",
        },
    )


def raise_untransformable_notice(
    camera: str, surface: str, component: str, reason: str
) -> None:
    """Raise the readable notice of a surface that cannot be transformed."""
    raise_notice(
        NOTICE_UNTRANSFORMABLE,
        scope=camera,
        params={
            "surface": surface,
            "component": component,
            "reason": sanitize_reason(reason) or "unknown",
        },
    )


def resolve_degraded_notice(camera: str) -> None:
    """Clear the degraded notice of a camera once it transforms again."""
    resolve_notice(NOTICE_DEGRADED, camera)


def _surface_state(components: list[dict[str, Any]], active: bool) -> str:
    """Return the state a surface reports for its components."""
    if not active:
        return "off"

    if not components:
        return "pending"

    return max(
        (str(entry.get("state", "off")) for entry in components),
        key=lambda state: _STATE_RANK.get(state, 0),
    )


def _component_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "component": entry.get("component"),
        "state": entry.get("state"),
        "transformed": bool(entry.get("transformed")),
        "reason": sanitize_reason(entry.get("reason")),
        "scope": entry.get("scope"),
        "on_demand": bool(entry.get("on_demand")),
        "transformed_frames": _as_int(entry.get("transformed_frames")),
        "reused_frames": _as_int(entry.get("reused_frames")),
        "skipped_frames": _as_int(entry.get("skipped_frames")),
        "transform_fps": _as_float(entry.get("transform_fps")),
        "updated_at": entry.get("updated_at"),
    }


# Output components that never pass the transform stage, with the reason. They
# are only listed for a surface the operator selected, so a surface that is
# left alone keeps reporting off.
_UNTRANSFORMABLE_COMPONENTS: dict[str, dict[str, tuple[str, str]]] = {
    "preview": {
        "go2rtc_restream": (
            "the restream is served by go2rtc and does not pass through "
            "in-process frame processing",
            "live.streams",
        ),
    },
    "share": {
        "shared_link": (
            "a share delivers a link to the recording player, which is served "
            "from recordings and does not pass through in-process frame "
            "processing",
            "always",
        ),
    },
}


def _untransformable_components(
    camera_config: CameraConfig,
    surface: str,
) -> list[dict[str, Any]]:
    """Return the components of a surface that never pass the transform stage."""
    components: list[dict[str, Any]] = []

    for component, (reason, condition) in _UNTRANSFORMABLE_COMPONENTS.get(
        surface, {}
    ).items():
        if condition == "live.streams" and not camera_config.live.streams:
            continue

        components.append(
            {
                "component": component,
                "state": "untransformable",
                "transformed": False,
                "reason": reason,
                "scope": "none",
                "on_demand": False,
                "transformed_frames": 0,
                "reused_frames": 0,
                "skipped_frames": 0,
                "transform_fps": 0.0,
                "updated_at": None,
            }
        )

    return components


# Output paths that are not a component of any surface and never pass the
# transform stage, with the reason. They are static, so every payload lists
# them whatever surfaces the operator selected.
UNTRANSFORMABLE_PATHS: tuple[tuple[str, str], ...] = (
    (
        "birdseye_latest_frame",
        "the birdseye frame is composed in the output process from the raw "
        "camera frames and never passes the transform stage",
    ),
    (
        "preview_recorder",
        "the low frame rate preview recorder writes its own still frames and "
        "encodes the preview clips from them, so they never pass the transform "
        "stage",
    ),
    (
        "event_thumbnail",
        "the event thumbnail is made from the frame cached for the tracked "
        "object and stored with the event, so it never passes the transform "
        "stage",
    ),
    (
        "review_thumbnail",
        "the review thumbnail is written to disk by the review maintainer and "
        "served from stored media, so it never passes the transform stage",
    ),
    (
        "recordings_snapshot",
        "the snapshot is extracted from a stored recording file, so the "
        "endpoint never passes the transform stage",
    ),
)


def _untransformable_paths() -> list[dict[str, str]]:
    """Return the output paths that never pass the transform stage."""
    return [{"path": path, "reason": reason} for path, reason in UNTRANSFORMABLE_PATHS]


def _reported_entries(camera_metrics: Any | None) -> list[dict[str, Any]]:
    """Return every report this process and the stats channel hold."""
    entries: dict[tuple[str, str, str], dict[str, Any]] = {}

    for entry in _store.entries():
        entries[(entry["camera"], entry["surface"], entry["component"])] = entry

    if camera_metrics is not None:
        try:
            for entry in StatsChannel(camera_metrics).read():
                entries[(entry["camera"], entry["surface"], entry["component"])] = entry
        except Exception:
            logger.debug("Failed to read frame privacy status from the stats channel")

    return list(entries.values())


def resolve_saved_settings(raw_config: Any) -> dict[str, FramePrivacySettings] | None:
    """Return the frame privacy settings a saved configuration holds.

    The running configuration only changes on a restart, so a setting that was
    saved but not applied yet is invisible in the running settings alone.

    Args:
        raw_config: The parsed saved configuration file

    Returns:
        The resolved settings of every camera of the saved configuration, or
        None when the saved configuration holds no readable frame privacy
        section
    """
    from myVision.config.frame_privacy import (
        FramePrivacyConfigError,
        resolve_frame_privacy,
    )

    if not isinstance(raw_config, Mapping):
        return None

    global_section = raw_config.get("frame_privacy")
    cameras = raw_config.get("cameras")

    if not isinstance(cameras, Mapping):
        return {}

    resolved: dict[str, FramePrivacySettings] = {}

    for name, camera in cameras.items():
        camera_section = (
            camera.get("frame_privacy") if isinstance(camera, Mapping) else None
        )

        try:
            resolved[str(name)] = resolve_frame_privacy(
                str(name), camera_section, global_section
            )
        except (FramePrivacyConfigError, TypeError, ValueError):
            logger.debug("The saved frame privacy section could not be resolved")
            return None

    return resolved


def build_status_payload(
    config: FrigateConfig,
    camera_metrics: Any | None = None,
    saved: Mapping[str, FramePrivacySettings] | None = None,
) -> dict[str, Any]:
    """Return the aggregated status of every camera.

    Args:
        config: The running configuration
        camera_metrics: The shared camera metrics of the running app, which
            carry the reports of the other processes
        saved: The resolved settings of the saved configuration, keyed by
            camera name, when the saved configuration could be read

    Returns:
        The resolved settings and the actual application state of every
        output surface and of the two extension paths, together with the
        output paths that never pass the transform stage. A camera whose saved
        settings differ from the running ones reports them and that a restart
        is required. Every camera also reports which labels can become a region
        and which of its configured region labels can never become one. The
        payload holds no credential and no absolute host path.
    """
    from myVision.config.frame_privacy import (
        DETECTION_INPUT_SURFACE,
        FRAME_PRIVACY_SURFACES,
        RECORDING_SURFACE,
        region_category_availability,
    )
    from myVision.frame_privacy.kinds import kind_choices

    entries = _reported_entries(camera_metrics)
    cameras: dict[str, Any] = {}

    for name, camera_config in config.cameras.items():
        settings = camera_config.get_frame_privacy()
        camera_entries = [entry for entry in entries if entry["camera"] == name]

        surfaces: dict[str, Any] = {}

        for surface in FRAME_PRIVACY_SURFACES:
            selected = settings.surface_selected(surface)
            active = settings.applies_to(surface)
            components = [
                _component_entry(entry)
                for entry in camera_entries
                if entry["surface"] == surface
            ]

            if active:
                components.extend(_untransformable_components(camera_config, surface))

            state = _surface_state(components, active)
            surfaces[surface] = {
                "selected": selected,
                "active": active,
                "state": state,
                "transformed": state == "applied",
                "components": components,
            }

        extensions: dict[str, Any] = {}

        for surface, active in (
            (RECORDING_SURFACE, settings.records_transformed()),
            (DETECTION_INPUT_SURFACE, settings.detection_transformed()),
        ):
            components = [
                _component_entry(entry)
                for entry in camera_entries
                if entry["surface"] == surface
            ]
            state = _surface_state(components, active)
            extensions[surface] = {
                "selected": active,
                "active": active,
                "state": state,
                "transformed": state == "applied",
                "components": components,
            }

        running_settings = settings.to_status_dict()
        saved_settings = saved.get(name) if saved is not None else None
        saved_dict = (
            saved_settings.to_status_dict() if saved_settings is not None else None
        )
        available_categories, unavailable_categories = region_category_availability(
            settings.region_categories, camera_config.objects.track
        )

        cameras[name] = {
            "settings": running_settings,
            "saved": saved_dict,
            "restart_required": saved_dict is not None
            and saved_dict != running_settings,
            "available_categories": available_categories,
            "unavailable_categories": unavailable_categories,
            "surfaces": surfaces,
            "extensions": extensions,
        }

    return {
        "cameras": cameras,
        "kinds": kind_choices(),
        "untransformable_paths": _untransformable_paths(),
        "generated_at": time.time(),
    }
