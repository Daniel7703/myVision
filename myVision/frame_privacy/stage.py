"""The output side transform stage.

One stage instance serves one camera, one output surface and one component
of that surface. It owns the transform call, the frame rate cap, the failure
boundary and the status report, so every output surface only has to hand it
a frame and take the frame it returns.

The stage never blocks an output path: a failure returns the untransformed
frame together with the reason, and the next frame retries.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

import numpy as np

from myVision.config.frame_privacy import (
    FramePrivacySettings,
    NoRegionFallbackEnum,
    RegionModeEnum,
)
from myVision.frame_privacy.kinds import TransformFn, get_kind
from myVision.frame_privacy.regions import RegionBox
from myVision.frame_privacy.status import (
    raise_degraded_notice,
    raise_untransformable_notice,
    report_status,
    resolve_degraded_notice,
)

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_TIME_BUDGET_SECONDS",
    "FramePrivacyStage",
    "StageRegistry",
    "SurfaceState",
    "TransformResult",
]

# A transform that takes longer than this is reported as not applied. The
# check is made after the call, so it never interrupts a transform that is
# already running and never adds a wait to an output path.
DEFAULT_TIME_BUDGET_SECONDS = 0.5

# How often a stage refreshes its counters while its state does not change
STATUS_REFRESH_SECONDS = 5.0


class SurfaceState(str, Enum):
    """What a component of an output surface actually did."""

    off = "off"
    pending = "pending"
    applied = "applied"
    degraded = "degraded"
    untransformable = "untransformable"


@dataclass(frozen=True)
class TransformResult:
    """The frame an output surface has to send, and what happened to it.

    Attributes:
        frame: The frame to output. It is the input frame when the transform
            was not applied
        applied: Whether the returned frame holds transformed pixels
        state: State of the component after this call
        reason: Readable reason when the transform was not applied
        scope: What was transformed: full_frame, regions or none
        reused: Whether the most recent transformed result was reused
            because the frame rate cap was reached
    """

    frame: np.ndarray
    applied: bool
    state: SurfaceState
    reason: str | None
    scope: str
    reused: bool


def _is_valid_frame(output: Any, reference: np.ndarray) -> bool:
    """Whether a transform result can replace the frame it was given."""
    return (
        isinstance(output, np.ndarray)
        and output.shape == reference.shape
        and output.dtype == reference.dtype
    )


def _apply_to_regions(
    frame: np.ndarray,
    regions: Sequence[RegionBox],
    apply_fn: TransformFn,
    params: Mapping[str, float],
) -> np.ndarray:
    """Transform only the pixels of the given regions.

    Args:
        frame: The frame being output
        regions: The regions of this frame
        apply_fn: The transform of the selected kind
        params: The effective parameters of the selected kind

    Returns:
        A copy of the frame whose regions hold transformed pixels

    Raises:
        ValueError: A region came back with a shape the frame cannot hold
    """
    output = frame.copy()

    for region in regions:
        area = frame[region.y1 : region.y2, region.x1 : region.x2]
        transformed = apply_fn(area, params)

        if not _is_valid_frame(transformed, area):
            raise ValueError("transform returned a region with an unexpected shape")

        output[region.y1 : region.y2, region.x1 : region.x2] = transformed

    return output


class FramePrivacyStage:
    """Applies one camera's transform to one component of one output surface.

    Attributes:
        camera: Camera name
        surface: Output surface, or an extension path
        component: The component of the surface this instance serves
    """

    def __init__(
        self,
        camera: str,
        surface: str,
        component: str,
        settings: FramePrivacySettings,
        *,
        on_demand: bool = False,
        reporter: Callable[[dict[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        time_budget_seconds: float = DEFAULT_TIME_BUDGET_SECONDS,
    ) -> None:
        """Create a stage.

        Args:
            camera: Camera name
            surface: Output surface, or an extension path
            component: The component of the surface this instance serves
            settings: The resolved settings of the camera
            on_demand: Whether every frame must be transformed, which is the
                case for a single frame that was asked for
            reporter: Receives the status reports, defaults to the shared
                status reporter
            clock: Monotonic clock used for the frame rate cap
            time_budget_seconds: Longest a transform may take before it
                counts as not applied
        """
        self.camera = camera
        self.surface = surface
        self.component = component
        self._settings = settings
        self._on_demand = on_demand
        self._reporter = reporter if reporter is not None else report_status
        self._clock = clock
        self._time_budget = time_budget_seconds

        self._state = SurfaceState.pending
        self._reason: str | None = None
        self._scope = "none"

        self._transformed = 0
        self._reused = 0
        self._skipped = 0
        self._started_at = self._clock()
        self._last_output: np.ndarray | None = None
        self._last_applied_at: float | None = None

        self._last_state_key: tuple[str, str | None, str] | None = None
        self._last_counters: tuple[int, int, int] = (0, 0, 0)
        self._last_report_at = self._started_at

        if not settings.applies_to(surface):
            self._state = SurfaceState.off

        self._report(force=True)

    @property
    def state(self) -> SurfaceState:
        """The state of this component."""
        return self._state

    @property
    def min_interval(self) -> float:
        """Shortest time between two transforms of a continuous surface."""
        max_fps = self._settings.max_fps

        if max_fps <= 0:
            return 0.0

        return 1.0 / max_fps

    def status(self) -> dict[str, Any]:
        """Return the status report of this component."""
        now = self._clock()
        elapsed = now - self._started_at
        transform_fps = self._transformed / elapsed if elapsed > 0 else 0.0

        return {
            "camera": self.camera,
            "surface": self.surface,
            "component": self.component,
            "state": self._state.value,
            "transformed": self._state == SurfaceState.applied,
            "reason": self._reason,
            "scope": self._scope,
            "kind": self._settings.kind,
            "on_demand": self._on_demand,
            "transformed_frames": self._transformed,
            "reused_frames": self._reused,
            "skipped_frames": self._skipped,
            "transform_fps": round(transform_fps, 2),
            "updated_at": time.time(),
        }

    def mark_untransformable(self, reason: str) -> None:
        """Record that this component cannot pass the stage at all.

        Args:
            reason: Readable reason the component cannot be transformed
        """
        self._set_state(SurfaceState.untransformable, reason, "none")
        self._report(force=True)

    def apply(
        self,
        frame: np.ndarray,
        regions: Sequence[RegionBox] | None = None,
    ) -> TransformResult:
        """Return the frame this component has to output.

        Args:
            frame: The frame in BGR, before any overlay, crop or scale
            regions: Regions of this frame, or None when this path has no
                detection data for the frame

        Returns:
            The frame to output and what the stage did to it
        """
        settings = self._settings

        if not settings.applies_to(self.surface):
            self._set_state(SurfaceState.off, None, "none")
            self._report()
            return TransformResult(
                frame=frame,
                applied=False,
                state=SurfaceState.off,
                reason=None,
                scope="none",
                reused=False,
            )

        spec = get_kind(settings.kind)

        if spec is None or spec.apply is None:
            reason = (
                spec.unavailable_reason
                if spec is not None and spec.unavailable_reason
                else f"transform kind '{settings.kind}' has no implementation"
            )
            return self._degrade(frame, reason)

        now = self._clock()

        if not self._on_demand and self._can_reuse(now, frame):
            self._reused += 1
            self._report()
            return TransformResult(
                frame=self._last_output,  # type: ignore[arg-type]
                applied=True,
                state=SurfaceState.applied,
                reason=None,
                scope=self._scope,
                reused=True,
            )

        scope = "full_frame"

        if settings.region_mode == RegionModeEnum.detections:
            boxes = list(regions or [])

            if not boxes:
                if settings.no_region_fallback == NoRegionFallbackEnum.untransformed:
                    return self._degrade(
                        frame,
                        "this frame has no region and the fallback is untransformed",
                    )

                # the fallback transforms the whole frame instead
                scope = "full_frame"
            else:
                scope = "regions"

        started = self._clock()

        try:
            if scope == "regions":
                output = _apply_to_regions(
                    frame, list(regions or []), spec.apply, settings.params
                )
            else:
                output = spec.apply(frame, settings.params)
        except Exception as err:
            return self._degrade(frame, f"{type(err).__name__}: {err}")

        duration = self._clock() - started

        if duration > self._time_budget:
            return self._degrade(
                frame,
                f"transform took {duration:.3f}s, the budget is "
                f"{self._time_budget:.3f}s",
            )

        if not _is_valid_frame(output, frame):
            return self._degrade(frame, "transform returned an invalid frame")

        self._transformed += 1
        self._last_output = output
        self._last_applied_at = self._clock()
        self._set_state(SurfaceState.applied, None, scope)
        self._report()

        return TransformResult(
            frame=output,
            applied=True,
            state=SurfaceState.applied,
            reason=None,
            scope=scope,
            reused=False,
        )

    def _can_reuse(self, now: float, frame: np.ndarray) -> bool:
        """Whether the most recent transformed result may be sent again."""
        if self._last_output is None or self._last_applied_at is None:
            return False

        if self._last_output.shape != frame.shape:
            return False

        return (now - self._last_applied_at) < self.min_interval

    def _degrade(self, frame: np.ndarray, reason: str) -> TransformResult:
        """Return the untransformed frame and record why it was not applied."""
        # a failed transform leaves nothing to reuse, so the next frame retries
        self._last_output = None
        self._last_applied_at = None
        self._set_state(SurfaceState.degraded, reason, "none")
        self._report(force=True)

        return TransformResult(
            frame=frame,
            applied=False,
            state=SurfaceState.degraded,
            reason=reason,
            scope="none",
            reused=False,
        )

    def _set_state(self, state: SurfaceState, reason: str | None, scope: str) -> None:
        previous = self._state
        self._state = state
        self._reason = reason
        self._scope = scope

        if previous == state:
            return

        if state == SurfaceState.degraded and reason:
            raise_degraded_notice(self.camera, self.surface, self.component, reason)
        elif previous == SurfaceState.degraded:
            resolve_degraded_notice(self.camera)

        if state == SurfaceState.untransformable and reason:
            raise_untransformable_notice(
                self.camera, self.surface, self.component, reason
            )

    def _report(self, force: bool = False) -> None:
        """Send a status report when the state changed or the counters aged."""
        now = self._clock()
        state_key = (self._state.value, self._reason, self._scope)
        counters = (self._transformed, self._reused, self._skipped)
        changed = state_key != self._last_state_key
        aged = (
            counters != self._last_counters
            and (now - self._last_report_at) >= STATUS_REFRESH_SECONDS
        )

        if not (force or changed or aged):
            return

        self._last_state_key = state_key
        self._last_counters = counters
        self._last_report_at = now

        try:
            self._reporter(self.status())
        except Exception:
            logger.debug(
                "Failed to report frame privacy status for camera %s", self.camera
            )


class StageRegistry:
    """Keeps one stage per camera, surface and component of a process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stages: dict[
            tuple[str, str, str], tuple[Any, bool, FramePrivacyStage]
        ] = {}

    def get(
        self,
        camera: str,
        surface: str,
        component: str,
        settings: FramePrivacySettings,
        *,
        on_demand: bool = False,
    ) -> FramePrivacyStage:
        """Return the stage of one component, creating it when needed.

        Args:
            camera: Camera name
            surface: Output surface, or an extension path
            component: The component of the surface
            settings: The resolved settings of the camera
            on_demand: Whether every frame must be transformed

        Returns:
            The stage of this component
        """
        key = (camera, surface, component)

        with self._lock:
            cached = self._stages.get(key)

            if cached is not None and cached[0] is settings and cached[1] == on_demand:
                return cached[2]

            stage = FramePrivacyStage(
                camera, surface, component, settings, on_demand=on_demand
            )
            self._stages[key] = (settings, on_demand, stage)

            return stage

    def clear(self) -> None:
        """Drop every cached stage."""
        with self._lock:
            self._stages.clear()
