"""Bounded inference latency samples and percentiles for detector processes."""

import logging
import time
from collections import deque
from multiprocessing import Value
from typing import Any

from myVision.const import FREQUENCY_STATS_POINTS

logger = logging.getLogger(__name__)

# How many of the most recent inference durations a detector process keeps.
# The window is a fixed size ring, so its memory use does not grow with uptime.
LATENCY_WINDOW_CAPACITY = 512

# Written to the cross process values while the window holds no sample, so the
# stats side can tell an unavailable percentile from a real duration.
LATENCY_UNAVAILABLE = -1.0

# Percentiles are recomputed on the stats refresh cadence instead of on every
# inference, which keeps the cross process writes rare.
LATENCY_PUBLISH_INTERVAL = float(FREQUENCY_STATS_POINTS)


def _interpolated_percentile(ordered: list[float], fraction: float) -> float:
    """Return one percentile of an ascending list of samples.

    Args:
        ordered: The samples in ascending order
        fraction: The percentile to compute, between 0 and 1

    Returns:
        The interpolated percentile
    """
    if len(ordered) == 1:
        return ordered[0]

    position = fraction * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


class LatencyWindow:
    """Fixed capacity ring of inference durations in seconds."""

    def __init__(self, capacity: int = LATENCY_WINDOW_CAPACITY) -> None:
        """Create a window.

        Args:
            capacity: How many of the most recent samples to keep

        Raises:
            ValueError: If the capacity is not positive
        """
        if capacity < 1:
            raise ValueError("Latency window capacity must be positive")

        self._samples: deque[float] = deque(maxlen=capacity)

    @property
    def capacity(self) -> int:
        """How many samples the window keeps."""
        return self._samples.maxlen or 0

    def __len__(self) -> int:
        return len(self._samples)

    def add(self, sample: float) -> None:
        """Record one duration, dropping the oldest sample when the ring is full."""
        self._samples.append(sample)

    def percentiles(self) -> tuple[float, float, float] | None:
        """Return p50, p95 and p99 of the samples in the window.

        Returns:
            The three percentiles in seconds, or None while the window is empty
        """
        if not self._samples:
            return None

        ordered = sorted(self._samples)
        return (
            _interpolated_percentile(ordered, 0.50),
            _interpolated_percentile(ordered, 0.95),
            _interpolated_percentile(ordered, 0.99),
        )


class LatencyValues:
    """Cross process values a detector process publishes its percentiles to.

    The parent process creates them, the detector process writes them and the
    stats side only ever reads them.
    """

    def __init__(self) -> None:
        self.p50: Any = Value("d", LATENCY_UNAVAILABLE)
        self.p95: Any = Value("d", LATENCY_UNAVAILABLE)
        self.p99: Any = Value("d", LATENCY_UNAVAILABLE)

    def publish(self, percentiles: tuple[float, float, float] | None) -> None:
        """Write percentiles in seconds, or mark them unavailable.

        Args:
            percentiles: p50, p95 and p99 in seconds, or None while unavailable
        """
        if percentiles is None:
            self.clear()
            return

        self.p50.value, self.p95.value, self.p99.value = percentiles

    def clear(self) -> None:
        """Mark every percentile unavailable."""
        self.p50.value = LATENCY_UNAVAILABLE
        self.p95.value = LATENCY_UNAVAILABLE
        self.p99.value = LATENCY_UNAVAILABLE


class LatencyReporter:
    """Record inference durations and publish percentiles on a fixed cadence."""

    def __init__(
        self,
        values: LatencyValues,
        capacity: int = LATENCY_WINDOW_CAPACITY,
        interval: float = LATENCY_PUBLISH_INTERVAL,
    ) -> None:
        """Create a reporter.

        Args:
            values: The cross process values to publish to
            capacity: How many of the most recent samples to keep
            interval: Seconds between two published snapshots
        """
        self._values = values
        self._window = LatencyWindow(capacity)
        self._interval = interval
        self._published_at = 0.0

    def record(self, duration: float) -> None:
        """Add one inference duration in seconds and publish when it is due."""
        was_empty = len(self._window) == 0
        self._window.add(duration)
        now = time.monotonic()

        # the first sample of an empty window is published right away, so a
        # detector that completed an inference never reports unavailable
        if was_empty or now - self._published_at >= self._interval:
            self._values.publish(self._window.percentiles())
            self._published_at = now


def read_percentiles(values: Any) -> dict[str, float | None]:
    """Read published percentiles in milliseconds.

    Args:
        values: The values a detector process published to, or None

    Returns:
        p50, p95 and p99 in milliseconds, each None while unavailable
    """
    percentiles: dict[str, float | None] = {}

    for key in ("p50", "p95", "p99"):
        shared = getattr(values, key, None)
        raw = getattr(shared, "value", None)
        percentiles[key] = (
            round(float(raw) * 1000, 2)
            if isinstance(raw, (int, float)) and raw >= 0
            else None
        )

    return percentiles
