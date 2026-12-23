"""Frame level backpressure for the detection pipeline."""

import logging
import queue
from typing import Protocol

logger = logging.getLogger(__name__)

FrameEntry = tuple[str, float]


class FrameQueue(Protocol):
    """The part of the capture frame queue the gate reads."""

    def get(self, block: bool = True, timeout: float | None = None) -> FrameEntry: ...


class DetectionBackpressureGate:
    """Keep one frame in flight per camera and always prefer the newest frame.

    The gate sits where the detection process takes frames from the capture
    queue. While a frame is in flight, a newer frame replaces the frame that
    has not started processing, and the replaced frame is dropped and counted
    instead of waiting in line. A dropped frame is never mapped from shared
    memory, so the capture ring reuses its slot without extra cleanup, and the
    capture side keeps its non-blocking enqueue and skipped_fps accounting.
    """

    def __init__(self, frame_queue: FrameQueue) -> None:
        self._frame_queue = frame_queue
        self._pending: FrameEntry | None = None
        self._in_flight = False
        self._dropped = 0

    @property
    def in_flight(self) -> bool:
        """Whether a frame is currently being processed."""
        return self._in_flight

    @property
    def pending(self) -> FrameEntry | None:
        """The newest frame that has not started processing."""
        return self._pending

    @property
    def dropped(self) -> int:
        """How many frames were dropped because a newer frame replaced them."""
        return self._dropped

    def offer(self, frame: FrameEntry) -> None:
        """Make a newly arrived frame the pending frame.

        A pending frame that has not started processing is superseded, dropped
        and counted.
        """
        if self._pending is not None:
            self._dropped += 1
            logger.debug(
                "Dropping stale frame %s captured at %s",
                self._pending[0],
                self._pending[1],
            )

        self._pending = frame

    def begin(self) -> FrameEntry | None:
        """Take the pending frame into flight.

        Returns:
            The frame to process, or None while a frame is still in flight or
            nothing is pending
        """
        if self._in_flight or self._pending is None:
            return None

        frame = self._pending
        self._pending = None
        self._in_flight = True
        return frame

    def complete(self) -> None:
        """Mark the in-flight frame as finished."""
        self._in_flight = False

    def collect(self, block: bool = True, timeout: float | None = None) -> None:
        """Move queued frames into the pending slot, keeping only the newest.

        Args:
            block: whether to wait for the first frame
            timeout: seconds to wait for the first frame when blocking

        Raises:
            queue.Empty: If no frame is queued
        """
        if block:
            self.offer(self._frame_queue.get(True, timeout))
        else:
            self.offer(self._frame_queue.get(False))

        # draining a bounded queue never keeps up with a camera, so this ends
        # as soon as the queue is momentarily empty
        while True:
            try:
                frame = self._frame_queue.get(False)
            except queue.Empty:
                return

            self.offer(frame)

    def next_frame(
        self, block: bool = True, timeout: float | None = None
    ) -> FrameEntry | None:
        """Collect the queued frames and take the newest one into flight.

        Args:
            block: whether to wait for the first frame
            timeout: seconds to wait for the first frame when blocking

        Returns:
            The newest frame, or None while a frame is still in flight

        Raises:
            queue.Empty: If no frame is queued
        """
        if self._in_flight:
            return None

        self.collect(block, timeout)
        return self.begin()
