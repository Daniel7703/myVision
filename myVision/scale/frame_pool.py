"""Node-level shared frame pool with reference-counted slot reclamation."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass

FrameData = bytes | bytearray | memoryview


class FramePoolError(RuntimeError):
    """Base error for frame pool operations."""


class FramePoolClosedError(FramePoolError):
    """Raised when publishing or subscribing on a closed frame pool."""


class FramePoolFullError(FramePoolError):
    """Raised when a frame cannot be admitted and drop-on-full is disabled."""


class FrameTooLargeError(FramePoolError):
    """Raised when a frame exceeds the configured maximum frame or pool bytes."""


class FrameLeaseReleasedError(FramePoolError):
    """Raised when reading payload from an already released frame lease."""


class DuplicateConsumerError(FramePoolError, ValueError):
    """Raised when the same consumer identifier subscribes twice for a camera."""


@dataclass(slots=True)
class _FrameSlot:
    slot_id: int
    camera_id: str = ""
    sequence: int = 0
    order: int = 0
    payload: bytes = b""
    refcount: int = 0
    in_use: bool = False


@dataclass(frozen=True, slots=True)
class FramePoolStats:
    """Point-in-time memory and drop counters for a frame pool."""

    capacity_slots: int
    max_total_bytes: int | None
    allocated_slots: int
    active_slots: int
    free_slots: int
    live_bytes: int
    peak_active_slots: int
    peak_live_bytes: int
    frames_published: int
    frames_evicted: int
    frames_dropped: int
    slots_reused: int


class FrameLease:
    """Reference-counted handle keeping one shared frame slot alive."""

    __slots__ = (
        "_pool",
        "_slot",
        "_released",
        "slot_id",
        "camera_id",
        "sequence",
    )

    def __init__(
        self,
        pool: FramePool,
        slot: _FrameSlot,
    ) -> None:
        self._pool = pool
        self._slot: _FrameSlot | None = slot
        self._released = False
        self.slot_id = slot.slot_id
        self.camera_id = slot.camera_id
        self.sequence = slot.sequence

    @property
    def released(self) -> bool:
        return self._released

    @property
    def payload(self) -> bytes:
        if self._slot is None or self._released:
            raise FrameLeaseReleasedError("frame lease has already been released")
        return self._slot.payload

    def release(self) -> None:
        self._pool._release_lease(self)

    def __enter__(self) -> FrameLease:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.release()


class FrameConsumer:
    """Bounded per-consumer queue that drops old frames for slow readers."""

    __slots__ = (
        "_pool",
        "consumer_id",
        "camera_id",
        "_max_pending",
        "_pending",
        "_closed",
        "_dropped",
    )

    def __init__(
        self,
        pool: FramePool,
        consumer_id: str,
        camera_id: str,
        max_pending: int,
    ) -> None:
        self._pool = pool
        self.consumer_id = consumer_id
        self.camera_id = camera_id
        self._max_pending = max_pending
        self._pending: deque[FrameLease] = deque()
        self._closed = False
        self._dropped = 0

    @property
    def max_pending(self) -> int:
        return self._max_pending

    @property
    def dropped_count(self) -> int:
        return self._dropped

    @property
    def pending_count(self) -> int:
        with self._pool._condition:
            return len(self._pending)

    @property
    def closed(self) -> bool:
        with self._pool._condition:
            return self._closed

    def acquire(self, timeout: float | None = None) -> FrameLease | None:
        """Wait for and return the next frame lease, or ``None`` on timeout/close."""
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must not be negative")
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._pool._condition:
            while not self._pending and not self._closed and not self._pool.closed:
                if deadline is None:
                    self._pool._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._pool._condition.wait(remaining)
            if not self._pending:
                return None
            return self._pending.popleft()

    def poll(self) -> FrameLease | None:
        """Return the next pending frame lease without waiting."""
        with self._pool._condition:
            if not self._pending:
                return None
            return self._pending.popleft()

    def close(self) -> None:
        self._pool._close_consumer(self)

    def _close_locked(self) -> None:
        if self._closed:
            return
        self._closed = True
        while self._pending:
            lease = self._pending.popleft()
            self._pool._release_lease_locked(lease)

    def __enter__(self) -> FrameConsumer:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()


class FramePool:
    """Bounded node-wide frame slots shared by multiple consumers.

    Each published frame occupies one slot until no consumer holds a lease and
    the frame is no longer the camera's latest frame. Slow consumers drop older
    pending frames per camera based on their ``max_pending`` queue bound.
    """

    def __init__(
        self,
        max_slots: int,
        *,
        max_total_bytes: int | None = None,
        max_frame_bytes: int | None = None,
        drop_on_full: bool = True,
    ) -> None:
        if max_slots < 1:
            raise ValueError("max_slots must be at least 1")
        if max_total_bytes is not None and max_total_bytes < 1:
            raise ValueError("max_total_bytes must be positive")
        if max_frame_bytes is not None and max_frame_bytes < 1:
            raise ValueError("max_frame_bytes must be positive")

        self._max_slots = max_slots
        self._max_total_bytes = max_total_bytes
        self._max_frame_bytes = max_frame_bytes
        self._drop_on_full = drop_on_full

        self._condition = threading.Condition(threading.RLock())
        self._slots: dict[int, _FrameSlot] = {}
        self._free_slot_ids: list[int] = []
        self._latest: dict[str, _FrameSlot] = {}
        self._consumers: dict[tuple[str, str], FrameConsumer] = {}
        self._consumers_by_camera: dict[str, list[FrameConsumer]] = {}
        self._sequences: dict[str, int] = {}
        self._dropped_by_camera: dict[str, int] = {}
        self._next_slot_id = 0
        self._publish_order = 0
        self._closed = False

        self._active_slots = 0
        self._live_bytes = 0
        self._peak_active_slots = 0
        self._peak_live_bytes = 0
        self._frames_published = 0
        self._frames_evicted = 0
        self._frames_dropped = 0
        self._slots_reused = 0

    @property
    def closed(self) -> bool:
        return self._closed

    def publish(self, camera_id: str, frame: FrameData) -> int | None:
        """Publish the newest frame for a camera and notify its consumers.

        Returns the camera-local frame sequence, or ``None`` when the frame was
        dropped because all slots or byte budget are held by pinned leases.
        """
        if not camera_id:
            raise ValueError("camera_id must not be empty")
        data = bytes(frame)
        with self._condition:
            if self._closed:
                raise FramePoolClosedError("cannot publish on a closed frame pool")
            if self._max_frame_bytes is not None and len(data) > self._max_frame_bytes:
                raise FrameTooLargeError(
                    f"frame of {len(data)} bytes exceeds max_frame_bytes"
                )
            if self._max_total_bytes is not None and len(data) > self._max_total_bytes:
                raise FrameTooLargeError(
                    f"frame of {len(data)} bytes exceeds max_total_bytes"
                )

            if not self._can_admit_locked(len(data)):
                self._count_dropped_locked(camera_id)
                if self._drop_on_full:
                    return None
                raise FramePoolFullError(
                    f"no frame pool capacity for camera {camera_id!r}"
                )

            old_latest = self._latest.get(camera_id)
            if old_latest is not None and old_latest.refcount == 0:
                self._latest.pop(camera_id, None)
                self._free_slot_locked(old_latest)
            if not self._make_room_locked(len(data)):
                self._count_dropped_locked(camera_id)
                if self._drop_on_full:
                    return None
                raise FramePoolFullError(
                    f"no frame pool capacity for camera {camera_id!r}"
                )

            sequence = self._sequences.get(camera_id, 0) + 1
            self._publish_order += 1
            slot = self._allocate_slot_locked(
                camera_id,
                sequence,
                data,
                self._publish_order,
            )
            self._sequences[camera_id] = sequence
            self._latest[camera_id] = slot
            self._frames_published += 1
            self._dropped_by_camera.setdefault(camera_id, 0)

            for consumer in list(self._consumers_by_camera.get(camera_id, ())):
                self._push_to_consumer_locked(consumer, slot)

            self._condition.notify_all()
            return sequence

    def subscribe(
        self,
        camera_id: str,
        consumer_id: str,
        *,
        max_pending: int = 1,
    ) -> FrameConsumer:
        if not camera_id:
            raise ValueError("camera_id must not be empty")
        if not consumer_id:
            raise ValueError("consumer_id must not be empty")
        if max_pending < 1:
            raise ValueError("max_pending must be at least 1")
        with self._condition:
            if self._closed:
                raise FramePoolClosedError("cannot subscribe to a closed frame pool")
            key = (camera_id, consumer_id)
            if key in self._consumers:
                raise DuplicateConsumerError(
                    f"consumer {consumer_id!r} already subscribed to {camera_id!r}"
                )
            consumer = FrameConsumer(self, consumer_id, camera_id, max_pending)
            self._consumers[key] = consumer
            self._consumers_by_camera.setdefault(camera_id, []).append(consumer)
            return consumer

    def latest(self, camera_id: str) -> FrameLease | None:
        """Acquire a new lease on the latest frame for a camera."""
        with self._condition:
            slot = self._latest.get(camera_id)
            if slot is None or self._closed:
                return None
            return self._new_lease_locked(slot)

    def latest_sequence(self, camera_id: str) -> int | None:
        with self._condition:
            slot = self._latest.get(camera_id)
            return None if slot is None else slot.sequence

    def dropped_frames(self, camera_id: str) -> int:
        with self._condition:
            return self._dropped_by_camera.get(camera_id, 0)

    def stats(self) -> FramePoolStats:
        with self._condition:
            return FramePoolStats(
                capacity_slots=self._max_slots,
                max_total_bytes=self._max_total_bytes,
                allocated_slots=len(self._slots),
                active_slots=self._active_slots,
                free_slots=len(self._free_slot_ids),
                live_bytes=self._live_bytes,
                peak_active_slots=self._peak_active_slots,
                peak_live_bytes=self._peak_live_bytes,
                frames_published=self._frames_published,
                frames_evicted=self._frames_evicted,
                frames_dropped=self._frames_dropped,
                slots_reused=self._slots_reused,
            )

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            for consumer in list(self._consumers.values()):
                consumer._close_locked()
            self._consumers.clear()
            self._consumers_by_camera.clear()
            for slot in list(self._latest.values()):
                if slot.refcount == 0:
                    self._free_slot_locked(slot)
            self._latest.clear()
            self._condition.notify_all()

    def _can_admit_locked(self, incoming_bytes: int) -> bool:
        if self._max_total_bytes is not None:
            unpinned_bytes = sum(
                len(slot.payload)
                for slot in self._latest.values()
                if slot.refcount == 0
            )
            if (
                self._live_bytes - unpinned_bytes + incoming_bytes
                > self._max_total_bytes
            ):
                return False
        if not self._free_slot_ids and len(self._slots) >= self._max_slots:
            return any(slot.refcount == 0 for slot in self._latest.values())
        return True

    def _make_room_locked(self, incoming_bytes: int) -> bool:
        while True:
            needs_slot = not self._free_slot_ids and len(self._slots) >= self._max_slots
            needs_bytes = (
                self._max_total_bytes is not None
                and self._live_bytes + incoming_bytes > self._max_total_bytes
            )
            if not needs_slot and not needs_bytes:
                return True

            candidate = self._oldest_unpinned_latest_locked()
            if candidate is None:
                return False

            camera_id = candidate.camera_id
            if self._latest.get(camera_id) is candidate:
                self._latest.pop(camera_id, None)
            self._free_slot_locked(candidate)
            self._frames_evicted += 1
            self._count_dropped_locked(camera_id)

    def _oldest_unpinned_latest_locked(self) -> _FrameSlot | None:
        candidates = [slot for slot in self._latest.values() if slot.refcount == 0]
        if not candidates:
            return None
        return min(candidates, key=lambda slot: slot.order)

    def _allocate_slot_locked(
        self,
        camera_id: str,
        sequence: int,
        payload: bytes,
        order: int,
    ) -> _FrameSlot:
        if self._free_slot_ids:
            slot_id = self._free_slot_ids.pop()
            slot = self._slots[slot_id]
            self._slots_reused += 1
        else:
            slot_id = self._next_slot_id
            self._next_slot_id += 1
            slot = _FrameSlot(slot_id=slot_id)
            self._slots[slot_id] = slot

        slot.camera_id = camera_id
        slot.sequence = sequence
        slot.order = order
        slot.payload = payload
        slot.refcount = 0
        slot.in_use = True
        self._active_slots += 1
        self._live_bytes += len(payload)
        if self._active_slots > self._peak_active_slots:
            self._peak_active_slots = self._active_slots
        if self._live_bytes > self._peak_live_bytes:
            self._peak_live_bytes = self._live_bytes
        return slot

    def _free_slot_locked(self, slot: _FrameSlot) -> None:
        if not slot.in_use:
            return
        slot.in_use = False
        slot.refcount = 0
        self._active_slots -= 1
        self._live_bytes -= len(slot.payload)
        slot.payload = b""
        self._free_slot_ids.append(slot.slot_id)

    def _new_lease_locked(self, slot: _FrameSlot) -> FrameLease:
        slot.refcount += 1
        return FrameLease(self, slot)

    def _release_lease(self, lease: FrameLease) -> None:
        with self._condition:
            self._release_lease_locked(lease)

    def _release_lease_locked(self, lease: FrameLease) -> None:
        if lease._released:
            return
        slot = lease._slot
        lease._released = True
        lease._slot = None
        if slot is None:
            return
        slot.refcount -= 1
        if slot.refcount < 0:
            raise FramePoolError("frame slot reference count became negative")
        if (
            slot.refcount == 0
            and slot.in_use
            and self._latest.get(slot.camera_id) is not slot
        ):
            self._free_slot_locked(slot)

    def _push_to_consumer_locked(
        self, consumer: FrameConsumer, slot: _FrameSlot
    ) -> None:
        lease = self._new_lease_locked(slot)
        consumer._pending.append(lease)
        while len(consumer._pending) > consumer._max_pending:
            dropped = consumer._pending.popleft()
            consumer._dropped += 1
            self._count_dropped_locked(slot.camera_id)
            self._release_lease_locked(dropped)

    def _count_dropped_locked(self, camera_id: str) -> None:
        self._frames_dropped += 1
        self._dropped_by_camera[camera_id] = (
            self._dropped_by_camera.get(camera_id, 0) + 1
        )

    def _close_consumer(self, consumer: FrameConsumer) -> None:
        with self._condition:
            consumer._close_locked()
            key = (consumer.camera_id, consumer.consumer_id)
            self._consumers.pop(key, None)
            camera_consumers = self._consumers_by_camera.get(consumer.camera_id)
            if camera_consumers is not None:
                if consumer in camera_consumers:
                    camera_consumers.remove(consumer)
                if not camera_consumers:
                    self._consumers_by_camera.pop(consumer.camera_id, None)
            self._condition.notify_all()
