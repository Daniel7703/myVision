"""Tests for edge capture, detector, semantic, recording, and runtime wiring."""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

from myVision.scale.detector_pool import DetectorDevice, DeviceKind
from myVision.scale.edge_agent import EdgeAgent
from myVision.scale.edge_capabilities import (
    build_edge_registration,
    detect_edge_capabilities,
    merge_edge_capabilities,
)
from myVision.scale.edge_capture import (
    EdgeCaptureManager,
    FfmpegFrameProcess,
    FfmpegSegmentProcess,
    StreamingJpegParser,
    _ffmpeg_binary,
    build_frame_command,
    build_record_command,
    derive_segment_times,
)
from myVision.scale.edge_detector import EdgeDetectorPool, build_edge_detector_pool
from myVision.scale.edge_semantic import (
    EdgeSemanticRuntime,
    build_edge_semantic_runtime,
)
from myVision.scale.entrypoints import EdgeAgentRuntime
from myVision.scale.local_media import InvalidLocalMediaError, LocalMediaServer
from myVision.scale.local_state import LocalStateStore
from myVision.scale.node_registry import NodeCapabilities
from myVision.scale.recording import (
    RecordingError,
    RecordingSegmentState,
    RecordingWriter,
)
from myVision.scale.vector import ModelVersion
from myVision.scale.vector_domains import FaceIdentityDirectory
from myVision.test.test_scale_edge_agent import (
    _Clock,
    _desired_state,
    _person_detector,
)
from myVision.test.test_scale_entrypoints import _build_config


def _jpeg(width: int = 64, height: int = 32) -> bytes:
    image = np.zeros((height, width, 3), dtype=np.uint8)
    image[:, :] = (10, 120, 200)
    ok, encoded = cv2.imencode(".jpg", image)
    if not ok:
        raise RuntimeError("failed to encode test JPEG")
    return encoded.tobytes()


def _camera_capture_config() -> dict[str, object]:
    return {
        "detect": {"enabled": True, "fps": 5, "width": 640, "height": 360},
        "record": {"enabled": True},
        "ffmpeg": {
            "path": "/usr/bin/ffmpeg",
            "global_args": ["-hide_banner"],
            "input_args": ["-rtsp_transport", "tcp"],
            "hwaccel_args": "auto",
            "inputs": [
                {
                    "path": "rtsp://test-camera/stream",
                    "roles": ["detect", "record"],
                }
            ],
        },
    }


def _semantic_config(
    *, semantic_enabled: bool = False, face_enabled: bool = False
) -> SimpleNamespace:
    semantic_search = SimpleNamespace(
        enabled=semantic_enabled,
        reindex=False,
        model="jinav1",
        model_size="small",
        device="CPU",
        candidate_limit=500,
        fusion_version="v1",
        visual_weight=0.65,
        description_weight=0.35,
    )
    face_recognition = SimpleNamespace(
        enabled=face_enabled,
        model_size="small",
        unknown_score=0.8,
        detection_threshold=0.7,
        recognition_threshold=0.9,
        min_area=1,
        min_faces=1,
        save_attempts=200,
        blur_confidence_filter=True,
        device=None,
    )
    return SimpleNamespace(
        semantic_search=semantic_search,
        face_recognition=face_recognition,
        cameras={},
    )


class TestRecordingAdoption(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.addCleanup(self._temp.cleanup)

    def test_adopt_segment_file_moves_and_indexes_sealed_segment(self) -> None:
        clock = _Clock()
        writer = RecordingWriter(
            "node-a",
            1,
            self.root / "recordings",
            segment_seconds=5.0,
            index_path=self.root / "segments.sqlite3",
            clock=clock,
        )
        try:
            source = self.root / "ready.mp4"
            source.write_bytes(b"ready-mp4-bytes")
            segment = writer.adopt_segment_file(
                "front_door",
                source,
                start_time=10.0,
                end_time=12.0,
                frame_count=3,
                first_frame_id=1,
                last_frame_id=3,
            )
            self.assertIs(segment.state, RecordingSegmentState.SEALED)
            self.assertEqual(segment.segment_id, "node-a:front_door:main:1:000001")
            self.assertFalse(source.exists())
            adopted_path = writer.root_dir / segment.path
            self.assertTrue(adopted_path.exists())
            self.assertEqual(adopted_path.read_bytes(), b"ready-mp4-bytes")
            self.assertEqual(segment.size_bytes, len(b"ready-mp4-bytes"))
            stored = writer.index.get(segment.segment_id)
            self.assertEqual(stored.path, segment.path)
            self.assertIs(stored.state, RecordingSegmentState.SEALED)

            writer.append_chunk("front_door", b"active-frame", timestamp=13.0)
            second_source = self.root / "second.mp4"
            second_source.write_bytes(b"second")
            with self.assertRaises(RecordingError):
                writer.adopt_segment_file(
                    "front_door",
                    second_source,
                    start_time=14.0,
                    end_time=15.0,
                )
            self.assertTrue(second_source.exists())
            missing = self.root / "missing.mp4"
            writer.seal_all()
            with self.assertRaises(RecordingError):
                writer.adopt_segment_file(
                    "front_door",
                    missing,
                    start_time=16.0,
                    end_time=17.0,
                )
        finally:
            writer.close()


class TestLocalMediaPublicUrl(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.addCleanup(self._temp.cleanup)
        self.writer = RecordingWriter(
            "node-a",
            1,
            self.root / "recordings",
            segment_seconds=5.0,
            index_path=self.root / "segments.sqlite3",
            clock=_Clock(),
        )
        self.addCleanup(self.writer.close)

    def test_public_base_url_override_and_validation(self) -> None:
        server = LocalMediaServer(
            "node-a",
            segments=self.writer.index,
            recordings_root=self.writer.root_dir,
            host="127.0.0.1",
            port=0,
            public_base_url="https://edge.example.test/media/",
        )
        try:
            self.assertEqual(server.public_base_url, "https://edge.example.test/media")
            started_url = server.start()
            self.assertEqual(started_url, "https://edge.example.test/media")
            self.assertEqual(server.base_url, "https://edge.example.test/media")
        finally:
            server.stop()
        for value in ("", "ftp://edge.example.test", "https://edge.test?x=1"):
            with self.subTest(value=value):
                with self.assertRaises(InvalidLocalMediaError):
                    LocalMediaServer(
                        "node-a",
                        segments=self.writer.index,
                        recordings_root=self.writer.root_dir,
                        public_base_url=value,
                    )


class TestEdgeCapabilities(unittest.TestCase):
    def test_detection_merge_and_registration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = {
                "FRIGATE_EDGE_CAPABILITIES": "gpu,npu",
                "FRIGATE_EDGE_STREAM_CAPACITY": "3",
                "FRIGATE_EDGE_NETWORK_MBPS": "123.5",
            }
            detected = detect_edge_capabilities(
                None,
                root_dir=directory,
                environ=env,
                probe_hardware=False,
            )
            self.assertTrue(detected.gpu)
            self.assertTrue(detected.npu)
            self.assertEqual(detected.stream_capacity, 3)
            self.assertEqual(detected.network_mbps, 123.5)
            self.assertGreater(detected.cpu_cores, 0.0)
            self.assertGreater(detected.memory_bytes, 0)
            self.assertGreater(detected.disk_bytes, 0)
            self.assertIn("edge_agent", detected.features)

            merged = merge_edge_capabilities(
                NodeCapabilities(
                    gpu=False,
                    npu=False,
                    stream_capacity=1,
                    features=frozenset({"custom"}),
                ),
                detected,
            )
            self.assertTrue(merged.gpu)
            self.assertTrue(merged.npu)
            self.assertEqual(merged.stream_capacity, 3)
            self.assertIn("custom", merged.features)

            registration = build_edge_registration(
                "edge-a",
                "site-a",
                configured_capabilities=["gpu"],
                root_dir=directory,
                environ=env,
                probe_hardware=False,
            )
            self.assertEqual(registration.node_id, "edge-a")
            self.assertEqual(registration.site_id, "site-a")
            self.assertIn("gpu", registration.capabilities.labels())


class TestEdgeCapture(unittest.TestCase):
    def test_streaming_jpeg_parser(self) -> None:
        parser = StreamingJpegParser()
        first = b"\xff\xd8first\xff\xd9"
        second = b"\xff\xd8second\xff\xd9"
        self.assertEqual(parser.feed(b"noise" + first + b"noise"), [first])
        self.assertEqual(parser.feed(b"\xff\xd8par"), [])
        self.assertEqual(
            parser.feed(b"tial\xff\xd9" + second),
            [b"\xff\xd8partial\xff\xd9", second],
        )
        parser.reset()
        self.assertEqual(parser.feed(b"\xff\xd8partial"), [])
        self.assertEqual(parser.feed(b"\xff\xd9"), [b"\xff\xd8partial\xff\xd9"])

    def test_ffmpeg_binary_falls_back_when_configured_directory_lacks_binary(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch(
                "myVision.scale.edge_capture.shutil.which",
                return_value="/usr/bin/ffmpeg",
            ) as which:
                self.assertEqual(_ffmpeg_binary({"path": directory}), "/usr/bin/ffmpeg")
                which.assert_called_once_with("ffmpeg")

            candidate = Path(directory) / "ffmpeg"
            candidate.write_text("binary")
            self.assertEqual(_ffmpeg_binary({"path": directory}), str(candidate))

    def test_build_frame_and_record_commands(self) -> None:
        config = _camera_capture_config()
        frame_command = build_frame_command(config)
        self.assertEqual(frame_command[0], "/usr/bin/ffmpeg")
        self.assertIn("rtsp://test-camera/stream", frame_command)
        self.assertIn("-hide_banner", frame_command)
        self.assertIn("-rtsp_transport", frame_command)
        self.assertNotIn("auto", frame_command)
        self.assertEqual(frame_command[-1], "pipe:1")
        self.assertIn("image2pipe", frame_command)
        self.assertIn("mjpeg", frame_command)
        vf_index = frame_command.index("-vf")
        self.assertEqual(
            frame_command[vf_index + 1],
            "fps=5,scale=640:360:force_original_aspect_ratio=decrease",
        )

        record_command = build_record_command(
            config, "%STAGING_DIR%", segment_seconds=7.0
        )
        self.assertEqual(record_command[0], "/usr/bin/ffmpeg")
        self.assertEqual(record_command.count("-an"), 1)
        self.assertIn("-segment_format", record_command)
        self.assertIn("mp4", record_command)
        self.assertIn("-strftime", record_command)
        self.assertTrue(record_command[-1].startswith("%STAGING_DIR%/segment-"))
        segment_time_index = record_command.index("-segment_time")
        self.assertEqual(record_command[segment_time_index + 1], "7")

    def test_derive_segment_times_from_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "segment-20260102030405.mp4"
            path.write_bytes(b"x")
            start, end = derive_segment_times(path, 10.0, end_time=1767323065.0)
            self.assertGreater(start, 0.0)
            self.assertGreaterEqual(end, start)
            self.assertGreater(end - start, 0.0)

    def test_ffmpeg_frame_process_reads_jpeg_frames(self) -> None:
        frames: list[bytes] = []
        received = threading.Event()

        class _FakeStdout:
            def __init__(self) -> None:
                self._chunks = deque([b"\xff\xd8a\xff\xd9\xff\xd8b", b"\xff\xd9"])

            def read(self, _size: int) -> bytes:
                if self._chunks:
                    return self._chunks.popleft()
                return b""

            def close(self) -> None:
                return None

        class _FakeProcess:
            def __init__(self) -> None:
                self.stdout = _FakeStdout()
                self.returncode: int | None = None

            def poll(self) -> int | None:
                return self.returncode

            def terminate(self) -> None:
                self.returncode = -15

            def wait(self, timeout: float | None = None) -> int:
                return self.returncode if self.returncode is not None else 0

            def kill(self) -> None:
                self.returncode = -9

        fake = _FakeProcess()
        clock = iter([10.0, 11.0]).__next__

        def on_frame(data: bytes, timestamp: float) -> None:
            frames.append(data)
            if len(frames) == 2:
                received.set()

        with mock.patch(
            "myVision.scale.edge_capture.subprocess.Popen", return_value=fake
        ) as popen:
            process = FfmpegFrameProcess(
                ["ffmpeg", "-i", "test"], on_frame, clock=clock
            )
            process.start()
            self.assertTrue(received.wait(timeout=2.0))
            self.assertTrue(process.is_alive())
            process.stop()
        self.assertEqual(frames, [b"\xff\xd8a\xff\xd9", b"\xff\xd8b\xff\xd9"])
        popen.assert_called_once()
        args, kwargs = popen.call_args
        self.assertEqual(list(args[0]), ["ffmpeg", "-i", "test"])
        self.assertEqual(kwargs["stdout"], subprocess.PIPE)
        self.assertFalse(process.is_alive())

    def test_ffmpeg_segment_process_adopts_final_segment_on_stop(self) -> None:
        received: list[tuple[str, str, bytes, float, float]] = []
        with tempfile.TemporaryDirectory() as directory:
            staging_root = Path(directory) / "staging"

            class _FakeProcess:
                def __init__(self, command: list[str]) -> None:
                    output = command[-1]
                    timestamp = time.strftime("%Y%m%d%H%M%S", time.localtime())
                    output_path = Path(output.replace("%Y%m%d%H%M%S", timestamp))
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_bytes(b"fake-mp4")
                    self.returncode: int | None = None

                def poll(self) -> int | None:
                    return self.returncode

                def terminate(self) -> None:
                    self.returncode = -15

                def wait(self, timeout: float | None = None) -> int:
                    return self.returncode if self.returncode is not None else 0

                def kill(self) -> None:
                    self.returncode = -9

            def on_segment(camera_id: str, path: str, start: float, end: float) -> None:
                received.append(
                    (camera_id, Path(path).name, Path(path).read_bytes(), start, end)
                )

            command = [
                "ffmpeg",
                "out",
                "%STAGING_DIR%/segment-%Y%m%d%H%M%S.mp4",
            ]
            with mock.patch(
                "myVision.scale.edge_capture.subprocess.Popen",
                side_effect=lambda args, **_kwargs: _FakeProcess(args),
            ):
                process = FfmpegSegmentProcess(
                    command,
                    staging_root,
                    "front_door",
                    on_segment=on_segment,
                    segment_seconds=5.0,
                    poll_interval=0.02,
                )
                process.start()
                deadline = time.time() + 2.0
                while process._staging_dir is None and time.time() < deadline:
                    time.sleep(0.01)
                self.assertIsNotNone(process._staging_dir)
                process.stop()
            self.assertEqual(len(received), 1)
            camera_id, name, payload, start, end = received[0]
            self.assertEqual(camera_id, "front_door")
            self.assertTrue(name.startswith("segment-"))
            self.assertEqual(payload, b"fake-mp4")
            self.assertGreater(start, 0.0)
            self.assertGreaterEqual(end, start)
            self.assertEqual(list(staging_root.glob("*")), [])

    def test_capture_manager_starts_and_stops_without_streams(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = EdgeCaptureManager(
                "node-a",
                directory,
                on_frame=lambda *_args: None,
                on_segment=lambda *_args: None,
            )
            manager.add_camera(
                "front_door",
                {
                    "detect": {"enabled": False},
                    "record": {"enabled": False},
                },
            )
            status = manager.status()
            self.assertEqual(status["cameras"]["front_door"]["streams"], {})
            self.assertEqual(
                set(status["stats"]),
                {
                    "frames_received",
                    "frames_enqueued",
                    "frames_dropped",
                    "frames_processed",
                    "frame_errors",
                    "segments_received",
                    "segment_errors",
                },
            )
            manager.start()
            self.assertTrue(manager.status()["started"])
            manager.stop()
            self.assertFalse(manager.status()["started"])
            manager.close()

    def test_capture_manager_tracks_per_camera_frame_activity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            clock = _Clock(100.0)
            manager = EdgeCaptureManager(
                "node-a",
                directory,
                on_frame=lambda *_args: None,
                on_segment=lambda *_args: None,
                clock=clock,
            )
            try:
                for camera_id in ("front_door", "garage"):
                    manager.add_camera(
                        camera_id,
                        {
                            "detect": {"enabled": False},
                            "record": {"enabled": False},
                        },
                    )
                for offset in (0.0, 0.5, 1.0):
                    manager._enqueue_frame("front_door", b"frame", 100.0 + offset)
                clock.value = 101.0
                status = manager.status()
                front_door = status["cameras"]["front_door"]["stats"]
                self.assertEqual(front_door["frames_received"], 3)
                self.assertEqual(front_door["last_frame_at"], 101.0)
                self.assertAlmostEqual(front_door["fps"], 0.6)
                garage = status["cameras"]["garage"]["stats"]
                self.assertEqual(garage["frames_received"], 0)
                self.assertEqual(garage["fps"], 0.0)
                self.assertEqual(status["stats"]["frames_received"], 3)
                self.assertEqual(
                    set(status["stats"]),
                    {
                        "frames_received",
                        "frames_enqueued",
                        "frames_dropped",
                        "frames_processed",
                        "frame_errors",
                        "segments_received",
                        "segment_errors",
                    },
                )
                clock.value = 110.0
                status = manager.status()
                front_door = status["cameras"]["front_door"]["stats"]
                self.assertEqual(front_door["fps"], 0.0)
                self.assertEqual(front_door["last_frame_at"], 101.0)
            finally:
                manager.close()

    def test_capture_manager_records_camera_config_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = EdgeCaptureManager(
                "node-a",
                directory,
                on_frame=lambda *_args: None,
                on_segment=lambda *_args: None,
            )
            try:
                manager.add_camera("front_door", {"ffmpeg": {"inputs": []}})
                status = manager.status()
                self.assertIsNotNone(status["cameras"]["front_door"]["error"])
            finally:
                manager.close()


class TestEdgeDetector(unittest.TestCase):
    def test_detector_pool_preprocesses_and_maps_boxes(self) -> None:
        calls: list[tuple[tuple[int, ...], float]] = []

        class _FakeDetector:
            def detect(self, tensor: np.ndarray, threshold: float):
                calls.append((tuple(tensor.shape), threshold))
                return [("person", 0.9, (0.1, 0.2, 0.5, 0.8))]

        pool = EdgeDetectorPool(
            [DetectorDevice("cpu", DeviceKind.CPU)],
            {"cpu": _FakeDetector()},
            width=100,
            height=50,
            input_pixel_format="rgb",
            threshold=0.5,
        )
        try:
            detections = pool.detect(
                "front_door", _jpeg(width=64, height=32), 7, timeout=5.0
            )
            self.assertEqual(calls, [((1, 50, 100, 3), 0.5)])
            self.assertEqual(len(detections), 1)
            detection = detections[0]
            self.assertEqual(detection["label"], "person")
            self.assertAlmostEqual(detection["score"], 0.9)
            self.assertEqual(detection["confidence"], 0.9)
            x1, y1, x2, y2 = detection["box"]
            self.assertEqual(x1, 13)
            self.assertEqual(y1, 3)
            self.assertEqual(x2, 51)
            self.assertEqual(y2, 16)
            stats = pool.stats()
            self.assertEqual(stats["submitted_tasks"], 1)
            self.assertEqual(stats["completed_tasks"], 1)
        finally:
            pool.close()
        self.assertIsNone(build_edge_detector_pool(SimpleNamespace(models=[])))

    def test_detector_pool_uses_merged_labelmap(self) -> None:
        model = SimpleNamespace(
            devices=["cpu"],
            merged_labelmap={0: "person", 1: "car"},
            labelmap_path=None,
            width=320,
            height=320,
            input_pixel_format="rgb",
        )
        with (
            mock.patch(
                "myVision.scale.edge_detector.build_detector_config",
                return_value=None,
            ),
            mock.patch(
                "myVision.scale.edge_detector.LocalObjectDetector"
            ) as detector_cls,
        ):
            pool = build_edge_detector_pool(SimpleNamespace(models=[model]))
            self.assertIsNotNone(pool)
            try:
                detector_cls.assert_called_once()
                self.assertEqual(
                    detector_cls.call_args.kwargs["labels"],
                    {0: "person", 1: "car"},
                )
            finally:
                pool.close()

    def test_base_local_detector_accepts_labelmap_mapping(self) -> None:
        from myVision.object_detection.base import BaseLocalDetector

        with mock.patch(
            "myVision.object_detection.base.create_detector",
            return_value=mock.Mock(),
        ):
            detector = BaseLocalDetector(
                None,
                labels={0: "person", 1: "car"},
            )
        self.assertEqual(detector.labels, {0: "person", 1: "car"})


class TestEdgeSemantic(unittest.TestCase):
    def test_embeddings_cache_and_trigger_evaluation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            text_calls: list[list[str]] = []
            vision_calls: list[int] = []

            def text_embedder(inputs: list[str]):
                text_calls.append(list(inputs))
                return [np.ones(768, dtype=np.float32) for _ in inputs]

            def vision_embedder(inputs):
                vision_calls.append(len(inputs))
                return [np.ones(768, dtype=np.float32) for _ in inputs]

            store = LocalStateStore(Path(directory) / "state.sqlite3")
            runtime = EdgeSemanticRuntime(
                _semantic_config(semantic_enabled=True),
                state_store=store,
                text_embedder=text_embedder,
                vision_embedder=vision_embedder,
            )
            try:
                self.assertIsNotNone(runtime.trigger_cache)
                runtime.configure_camera(
                    "front_door",
                    {
                        "semantic_search": {
                            "triggers": {
                                "person_trigger": {
                                    "type": "description",
                                    "data": "a person",
                                    "threshold": 0.8,
                                    "actions": ["notification"],
                                }
                            }
                        },
                        "face_recognition": {"enabled": False},
                    },
                )
                self.assertEqual(len(text_calls), 1)
                matches = runtime.evaluate_event(
                    "event-1",
                    "front_door",
                    description="a person",
                )
                self.assertEqual(len(matches), 1)
                match = matches[0]
                self.assertEqual(match.name, "person_trigger")
                self.assertEqual(match.to_dict()["actions"], ["notification"])
                self.assertGreaterEqual(match.score, 0.8)
                self.assertEqual(len(text_calls), 2)

                cached = runtime.embed_description("event-1", "changed text")
                self.assertEqual(len(cached), 768)
                self.assertEqual(len(text_calls), 2)

                thumbnail = runtime.embed_thumbnail("event-2", _jpeg())
                self.assertEqual(len(thumbnail), 768)
                self.assertEqual(vision_calls, [1])
                self.assertEqual(len(runtime.embed_thumbnail("event-2", _jpeg())), 768)
                self.assertEqual(vision_calls, [1])
                status = runtime.stats()
                self.assertEqual(status["trigger_configs"], 1)
                self.assertEqual(status["errors"], 0)
                self.assertEqual(status["trigger_config_errors"], 0)

                runtime.remove_camera("front_door")
                self.assertIsNone(runtime.trigger_cache.get_config("front_door"))
                self.assertEqual(runtime.stats()["trigger_configs"], 0)
            finally:
                runtime.close()
                store.close()

    def test_face_matching_and_per_camera_override(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            face_model = ModelVersion("facenet", "1", 128, "face-embedding-v1")
            face_dir = Path(directory) / "faces"
            directory_store = FaceIdentityDirectory(face_dir, face_model)
            identity = np.zeros(128, dtype=np.float32)
            identity[0] = 1.0
            directory_store.upsert("alice", identity.tolist())

            class _Detection:
                face = (10, 10, 70, 70)
                landmarks = ((20, 20), (40, 20), (30, 30), (22, 45), (38, 45))
                confidence = 0.99

            class _FaceDetector:
                def detect_all(self, image, threshold):
                    return [_Detection()]

                def get_face_landmarks(self, crop, threshold=0.5):
                    return list(_Detection.landmarks)

            class _FaceEmbedder:
                def __call__(self, images):
                    return [identity]

            runtime = EdgeSemanticRuntime(
                _semantic_config(face_enabled=True),
                face_directory=face_dir,
                face_detector=_FaceDetector(),
                face_embedder=_FaceEmbedder(),
            )
            try:
                frame = _jpeg(width=100, height=100)
                matches = runtime.match_faces(frame, recognition_threshold=0.5)
                self.assertEqual(len(matches), 1)
                self.assertEqual(matches[0]["name"], "alice")
                self.assertIn("box", matches[0])

                runtime.configure_camera(
                    "front_door",
                    {
                        "face_recognition": {"enabled": False, "min_area": 1},
                        "semantic_search": {"triggers": {}},
                    },
                )
                self.assertEqual(runtime.match_faces(frame, camera_id="front_door"), [])

                runtime.configure_camera(
                    "front_door",
                    {
                        "face_recognition": {"enabled": True, "min_area": 1},
                        "semantic_search": {"triggers": {}},
                    },
                )
                enabled_matches = runtime.match_faces(
                    frame, camera_id="front_door", recognition_threshold=0.5
                )
                self.assertEqual(len(enabled_matches), 1)
                self.assertEqual(enabled_matches[0]["name"], "alice")

                runtime.remove_camera("front_door")
                self.assertEqual(
                    runtime.match_faces(
                        frame, camera_id="front_door", recognition_threshold=0.5
                    ),
                    [],
                )
            finally:
                runtime.close()

    def test_build_semantic_runtime_skips_disabled_features(self) -> None:
        config = _semantic_config(semantic_enabled=False, face_enabled=False)
        self.assertIsNone(build_edge_semantic_runtime(config))


class TestEdgeAgentIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name) / "agent"
        self.addCleanup(self._temp.cleanup)

    def test_agent_optional_components_adoption_and_capture_callback(self) -> None:
        class _FakeMatch:
            def to_dict(self) -> dict[str, object]:
                return {"name": "test-trigger", "score": 0.91}

        class _FakeSemantic:
            def __init__(self) -> None:
                self.configured: list[str] = []
                self.closed = False

            def configure_camera(self, camera_id: str, _config) -> None:
                self.configured.append(camera_id)

            def evaluate_event(self, _event_id, _camera_id, **_kwargs):
                return [_FakeMatch()]

            def match_faces(self, _frame, *, camera_id=None):
                return []

            def stats(self) -> dict[str, object]:
                return {"semantic_enabled": True, "test": True}

            def close(self) -> None:
                self.closed = True

        class _FakeDetectorPool:
            def __init__(self) -> None:
                self.closed = False

            def detect(self, _camera_id: str, _data: bytes, _frame_id: int):
                return [{"label": "person", "confidence": 0.9}]

            def stats(self) -> dict[str, object]:
                return {"completed_tasks": 1}

            def close(self) -> None:
                self.closed = True

        class _FakeCapture:
            def __init__(self) -> None:
                self.started = False
                self.closed = False
                self.cameras: list[str] = []

            def start(self) -> None:
                self.started = True

            def add_camera(self, camera_id: str, _config) -> None:
                self.cameras.append(camera_id)

            def update_camera(self, camera_id: str, _config) -> None:
                if camera_id not in self.cameras:
                    self.cameras.append(camera_id)

            def remove_camera(self, camera_id: str) -> None:
                if camera_id in self.cameras:
                    self.cameras.remove(camera_id)

            def status(self) -> dict[str, object]:
                return {
                    "started": self.started,
                    "stats": {
                        "frames_dropped": 0,
                        "frame_errors": 0,
                        "segment_errors": 0,
                    },
                }

            def close(self) -> None:
                self.closed = True

        clock = _Clock()
        capture = _FakeCapture()
        detector_pool = _FakeDetectorPool()
        semantic = _FakeSemantic()
        agent = EdgeAgent(
            "edge-a",
            "site-a",
            self.root,
            detector_pool=detector_pool,
            capture_manager=capture,
            semantic_runtime=semantic,
            start_media_server=False,
            clock=clock,
        )
        try:
            agent.start()
            agent.apply_desired_state(_desired_state())
            self.assertTrue(capture.started)
            self.assertEqual(capture.cameras, ["front_door"])
            self.assertEqual(semantic.configured, ["front_door"])
            summary = agent.status_summary(persist=False)
            self.assertIn("capture", summary)
            self.assertIn("detector", summary)
            self.assertIn("semantic", summary)

            result = agent.process_frame(
                "front_door",
                b"captured-frame",
                timestamp=20.0,
                duration=0.5,
                append_recording=False,
            )
            self.assertIsNone(result.recording_segment_id)
            self.assertIsNotNone(result.event_id)
            self.assertEqual(result.detections[0]["label"], "person")
            self.assertIsNone(
                agent.recording_writer.active_segment("front_door", "main")
            )
            event = agent.get_local_event(result.event_id)
            self.assertIsNotNone(event)
            assert event is not None
            self.assertEqual(event["trigger_matches"][0]["name"], "test-trigger")

            source = Path(self._temp.name) / "ready.mp4"
            source.write_bytes(b"ready-mp4")
            segment = agent.adopt_recording_segment(
                "front_door",
                source,
                start_time=21.0,
                end_time=23.0,
                frame_count=2,
            )
            self.assertIs(segment.state, RecordingSegmentState.SEALED)
            adopted_path = agent.recording_writer.root_dir / segment.path
            self.assertEqual(adopted_path.read_bytes(), b"ready-mp4")
            self.assertFalse(source.exists())

            capture_result = agent.handle_capture_frame(
                "front_door", b"captured-frame-2", 24.0
            )
            self.assertIsNotNone(capture_result)
            assert capture_result is not None
            self.assertIsNone(capture_result.recording_segment_id)
            segment_source = Path(self._temp.name) / "captured.mp4"
            segment_source.write_bytes(b"captured-mp4")
            segment_result = agent.handle_capture_segment(
                "front_door",
                segment_source,
                25.0,
                26.0,
            )
            self.assertIsNotNone(segment_result)
            assert segment_result is not None
            self.assertFalse(segment_source.exists())
            with self.assertRaises(RecordingError):
                agent.handle_capture_segment(
                    "front_door",
                    Path(self._temp.name) / "source-does-not-exist.mp4",
                    27.0,
                    28.0,
                )
        finally:
            agent.close()
        self.assertTrue(capture.closed)
        self.assertTrue(detector_pool.closed)
        self.assertTrue(semantic.closed)

    def test_agent_public_base_url_is_passed_to_media_server(self) -> None:
        clock = _Clock()
        agent = EdgeAgent(
            "edge-a",
            "site-a",
            self.root,
            detector=_person_detector,
            clock=clock,
            public_base_url="https://edge.example.test/media/",
            media_host="127.0.0.1",
            media_port=0,
        )
        try:
            agent.start()
            self.assertEqual(agent.media_base_url, "https://edge.example.test/media")
            self.assertEqual(
                agent.media_server.public_base_url,
                "https://edge.example.test/media",
            )
        finally:
            agent.close()


class TestEdgeAgentRuntimeWiring(unittest.TestCase):
    def test_runtime_builds_registration_and_capture_manager(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(
                directory,
                mode="edge-agent",
                include_control_plane_url=False,
            )
            runtime = EdgeAgentRuntime(
                config,
                root_dir=Path(directory) / "edge",
                node_id="edge-a",
                site_id="site-a",
                control_plane_url=None,
                detector=_person_detector,
            )
            self.assertEqual(runtime.registration.node_id, "edge-a")
            self.assertIn("gpu", runtime.registration.capabilities.labels())
            self.assertIsNotNone(runtime.capture_manager)
            self.assertIsNone(runtime.detector_pool)
            agent = runtime.start()
            try:
                self.assertTrue(agent.started)
                summary = agent.status_summary(persist=False)
                self.assertIn("capture", summary)
                result = agent.process_frame(
                    "front_door",
                    b"runtime-frame",
                    timestamp=100.0,
                    duration=0.5,
                    frame_id=1,
                )
                self.assertIsNotNone(result.event_id)
                self.assertIsNotNone(result.snapshot_id)
            finally:
                asyncio.run(runtime.stop())

    def test_runtime_media_listener_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(
                directory,
                mode="edge-agent",
                include_control_plane_url=False,
            )
            with mock.patch.dict(
                os.environ,
                {
                    "FRIGATE_EDGE_MEDIA_HOST": "0.0.0.0",
                    "FRIGATE_EDGE_MEDIA_PORT": "5012",
                },
            ):
                runtime = EdgeAgentRuntime(
                    config,
                    root_dir=Path(directory) / "edge",
                    node_id="edge-a",
                    site_id="site-a",
                    control_plane_url=None,
                    detector=_person_detector,
                )
            try:
                self.assertEqual(runtime.agent.media_server.host, "0.0.0.0")
                self.assertEqual(runtime.agent.media_server.port, 5012)
            finally:
                runtime.agent.close()


if __name__ == "__main__":
    unittest.main()
