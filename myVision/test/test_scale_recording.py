"""Tests for the decoupled recording writer and persistent segment index."""

from __future__ import annotations

import math
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path

from myVision.scale.recording import (
    DuplicateSegmentError,
    InvalidRecordingError,
    LocalFileRecordingSink,
    LocalSegmentIndex,
    RecordingClosedError,
    RecordingError,
    RecordingIndexError,
    RecordingSegment,
    RecordingSegmentState,
    RecordingWriter,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_segment(**overrides: object) -> RecordingSegment:
    values: dict[str, object] = {
        "segment_id": "node:cam:main:1:000001",
        "camera_id": "cam",
        "stream_type": "main",
        "owner_node_id": "node",
        "epoch": 1,
        "sequence": 1,
        "path": "node/cam/main/seg.mp4",
        "state": RecordingSegmentState.ACTIVE,
        "start_time": 100.0,
        "end_time": 101.0,
        "duration": 1.0,
        "size_bytes": 10,
        "frame_count": 1,
        "first_frame_id": 1,
        "last_frame_id": 1,
        "created_at": 1000.0,
        "updated_at": 1000.0,
    }
    values.update(overrides)
    return RecordingSegment(**values)  # type: ignore[arg-type]


def part_path(root: Path, segment: RecordingSegment) -> Path:
    final = root / segment.path
    return final.with_name(final.name + ".part")


class TestRecordingWriter(unittest.TestCase):
    def test_continuous_recording_rotates_seals_and_persists_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index_path = root / "custom-index.sqlite3"
            clock = FakeClock(1000.0)
            with RecordingWriter(
                "node-a",
                1,
                root,
                segment_seconds=5.0,
                index_path=index_path,
                clock=clock,
            ) as writer:
                first = writer.append_chunk(
                    "cam-a",
                    b"0123",
                    timestamp=100.0,
                    duration=1.0,
                    frame_id=10,
                )
                self.assertEqual(first.sequence, 1)
                self.assertEqual(first.owner_node_id, "node-a")
                self.assertEqual(first.epoch, 1)
                self.assertEqual(first.state, RecordingSegmentState.ACTIVE)
                self.assertEqual(first.start_time, 100.0)
                self.assertEqual(first.end_time, 101.0)
                self.assertEqual(first.duration, 1.0)
                self.assertEqual(first.size_bytes, 4)
                self.assertEqual(first.frame_count, 1)
                self.assertEqual(first.first_frame_id, 10)
                self.assertEqual(first.last_frame_id, 10)
                self.assertEqual(
                    first.path,
                    "node-a/cam-a/main/0000000100000-1-000001.mp4",
                )

                clock.now = 1005.0
                second = writer.append_chunk(
                    "cam-a",
                    b"0123",
                    timestamp=101.0,
                    duration=1.0,
                    frame_id=11,
                )
                self.assertEqual(second.segment_id, first.segment_id)
                self.assertEqual(second.end_time, 102.0)
                self.assertEqual(second.duration, 2.0)
                self.assertEqual(second.size_bytes, 8)
                self.assertEqual(second.frame_count, 2)
                self.assertEqual(second.first_frame_id, 10)
                self.assertEqual(second.last_frame_id, 11)
                self.assertEqual(second.updated_at, 1005.0)
                self.assertEqual(part_path(root, second).read_bytes(), b"01230123")

                sub = writer.append_chunk(
                    "cam-a",
                    b"sub",
                    timestamp=102.0,
                    duration=1.0,
                    frame_id=1,
                    stream_type="sub",
                )
                self.assertEqual(sub.sequence, 1)
                self.assertEqual(sub.stream_type, "sub")
                active_segments = writer.active_segments()
                self.assertEqual(len(active_segments), 2)
                self.assertEqual(
                    [(item.camera_id, item.stream_type) for item in active_segments],
                    [("cam-a", "main"), ("cam-a", "sub")],
                )

                clock.now = 1010.0
                third = writer.append_chunk(
                    "cam-a",
                    b"0123",
                    timestamp=105.0,
                    duration=1.0,
                    frame_id=12,
                )
                self.assertEqual(third.sequence, 2)
                self.assertEqual(third.start_time, 105.0)
                self.assertEqual(third.end_time, 106.0)
                self.assertEqual(third.frame_count, 1)
                self.assertEqual(third.first_frame_id, 12)
                self.assertNotEqual(third.path, second.path)

                first_sealed = writer.index.get(first.segment_id)
                self.assertIsNotNone(first_sealed)
                assert first_sealed is not None
                self.assertEqual(first_sealed.state, RecordingSegmentState.SEALED)
                self.assertEqual(first_sealed.end_time, 102.0)
                self.assertEqual(first_sealed.duration, 2.0)
                self.assertEqual(first_sealed.size_bytes, 8)
                final_first = root / first.path
                self.assertEqual(final_first.read_bytes(), b"01230123")
                self.assertFalse(part_path(root, first).exists())

                sealed_third = writer.seal_segment("cam-a", end_time=106.5)
                self.assertIsNotNone(sealed_third)
                assert sealed_third is not None
                self.assertEqual(sealed_third.state, RecordingSegmentState.SEALED)
                self.assertEqual(sealed_third.end_time, 106.5)
                self.assertEqual(sealed_third.duration, 1.5)
                self.assertEqual(sealed_third.size_bytes, 4)
                self.assertIsNone(writer.active_segment("cam-a"))
                self.assertIsNone(writer.seal_segment("cam-a"))

                sealed_sub = writer.seal_all()
                self.assertEqual(len(sealed_sub), 1)
                self.assertEqual(sealed_sub[0].segment_id, sub.segment_id)
                self.assertEqual(sealed_sub[0].state, RecordingSegmentState.SEALED)
                self.assertEqual((root / sub.path).read_bytes(), b"sub")
                self.assertEqual(writer.seal_all(), ())

            self.assertTrue(writer.closed)
            with LocalSegmentIndex(index_path) as index:
                segments = index.list_segments()
                self.assertEqual(len(segments), 3)
                self.assertEqual(
                    [item.state for item in segments],
                    [RecordingSegmentState.SEALED] * 3,
                )
                self.assertEqual(
                    [item.sequence for item in segments],
                    [1, 1, 2],
                )
                for segment in segments:
                    final = root / segment.path
                    self.assertTrue(final.exists())
                    self.assertEqual(segment.size_bytes, final.stat().st_size)
                    self.assertEqual(segment.owner_node_id, "node-a")
                    self.assertEqual(segment.epoch, 1)

                self.assertEqual(len(index.list_segments(camera_id="cam-a")), 3)
                self.assertEqual(
                    len(index.list_segments(camera_id="cam-a", stream_type="main")),
                    2,
                )
                self.assertEqual(
                    len(index.list_segments(stream_type="sub")),
                    1,
                )
                self.assertEqual(len(index.list_segments(owner_node_id="node-a")), 3)
                self.assertEqual(len(index.list_segments(epoch=1)), 3)
                self.assertEqual(index.list_segments(epoch=2), ())
                self.assertEqual(
                    index.list_segments(state=RecordingSegmentState.ACTIVE), ()
                )
                self.assertEqual(
                    len(index.list_segments(state=RecordingSegmentState.SEALED)), 3
                )

                overlap = index.list_segments(start_time=102.0, end_time=105.0)
                self.assertEqual(
                    [item.segment_id for item in overlap], [sub.segment_id]
                )
                bounded = index.list_segments(start_time=101.5, end_time=105.0)
                self.assertEqual(len(bounded), 2)
                self.assertEqual(
                    [item.stream_type for item in bounded],
                    ["main", "sub"],
                )
                self.assertEqual(
                    len(index.list_segments(start_time=100.0, end_time=100.5)),
                    1,
                )
                self.assertEqual(
                    [item.segment_id for item in index.list_segments(limit=2)],
                    [segments[0].segment_id, segments[1].segment_id],
                )
                self.assertEqual(index.next_sequence("cam-a", "main"), 3)
                self.assertEqual(index.next_sequence("cam-a", "sub"), 2)
                self.assertEqual(index.next_sequence("cam-b"), 1)
                self.assertEqual(
                    index.get(first_sealed.segment_id),
                    first_sealed,
                )
                self.assertIsNone(index.get("missing"))
                self.assertFalse(index.delete_segment("missing"))
                self.assertEqual(
                    index.active_segment("cam-a", "main"),
                    None,
                )

    def test_byte_and_time_boundary_rotation_and_input_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clock = FakeClock(500.0)
            with RecordingWriter(
                "node-b",
                2,
                root,
                segment_seconds=10.0,
                segment_bytes=6,
                clock=clock,
            ) as writer:
                first = writer.append_chunk(
                    "cam-a",
                    b"1234",
                    timestamp=0.0,
                    duration=0.5,
                    frame_id=1,
                )
                second = writer.append_chunk(
                    "cam-a",
                    b"5678",
                    timestamp=0.5,
                    duration=0.5,
                    frame_id=2,
                )
                self.assertEqual(first.sequence, 1)
                self.assertEqual(second.sequence, 2)
                self.assertEqual((root / first.path).read_bytes(), b"1234")
                self.assertEqual(part_path(root, second).read_bytes(), b"5678")

                third = writer.append_chunk(
                    "cam-a",
                    b"5555",
                    timestamp=10.4,
                    duration=0.2,
                    frame_id=3,
                )
                self.assertEqual(third.sequence, 3)
                self.assertEqual(third.start_time, 10.4)
                self.assertEqual(third.end_time, 10.6)
                self.assertAlmostEqual(third.duration, 0.2)
                sealed_second = writer.index.get(second.segment_id)
                self.assertIsNotNone(sealed_second)
                assert sealed_second is not None
                self.assertEqual(sealed_second.end_time, 1.0)

                fourth = writer.append_chunk(
                    "cam-a",
                    b"6666",
                    timestamp=10.6,
                    duration=0.5,
                    frame_id=4,
                )
                self.assertEqual(fourth.sequence, 4)
                self.assertEqual(fourth.start_time, 10.6)
                self.assertEqual(fourth.end_time, 11.1)
                sealed_third = writer.index.get(third.segment_id)
                self.assertIsNotNone(sealed_third)
                assert sealed_third is not None
                self.assertEqual(sealed_third.end_time, 10.6)
                self.assertAlmostEqual(sealed_third.duration, 0.2)
                self.assertEqual(sealed_third.size_bytes, 4)

                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-a",
                        b"late",
                        timestamp=11.0,
                        duration=0.5,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk("cam-a", b"")
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-a",
                        b"x",
                        timestamp=11.1,
                        duration=-0.1,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-a",
                        b"x",
                        timestamp=11.1,
                        duration=math.nan,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-a",
                        b"x",
                        timestamp=11.1,
                        duration=10.1,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-a",
                        b"1234567",
                        timestamp=11.1,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-a",
                        b"x",
                        timestamp=11.1,
                        frame_id=-1,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-a",
                        b"x",
                        timestamp=-0.1,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-a",
                        b"x",
                        timestamp=math.inf,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk("", b"x", timestamp=11.1)
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-a",
                        b"x",
                        timestamp=11.1,
                        stream_type=" ",
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.seal_segment("cam-a", end_time=11.0)
                with self.assertRaises(InvalidRecordingError):
                    writer.seal_segment("cam-a", end_time=math.nan)
                with self.assertRaises(InvalidRecordingError):
                    writer.seal_all(end_time=11.0)
                self.assertEqual(
                    writer.active_segment("cam-a").segment_id,
                    fourth.segment_id,
                )
                sealed_fourth = writer.seal_segment("cam-a", end_time=11.2)
                self.assertIsNotNone(sealed_fourth)
                assert sealed_fourth is not None
                self.assertEqual(sealed_fourth.end_time, 11.2)
                self.assertAlmostEqual(sealed_fourth.duration, 0.6)

    def test_epoch_change_seals_old_owner_and_fences_new_epoch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index_path = root / "segment-index.sqlite3"
            clock = FakeClock(1000.0)
            with RecordingWriter(
                "node-a",
                3,
                root,
                segment_seconds=5.0,
                index_path=index_path,
                clock=clock,
            ) as writer:
                first = writer.append_chunk(
                    "cam-a",
                    b"first",
                    timestamp=10.0,
                    duration=1.0,
                    frame_id=1,
                )
                second = writer.append_chunk(
                    "cam-b",
                    b"second",
                    timestamp=11.0,
                    duration=1.0,
                    frame_id=2,
                )
                with self.assertRaises(InvalidRecordingError):
                    writer.change_epoch(3)
                with self.assertRaises(InvalidRecordingError):
                    writer.change_epoch(2)
                with self.assertRaises(InvalidRecordingError):
                    writer.change_epoch(True)
                with self.assertRaises(InvalidRecordingError):
                    writer.change_epoch(4, owner_node_id="")

                sealed = writer.change_epoch(4, owner_node_id="node-b")
                self.assertEqual(len(sealed), 2)
                self.assertEqual(
                    [item.camera_id for item in sealed],
                    ["cam-a", "cam-b"],
                )
                for segment in sealed:
                    self.assertEqual(segment.state, RecordingSegmentState.SEALED)
                    self.assertEqual(segment.owner_node_id, "node-a")
                    self.assertEqual(segment.epoch, 3)
                    self.assertTrue((root / segment.path).exists())
                self.assertEqual(writer.node_id, "node-b")
                self.assertEqual(writer.epoch, 4)
                self.assertEqual(writer.active_segments(), ())

                third = writer.append_chunk(
                    "cam-a",
                    b"third",
                    timestamp=20.0,
                    duration=1.0,
                    frame_id=3,
                )
                fourth = writer.append_chunk(
                    "cam-b",
                    b"fourth",
                    timestamp=20.0,
                    duration=1.0,
                    frame_id=4,
                )
                self.assertEqual(third.sequence, 2)
                self.assertEqual(fourth.sequence, 2)
                self.assertEqual(third.owner_node_id, "node-b")
                self.assertEqual(third.epoch, 4)
                self.assertTrue(third.path.startswith("node-b/cam-a/main/"))
                self.assertTrue(third.segment_id.startswith("node-b:cam-a:main:4:"))
                self.assertEqual(fourth.owner_node_id, "node-b")
                self.assertEqual(fourth.epoch, 4)

            with LocalSegmentIndex(index_path) as index:
                rows = index.list_segments()
                self.assertEqual(len(rows), 4)
                old_rows = index.list_segments(owner_node_id="node-a", epoch=3)
                new_rows = index.list_segments(owner_node_id="node-b", epoch=4)
                self.assertEqual(len(old_rows), 2)
                self.assertEqual(len(new_rows), 2)
                self.assertTrue(
                    all(row.state is RecordingSegmentState.SEALED for row in rows)
                )
                self.assertEqual(
                    [row.sequence for row in index.list_segments(camera_id="cam-a")],
                    [1, 2],
                )
                self.assertEqual(
                    [row.sequence for row in index.list_segments(camera_id="cam-b")],
                    [1, 2],
                )
                self.assertTrue(
                    first.segment_id != third.segment_id
                    and second.segment_id != fourth.segment_id
                )

    def test_clean_restart_keeps_sequence_and_empty_orphan_is_discarded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clock = FakeClock(1000.0)
            with RecordingWriter(
                "node-r",
                1,
                root,
                segment_seconds=5.0,
                clock=clock,
            ) as writer:
                first = writer.append_chunk(
                    "cam-r",
                    b"one",
                    timestamp=50.0,
                    duration=1.0,
                    frame_id=1,
                )
                self.assertEqual(first.sequence, 1)

            self.assertTrue((root / first.path).exists())
            with RecordingWriter(
                "node-r",
                1,
                root,
                segment_seconds=5.0,
                clock=clock,
            ) as reopened:
                self.assertEqual(reopened.recovered_segments, ())
                self.assertIsNone(reopened.active_segment("cam-r"))
                second = reopened.append_chunk(
                    "cam-r",
                    b"two",
                    timestamp=60.0,
                    duration=1.0,
                    frame_id=2,
                )
                self.assertEqual(second.sequence, 2)
                self.assertEqual(
                    second.path,
                    "node-r/cam-r/main/0000000060000-1-000002.mp4",
                )

            with LocalSegmentIndex(root / "segment-index.sqlite3") as index:
                rows = index.list_segments(camera_id="cam-r")
                self.assertEqual([row.sequence for row in rows], [1, 2])
                self.assertTrue(
                    all(row.state is RecordingSegmentState.SEALED for row in rows)
                )
                self.assertEqual((root / rows[0].path).read_bytes(), b"one")
                self.assertEqual((root / rows[1].path).read_bytes(), b"two")

            orphan_root = root / "orphan"
            orphan_root.mkdir()
            orphan_index = orphan_root / "segment-index.sqlite3"
            orphan = make_segment(
                segment_id="node-o:cam-o:main:1:000001",
                camera_id="cam-o",
                owner_node_id="node-o",
                sequence=1,
                path="node-o/cam-o/main/0000000000500-1-000001.mp4",
                start_time=500.0,
                end_time=500.0,
                duration=0.0,
                size_bytes=0,
                frame_count=0,
                first_frame_id=None,
                last_frame_id=None,
            )
            with LocalSegmentIndex(orphan_index) as index:
                index.insert_active(orphan)
                self.assertEqual(
                    index.active_segment("cam-o").segment_id,
                    orphan.segment_id,
                )
            with RecordingWriter(
                "node-o",
                1,
                orphan_root,
                index_path=orphan_index,
                clock=clock,
            ) as recovered:
                self.assertEqual(recovered.recovered_segments, ())
                self.assertEqual(recovered.active_segments(), ())
                self.assertIsNone(recovered.index.get(orphan.segment_id))
            self.assertFalse((orphan_root / orphan.path).exists())
            self.assertFalse((orphan_root / (orphan.path + ".part")).exists())

    def test_crash_recovery_seals_partial_segment_and_continues_sequence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = (
                "import os\n"
                "from myVision.scale.recording import RecordingWriter\n"
                f"writer = RecordingWriter('node-crash', 2, {str(root)!r}, segment_seconds=10.0)\n"
                "writer.append_chunk('cam-x', b'crash-data', timestamp=100.0, "
                "duration=1.0, frame_id=7)\n"
                "os._exit(0)\n"
            )
            env = os.environ.copy()
            env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

            index_path = root / "segment-index.sqlite3"
            with LocalSegmentIndex(index_path) as index:
                active = index.active_segment("cam-x")
                self.assertIsNotNone(active)
                assert active is not None
                self.assertEqual(active.state, RecordingSegmentState.ACTIVE)
                self.assertEqual(active.owner_node_id, "node-crash")
                self.assertEqual(active.epoch, 2)
                self.assertEqual(active.sequence, 1)
                self.assertEqual(active.size_bytes, len(b"crash-data"))
                self.assertEqual(active.frame_count, 1)
                self.assertEqual(active.first_frame_id, 7)
                self.assertEqual(active.last_frame_id, 7)
                self.assertEqual(active.end_time, 101.0)
                active_id = active.segment_id
                active_path = active.path

            final_path = root / active_path
            self.assertFalse(final_path.exists())
            partial = final_path.with_name(final_path.name + ".part")
            self.assertTrue(partial.exists())
            self.assertEqual(partial.read_bytes(), b"crash-data")

            with RecordingWriter(
                "node-crash",
                2,
                root,
                segment_seconds=10.0,
            ) as reopened:
                self.assertEqual(len(reopened.recovered_segments), 1)
                recovered = reopened.recovered_segments[0]
                self.assertEqual(recovered.segment_id, active_id)
                self.assertEqual(recovered.state, RecordingSegmentState.SEALED)
                self.assertEqual(recovered.owner_node_id, "node-crash")
                self.assertEqual(recovered.epoch, 2)
                self.assertEqual(recovered.end_time, 101.0)
                self.assertEqual(recovered.duration, 1.0)
                self.assertEqual(recovered.size_bytes, len(b"crash-data"))
                self.assertEqual(recovered.frame_count, 1)
                self.assertTrue(final_path.exists())
                self.assertEqual(final_path.read_bytes(), b"crash-data")
                self.assertFalse(partial.exists())
                indexed = reopened.index.get(active_id)
                self.assertEqual(indexed, recovered)
                self.assertIsNone(reopened.active_segment("cam-x"))

                new_segment = reopened.append_chunk(
                    "cam-x",
                    b"new-data",
                    timestamp=101.0,
                    duration=1.0,
                    frame_id=8,
                )
                self.assertEqual(new_segment.sequence, 2)
                self.assertEqual(new_segment.epoch, 2)
                self.assertNotEqual(new_segment.segment_id, active_id)

            with LocalSegmentIndex(index_path) as index:
                rows = index.list_segments(camera_id="cam-x")
                self.assertEqual([row.sequence for row in rows], [1, 2])
                self.assertTrue(
                    all(row.state is RecordingSegmentState.SEALED for row in rows)
                )
                self.assertEqual((root / rows[0].path).read_bytes(), b"crash-data")
                self.assertEqual((root / rows[1].path).read_bytes(), b"new-data")

    def test_concurrent_cameras_keep_sequences_and_files_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clock = FakeClock(2000.0)
            writer = RecordingWriter(
                "node-concurrent",
                1,
                root,
                segment_seconds=0.3,
                clock=clock,
            )
            try:
                cameras = [f"cam-{index}" for index in range(6)]
                barrier = threading.Barrier(len(cameras))
                errors: list[BaseException] = []

                def record(camera_id: str) -> None:
                    try:
                        barrier.wait(timeout=3)
                        for index, timestamp in enumerate((10.0, 10.2, 10.4)):
                            writer.append_chunk(
                                camera_id,
                                f"{camera_id}:{index}".encode(),
                                timestamp=timestamp,
                                duration=0.1,
                                frame_id=index,
                            )
                    except BaseException as err:
                        errors.append(err)

                threads = [
                    threading.Thread(target=record, args=(camera_id,))
                    for camera_id in cameras
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=5)
                for thread in threads:
                    self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])

                active = writer.active_segments()
                self.assertEqual(len(active), len(cameras))
                self.assertTrue(
                    all(
                        segment.sequence == 2
                        and segment.state is RecordingSegmentState.ACTIVE
                        for segment in active
                    )
                )
                sealed_active = writer.seal_all()
                self.assertEqual(len(sealed_active), len(cameras))
            finally:
                writer.close()

            with LocalSegmentIndex(root / "segment-index.sqlite3") as index:
                all_rows = index.list_segments()
                self.assertEqual(len(all_rows), len(cameras) * 2)
                for camera_id in cameras:
                    rows = index.list_segments(camera_id=camera_id)
                    self.assertEqual([row.sequence for row in rows], [1, 2])
                    self.assertTrue(
                        all(row.state is RecordingSegmentState.SEALED for row in rows)
                    )
                    first_bytes = (root / rows[0].path).read_bytes()
                    second_bytes = (root / rows[1].path).read_bytes()
                    self.assertEqual(
                        first_bytes,
                        f"{camera_id}:0{camera_id}:1".encode(),
                    )
                    self.assertEqual(second_bytes, f"{camera_id}:2".encode())
                    self.assertEqual(rows[0].frame_count, 2)
                    self.assertEqual(rows[1].frame_count, 1)

    def test_validation_errors_closed_handles_and_sink_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clock = FakeClock(1000.0)
            with self.assertRaises(InvalidRecordingError):
                RecordingWriter("", 0, root)
            with self.assertRaises(InvalidRecordingError):
                RecordingWriter("   ", 0, root)
            with self.assertRaises(InvalidRecordingError):
                RecordingWriter("node", -1, root)
            with self.assertRaises(InvalidRecordingError):
                RecordingWriter("node", True, root)  # type: ignore[arg-type]
            with self.assertRaises(InvalidRecordingError):
                RecordingWriter("node", 0, root, segment_seconds=0)
            with self.assertRaises(InvalidRecordingError):
                RecordingWriter("node", 0, root, segment_seconds=math.nan)
            with self.assertRaises(InvalidRecordingError):
                RecordingWriter("node", 0, root, segment_seconds=math.inf)
            with self.assertRaises(InvalidRecordingError):
                RecordingWriter("node", 0, root, segment_bytes=0)
            with self.assertRaises(InvalidRecordingError):
                RecordingWriter(
                    "node",
                    0,
                    root,
                    segment_bytes=True,  # type: ignore[arg-type]
                )
            with self.assertRaises(InvalidRecordingError):
                RecordingWriter(
                    "node",
                    0,
                    root,
                    clock="not-callable",  # type: ignore[arg-type]
                )

            with RecordingWriter(
                "node-v",
                1,
                root,
                segment_seconds=5.0,
                segment_bytes=10,
                clock=clock,
            ) as writer:
                segment = writer.append_chunk(
                    "cam-v",
                    b"abc",
                    timestamp=10.0,
                    duration=1.0,
                    frame_id=1,
                )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk("cam-v", b"")
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-v",
                        b"x",
                        timestamp=11.0,
                        duration=-1.0,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-v",
                        b"x",
                        timestamp=11.0,
                        duration=math.inf,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-v",
                        b"x",
                        timestamp=11.0,
                        duration=6.0,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-v",
                        b"12345678901",
                        timestamp=11.0,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-v",
                        b"x",
                        timestamp=11.0,
                        frame_id=-1,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-v",
                        b"x",
                        timestamp=10.5,
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.append_chunk(
                        "cam-v",
                        b"x",
                        timestamp=11.0,
                        stream_type=" ",
                    )
                with self.assertRaises(InvalidRecordingError):
                    writer.seal_segment("cam-v", end_time=10.5)
                with self.assertRaises(InvalidRecordingError):
                    writer.seal_segment("cam-v", end_time=math.nan)
                with self.assertRaises(InvalidRecordingError):
                    writer.seal_all(end_time=10.5)
                with self.assertRaises(InvalidRecordingError):
                    writer.change_epoch(1)
                with self.assertRaises(InvalidRecordingError):
                    writer.change_epoch(2, owner_node_id="")
                self.assertEqual(
                    writer.active_segment("cam-v").segment_id,
                    segment.segment_id,
                )

            self.assertTrue(writer.closed)
            with self.assertRaises(RecordingClosedError):
                writer.append_chunk("cam-v", b"x", timestamp=12.0)
            with self.assertRaises(RecordingClosedError):
                writer.seal_segment("cam-v")
            with self.assertRaises(RecordingClosedError):
                writer.seal_all()
            with self.assertRaises(RecordingClosedError):
                writer.change_epoch(2)
            writer.close()
            with self.assertRaises(RecordingIndexError):
                writer.index.list_segments()
            with self.assertRaises(RecordingIndexError):
                writer.index.next_sequence("cam-v")

            sink = LocalFileRecordingSink(root / "sink-test")
            self.addCleanup(sink.close)
            traversal = make_segment(
                segment_id="traversal",
                path="../outside.mp4",
            )
            with self.assertRaises(InvalidRecordingError):
                sink.open_segment(traversal)
            self.assertFalse((root / "outside.mp4").exists())

            valid = make_segment(
                segment_id="sink:valid",
                owner_node_id="owner",
                path="owner/cam/main/valid.mp4",
                size_bytes=3,
            )
            sink.open_segment(valid)
            with self.assertRaises(InvalidRecordingError):
                sink.open_segment(valid)
            sink.write_chunk(valid, b"abc")
            self.assertEqual(sink.seal_segment(valid), 3)
            final = root / "sink-test" / valid.path
            self.assertEqual(final.read_bytes(), b"abc")
            self.assertFalse(part_path(root / "sink-test", valid).exists())
            with self.assertRaises(RecordingError):
                sink.write_chunk(valid, b"x")
            sink.remove_segment(valid)
            with self.assertRaises(RecordingError):
                sink.seal_segment(valid)
            sink.close()
            sink.close()
            with self.assertRaises(RecordingClosedError):
                sink.open_segment(valid)
            with self.assertRaises(RecordingClosedError):
                sink.write_chunk(valid, b"x")
            with self.assertRaises(RecordingClosedError):
                sink.recover_segment(valid)
            with self.assertRaises(RecordingClosedError):
                sink.remove_segment(valid)

    def test_segment_index_conflicts_and_metadata_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index_path = root / "index.sqlite3"
            with LocalSegmentIndex(index_path) as index:
                segment = make_segment()
                index.insert_active(segment)
                self.assertEqual(index.get(segment.segment_id), segment)

                with self.assertRaises(DuplicateSegmentError):
                    index.insert_active(segment)
                conflict = make_segment(
                    segment_id="other",
                    path="node/cam/main/other.mp4",
                )
                with self.assertRaises(DuplicateSegmentError):
                    index.insert_active(conflict)

                updated = replace(
                    segment,
                    end_time=102.0,
                    duration=2.0,
                    size_bytes=5,
                    frame_count=1,
                    first_frame_id=4,
                    last_frame_id=4,
                    updated_at=1001.0,
                )
                index.update_active(updated)
                self.assertEqual(index.get(segment.segment_id), updated)
                sealed = replace(
                    updated,
                    state=RecordingSegmentState.SEALED,
                    end_time=103.0,
                    duration=3.0,
                    updated_at=1002.0,
                )
                index.seal_segment(sealed)
                self.assertEqual(index.get(segment.segment_id), sealed)

                missing = make_segment(
                    segment_id="missing",
                    path="node/cam/main/missing.mp4",
                )
                with self.assertRaises(RecordingIndexError):
                    index.update_active(missing)
                with self.assertRaises(RecordingIndexError):
                    index.seal_segment(
                        replace(missing, state=RecordingSegmentState.SEALED)
                    )
                with self.assertRaises(InvalidRecordingError):
                    index.insert_active(
                        replace(segment, state=RecordingSegmentState.SEALED)
                    )
                with self.assertRaises(InvalidRecordingError):
                    index.update_active(sealed)
                with self.assertRaises(InvalidRecordingError):
                    index.seal_segment(updated)

                with self.assertRaises(InvalidRecordingError):
                    index.list_segments(limit=0)
                with self.assertRaises(InvalidRecordingError):
                    index.list_segments(start_time=math.nan)
                with self.assertRaises(InvalidRecordingError):
                    index.list_segments(end_time=math.inf)
                with self.assertRaises(InvalidRecordingError):
                    index.list_segments(start_time=10.0, end_time=5.0)

                with self.assertRaises(InvalidRecordingError):
                    make_segment(sequence=0)
                with self.assertRaises(InvalidRecordingError):
                    make_segment(
                        start_time=10.0,
                        end_time=5.0,
                        duration=0.0,
                    )
                with self.assertRaises(InvalidRecordingError):
                    make_segment(size_bytes=-1)
                with self.assertRaises(InvalidRecordingError):
                    make_segment(epoch=-1)
                with self.assertRaises(InvalidRecordingError):
                    make_segment(start_time=math.nan)
                with self.assertRaises(InvalidRecordingError):
                    make_segment(segment_id="")

                self.assertTrue(index.delete_segment(segment.segment_id))
                self.assertFalse(index.delete_segment(segment.segment_id))
                self.assertIsNone(index.get(segment.segment_id))
                index.insert_active(conflict)
                self.assertEqual(
                    index.active_segment(conflict.camera_id, conflict.stream_type),
                    conflict,
                )
            with self.assertRaises(RecordingIndexError):
                index.get(segment.segment_id)

    def test_reset_all_segments_removes_active_sealed_and_leftovers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "recordings"
            clock = FakeClock(1000.0)
            with RecordingWriter(
                "node-a",
                1,
                root,
                segment_seconds=1.0,
                clock=clock,
            ) as writer:
                first = writer.append_chunk(
                    "cam-a",
                    b"abc",
                    timestamp=100.0,
                    duration=0.5,
                    frame_id=1,
                )
                clock.now = 1001.0
                second = writer.append_chunk(
                    "cam-a",
                    b"defg",
                    timestamp=101.0,
                    duration=0.5,
                    frame_id=2,
                )
                self.assertNotEqual(first.segment_id, second.segment_id)
                sealed_first = writer.index.get(first.segment_id)
                self.assertIsNotNone(sealed_first)
                assert sealed_first is not None
                self.assertEqual(sealed_first.state, RecordingSegmentState.SEALED)
                self.assertEqual(second.state, RecordingSegmentState.ACTIVE)

                leftover_dir = root / "node-a" / "cam-a" / "main"
                leftover_part = leftover_dir / "leftover.mp4.part"
                leftover_part.write_bytes(b"12345")
                orphan = leftover_dir / "orphan.mp4"
                orphan.write_bytes(b"123456")

                result = writer.reset_all_segments()
                self.assertEqual(result.files_deleted, 4)
                self.assertEqual(result.records_deleted, 2)
                self.assertEqual(result.bytes_reclaimed, 3 + 4 + 5 + 6)
                self.assertEqual(result.skipped, 0)
                self.assertIsNone(result.error)
                self.assertTrue(root.exists())
                self.assertTrue(writer.index.path.exists())
                self.assertEqual(writer.index.list_segments(), ())
                self.assertEqual(writer.active_segments(), ())
                self.assertFalse((root / first.path).exists())
                self.assertFalse((root / second.path).exists())
                self.assertFalse(leftover_part.exists())
                self.assertFalse(orphan.exists())

                clock.now = 1010.0
                replacement = writer.append_chunk(
                    "cam-a",
                    b"xyz",
                    timestamp=102.0,
                    duration=0.5,
                    frame_id=3,
                )
                self.assertEqual(
                    replacement.state,
                    RecordingSegmentState.ACTIVE,
                )
                self.assertEqual(
                    writer.active_segments(),
                    (replacement,),
                )
                self.assertEqual(
                    len(writer.index.list_segments()),
                    1,
                )


if __name__ == "__main__":
    unittest.main()
