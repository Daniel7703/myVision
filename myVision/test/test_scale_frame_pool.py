"""Tests for the shared reference-counted frame pool."""

from __future__ import annotations

import threading
import time
import unittest

from myVision.scale.frame_pool import (
    DuplicateConsumerError,
    FrameLease,
    FrameLeaseReleasedError,
    FramePool,
    FramePoolClosedError,
    FramePoolFullError,
    FrameTooLargeError,
)


class TestFramePool(unittest.TestCase):
    def test_shared_slots_multiple_consumers_and_reclamation(self) -> None:
        pool = FramePool(max_slots=2, max_total_bytes=1024)
        self.addCleanup(pool.close)
        first = pool.subscribe("cam-a", "consumer-1", max_pending=2)
        second = pool.subscribe("cam-a", "consumer-2", max_pending=2)

        sequence = pool.publish("cam-a", b"frame-1")
        self.assertEqual(sequence, 1)
        lease_first = first.poll()
        lease_second = second.poll()
        self.assertIsNotNone(lease_first)
        self.assertIsNotNone(lease_second)
        assert lease_first is not None and lease_second is not None
        self.assertEqual(lease_first.slot_id, lease_second.slot_id)
        self.assertEqual(lease_first.camera_id, "cam-a")
        self.assertEqual(lease_first.sequence, 1)
        self.assertEqual(lease_first.payload, b"frame-1")
        self.assertIs(lease_first.payload, lease_second.payload)

        stats = pool.stats()
        self.assertEqual(stats.active_slots, 1)
        self.assertEqual(stats.live_bytes, len(b"frame-1"))
        self.assertEqual(stats.peak_active_slots, 1)

        latest = pool.latest("cam-a")
        self.assertIsNotNone(latest)
        assert latest is not None
        self.assertEqual(latest.slot_id, lease_first.slot_id)
        lease_first.release()
        self.assertTrue(lease_first.released)
        self.assertEqual(lease_second.payload, b"frame-1")
        self.assertEqual(latest.payload, b"frame-1")
        with self.assertRaises(FrameLeaseReleasedError):
            _ = lease_first.payload
        lease_first.release()

        lease_second.release()
        self.assertEqual(latest.payload, b"frame-1")
        self.assertEqual(pool.stats().active_slots, 1)
        latest.release()
        self.assertEqual(pool.stats().active_slots, 1)
        self.assertEqual(pool.stats().live_bytes, len(b"frame-1"))

        self.assertEqual(pool.publish("cam-a", b"frame-2"), 2)
        reused = pool.stats()
        self.assertEqual(reused.active_slots, 1)
        self.assertEqual(reused.live_bytes, len(b"frame-2"))
        self.assertEqual(reused.peak_active_slots, 1)
        self.assertEqual(reused.peak_live_bytes, len(b"frame-1"))
        self.assertGreaterEqual(reused.slots_reused, 1)

        new_lease = pool.latest("cam-a")
        self.assertIsNotNone(new_lease)
        assert new_lease is not None
        self.assertEqual(new_lease.payload, b"frame-2")
        self.assertEqual(new_lease.slot_id, lease_second.slot_id)
        with new_lease as scoped:
            self.assertEqual(scoped.payload, b"frame-2")
        with self.assertRaises(FrameLeaseReleasedError):
            _ = new_lease.payload
        self.assertEqual(pool.latest_sequence("cam-a"), 2)

    def test_per_camera_dropping_isolated_between_consumers(self) -> None:
        pool = FramePool(max_slots=4)
        self.addCleanup(pool.close)
        slow_a = pool.subscribe("cam-a", "slow", max_pending=1)
        slow_b = pool.subscribe("cam-b", "slow", max_pending=1)

        for frame in (b"a-1", b"a-2", b"a-3"):
            self.assertIsNotNone(pool.publish("cam-a", frame))
        for frame in (b"b-1", b"b-2"):
            self.assertIsNotNone(pool.publish("cam-b", frame))

        self.assertEqual(slow_a.dropped_count, 2)
        self.assertEqual(slow_b.dropped_count, 1)
        self.assertEqual(pool.dropped_frames("cam-a"), 2)
        self.assertEqual(pool.dropped_frames("cam-b"), 1)
        self.assertEqual(pool.dropped_frames("cam-c"), 0)
        self.assertEqual(pool.stats().frames_dropped, 3)

        lease_a = slow_a.acquire(timeout=0)
        lease_b = slow_b.acquire(timeout=0)
        self.assertIsNotNone(lease_a)
        self.assertIsNotNone(lease_b)
        assert lease_a is not None and lease_b is not None
        self.assertEqual(lease_a.payload, b"a-3")
        self.assertEqual(lease_a.sequence, 3)
        self.assertEqual(lease_b.payload, b"b-2")
        self.assertEqual(lease_b.sequence, 2)
        lease_a.release()
        lease_b.release()
        self.assertIsNone(slow_a.acquire(timeout=0.01))
        self.assertIsNone(slow_b.poll())

        with self.assertRaises(DuplicateConsumerError):
            pool.subscribe("cam-a", "slow")
        with self.assertRaises(ValueError):
            pool.subscribe("cam-a", "invalid", max_pending=0)

    def test_byte_and_slot_memory_boundaries(self) -> None:
        pool = FramePool(max_slots=2, max_total_bytes=10)
        self.addCleanup(pool.close)
        self.assertEqual(pool.publish("cam-a", b"aaaa"), 1)
        self.assertEqual(pool.publish("cam-b", b"bbbb"), 1)

        self.assertEqual(pool.publish("cam-c", b"cccc"), 1)
        stats = pool.stats()
        self.assertLessEqual(stats.allocated_slots, 2)
        self.assertEqual(stats.active_slots, 2)
        self.assertEqual(stats.live_bytes, 8)
        self.assertLessEqual(stats.peak_live_bytes, 10)
        self.assertEqual(stats.frames_evicted, 1)
        self.assertEqual(pool.dropped_frames("cam-a"), 1)
        self.assertEqual(pool.dropped_frames("cam-b"), 0)
        self.assertIsNone(pool.latest("cam-a"))

        pinned_b = pool.latest("cam-b")
        self.assertIsNotNone(pinned_b)
        assert pinned_b is not None
        self.assertEqual(pool.publish("cam-d", b"dddd"), 1)
        self.assertEqual(pool.publish("cam-d", b"dddd"), 2)
        stats = pool.stats()
        self.assertLessEqual(stats.active_slots, 2)
        self.assertLessEqual(stats.live_bytes, 10)
        self.assertEqual(pool.latest_sequence("cam-b"), 1)
        self.assertEqual(pinned_b.payload, b"bbbb")
        pinned_b.release()

        self.assertEqual(pool.publish("cam-e", b"eeee"), 1)
        stats = pool.stats()
        self.assertLessEqual(stats.live_bytes, 10)
        self.assertLessEqual(stats.peak_live_bytes, 10)

        with self.assertRaises(FrameTooLargeError):
            pool.publish("cam-f", b"12345678901")
        self.assertEqual(pool.latest_sequence("cam-f"), None)

    def test_pinned_slot_blocks_eviction_and_is_reclaimed(self) -> None:
        pool = FramePool(max_slots=1, max_total_bytes=8)
        self.addCleanup(pool.close)
        self.assertEqual(pool.publish("cam-a", b"aaaa"), 1)
        pinned = pool.latest("cam-a")
        self.assertIsNotNone(pinned)
        assert pinned is not None

        self.assertIsNone(pool.publish("cam-a", b"bbbb"))
        self.assertEqual(pool.stats().active_slots, 1)
        self.assertEqual(pool.stats().frames_dropped, 1)
        self.assertEqual(pool.dropped_frames("cam-a"), 1)
        self.assertEqual(pool.latest_sequence("cam-a"), 1)
        self.assertEqual(pinned.payload, b"aaaa")
        pinned.release()
        self.assertEqual(pool.stats().active_slots, 1)
        self.assertEqual(pool.stats().live_bytes, 4)
        self.assertEqual(pool.latest_sequence("cam-a"), 1)
        preserved = pool.latest("cam-a")
        self.assertIsNotNone(preserved)
        assert preserved is not None
        self.assertEqual(preserved.payload, b"aaaa")
        preserved.release()
        self.assertEqual(pool.publish("cam-a", b"cccc"), 2)
        self.assertEqual(pool.latest_sequence("cam-a"), 2)
        lease_cleanup = pool.latest("cam-a")
        self.assertIsNotNone(lease_cleanup)
        assert lease_cleanup is not None
        lease_cleanup.release()
        self.assertEqual(pool.publish("cam-a", b"dddd"), 3)
        self.assertEqual(pool.latest_sequence("cam-a"), 3)

        strict = FramePool(max_slots=1, drop_on_full=False)
        self.addCleanup(strict.close)
        strict.publish("cam-a", b"one")
        lease = strict.latest("cam-a")
        self.assertIsNotNone(lease)
        assert lease is not None
        with self.assertRaises(FramePoolFullError):
            strict.publish("cam-a", b"two")
        self.assertFalse(lease.released)
        self.assertEqual(lease.payload, b"one")
        lease.release()
        self.assertEqual(strict.publish("cam-a", b"two"), 2)

    def test_many_cameras_keep_memory_bounded_and_slots_recycled(self) -> None:
        pool = FramePool(max_slots=3, max_total_bytes=24)
        self.addCleanup(pool.close)
        for index in range(120):
            camera_id = f"cam-{index % 15}"
            payload = bytes([index % 256]) * (1 + index % 6)
            self.assertIsNotNone(pool.publish(camera_id, payload))
            stats = pool.stats()
            self.assertLessEqual(stats.allocated_slots, 3)
            self.assertLessEqual(stats.active_slots, 3)
            self.assertLessEqual(stats.live_bytes, 24)
            self.assertLessEqual(stats.peak_live_bytes, 24)
            self.assertLessEqual(stats.peak_active_slots, 3)

        stats = pool.stats()
        self.assertEqual(stats.frames_published, 120)
        self.assertGreater(stats.slots_reused, 0)
        self.assertGreater(stats.frames_evicted, 0)
        pool.close()
        closed = pool.stats()
        self.assertEqual(closed.active_slots, 0)
        self.assertEqual(closed.live_bytes, 0)
        self.assertEqual(closed.free_slots, closed.allocated_slots)
        with self.assertRaises(FramePoolClosedError):
            pool.publish("cam-a", b"x")
        with self.assertRaises(FramePoolClosedError):
            pool.subscribe("cam-a", "late")

    def test_concurrent_producers_and_consumers(self) -> None:
        pool = FramePool(max_slots=4, max_total_bytes=512)
        consumers = {
            ("cam-a", "a1"): pool.subscribe("cam-a", "a1", max_pending=4),
            ("cam-a", "a2"): pool.subscribe("cam-a", "a2", max_pending=4),
            ("cam-b", "b1"): pool.subscribe("cam-b", "b1", max_pending=4),
            ("cam-b", "b2"): pool.subscribe("cam-b", "b2", max_pending=4),
        }
        received: dict[tuple[str, str], list[int]] = {key: [] for key in consumers}
        errors: list[BaseException] = []
        barrier = threading.Barrier(6)

        def produce(camera_id: str, prefix: bytes) -> None:
            try:
                barrier.wait(timeout=2)
                for index in range(120):
                    payload = prefix + str(index).zfill(4).encode()
                    pool.publish(camera_id, payload)
                    if index % 8 == 0:
                        time.sleep(0.0005)
            except BaseException as err:
                errors.append(err)

        def consume(key: tuple[str, str]) -> None:
            consumer = consumers[key]
            last_sequence = 0
            try:
                barrier.wait(timeout=2)
                while True:
                    lease = consumer.acquire(timeout=0.05)
                    if lease is None:
                        if pool.closed:
                            return
                        if consumer.closed:
                            return
                        continue
                    try:
                        self.assertEqual(lease.camera_id, key[0])
                        self.assertGreater(lease.sequence, last_sequence)
                        self.assertTrue(lease.payload.startswith(key[0][-1].encode()))
                        last_sequence = lease.sequence
                        received[key].append(lease.sequence)
                    finally:
                        lease.release()
            except BaseException as err:
                errors.append(err)

        threads = [
            threading.Thread(target=produce, args=("cam-a", b"a-")),
            threading.Thread(target=produce, args=("cam-b", b"b-")),
        ]
        threads.extend(
            threading.Thread(target=consume, args=(key,)) for key in consumers
        )
        for thread in threads:
            thread.start()

        deadline = time.monotonic() + 5
        for thread in threads[:2]:
            thread.join(timeout=5)
        self.assertLess(time.monotonic(), deadline)
        pool.close()
        for thread in threads[2:]:
            thread.join(timeout=5)
        for thread in threads:
            self.assertFalse(thread.is_alive())

        self.assertEqual(errors, [])
        for key, sequences in received.items():
            with self.subTest(consumer=key):
                self.assertGreater(len(sequences), 0)
                self.assertEqual(sequences, sorted(sequences))
        stats = pool.stats()
        self.assertLessEqual(stats.peak_active_slots, 4)
        self.assertLessEqual(stats.peak_live_bytes, 512)
        self.assertEqual(stats.active_slots, 0)
        self.assertEqual(stats.live_bytes, 0)
        for consumer in consumers.values():
            self.assertTrue(consumer.closed)
            self.assertIsNone(consumer.acquire(timeout=0.01))
            self.assertIsNone(consumer.poll())

    def test_latest_lease_and_closed_consumer_semantics(self) -> None:
        pool = FramePool(max_slots=2)
        consumer = pool.subscribe("cam-a", "c1", max_pending=2)
        self.assertIsNone(pool.latest("cam-a"))
        pool.publish("cam-a", b"one")
        lease = pool.latest("cam-a")
        self.assertIsNotNone(lease)
        assert lease is not None
        lease_data: FrameLease = lease
        self.assertEqual(lease_data.payload, b"one")
        lease_data.release()
        self.assertTrue(lease_data.released)
        with self.assertRaises(FrameLeaseReleasedError):
            _ = lease_data.payload
        lease_data.release()

        consumer.close()
        self.assertTrue(consumer.closed)
        with self.assertRaises(ValueError):
            consumer.acquire(timeout=-1)
        pool.close()
        self.assertTrue(pool.closed)
        with self.assertRaises(FramePoolClosedError):
            pool.subscribe("cam-b", "c2")


if __name__ == "__main__":
    unittest.main()
