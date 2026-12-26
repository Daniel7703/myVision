"""Local object detection pool used by edge agents."""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from typing import Any

import cv2
import numpy as np

from myVision.detectors.detector_config import PixelFormatEnum
from myVision.detectors.device import build_detector_config, parse_device
from myVision.object_detection.base import LocalObjectDetector
from myVision.scale.detector_pool import (
    DetectorDevice,
    DetectorPool,
    DetectorTask,
    DeviceKind,
)

logger = logging.getLogger(__name__)


class EdgeDetectorError(RuntimeError):
    """Raised when an edge detection request cannot be completed."""


def _device_kind(raw_device: str) -> DeviceKind:
    normalized = raw_device.lower()
    detector = normalized.split(":", 1)[0]
    if detector == "cpu" or normalized.endswith(":cpu"):
        return DeviceKind.CPU
    if any(
        token in normalized
        for token in ("edgetpu", "hailo", "rknn", "rknpu", "npu", "ascend")
    ):
        return DeviceKind.NPU
    if any(token in normalized for token in ("gpu", "cuda", "tensorrt", "rocm")):
        return DeviceKind.GPU
    if detector in ("openvino", "onnx"):
        return DeviceKind.CPU if "cpu" in normalized else DeviceKind.GPU
    return DeviceKind.CPU


def _decode_frame(data: bytes) -> np.ndarray | None:
    if not isinstance(data, (bytes, bytearray)) or not data:
        return None
    array = np.frombuffer(data, dtype=np.uint8)
    if array.size == 0:
        return None
    return cv2.imdecode(array, cv2.IMREAD_COLOR)


def _preprocess(
    frame: np.ndarray,
    *,
    width: int,
    height: int,
    pixel_format: str,
) -> np.ndarray:
    normalized_format = str(getattr(pixel_format, "value", pixel_format)).lower()
    if normalized_format == "yuv":
        raise EdgeDetectorError("yuv detector input is not supported on edge agents")
    resized = cv2.resize(frame, (width, height), interpolation=cv2.INTER_LINEAR)
    if normalized_format == "rgb":
        resized = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
    return np.expand_dims(resized, axis=0)


class EdgeDetectorPool:
    """Run JPEG frames through a local detector pool and normalize results."""

    def __init__(
        self,
        devices: Sequence[DetectorDevice],
        detectors: Mapping[str, Any],
        *,
        width: int,
        height: int,
        input_pixel_format: str | PixelFormatEnum = "rgb",
        threshold: float = 0.4,
        max_pending_tasks: int | None = None,
        batch_window: float = 0.005,
        name: str = "edge-detector",
    ) -> None:
        if (
            isinstance(width, bool)
            or not isinstance(width, int)
            or width <= 0
            or isinstance(height, bool)
            or not isinstance(height, int)
            or height <= 0
        ):
            raise EdgeDetectorError("detector input dimensions must be positive")
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or not math.isfinite(float(threshold))
            or float(threshold) < 0
        ):
            raise EdgeDetectorError("threshold must be a non-negative number")
        self._devices = tuple(devices)
        self._detectors = dict(detectors)
        self._width = width
        self._height = height
        self._pixel_format = input_pixel_format
        self._threshold = float(threshold)
        self._closed = False
        self._lock = threading.Lock()
        self._pool = DetectorPool(
            self._devices,
            self._run_batch,
            max_pending_tasks=max_pending_tasks,
            batch_window=batch_window,
            name=name,
        )

    def _run_batch(
        self, device: DetectorDevice, tasks: Sequence[DetectorTask]
    ) -> list[object]:
        detector = self._detectors.get(device.device_id)
        if detector is None:
            raise EdgeDetectorError(
                f"detector for device '{device.device_id}' is unavailable"
            )
        results: list[object] = []
        for task in tasks:
            results.append(self._detect_one(detector, task))
        return results

    def _detect_one(self, detector: Any, task: DetectorTask) -> list[dict[str, Any]]:
        if not isinstance(task.payload, (bytes, bytearray)):
            raise EdgeDetectorError("detector task payload must be JPEG bytes")
        frame = _decode_frame(bytes(task.payload))
        if frame is None:
            raise EdgeDetectorError("failed to decode frame for detection")
        tensor = _preprocess(
            frame,
            width=self._width,
            height=self._height,
            pixel_format=self._pixel_format,
        )
        height, width = frame.shape[:2]
        raw = detector.detect(tensor, self._threshold)
        detections: list[dict[str, Any]] = []
        for item in raw or ():
            try:
                label, score, box = item
                ymin, xmin, ymax, xmax = (float(value) for value in box)
            except (TypeError, ValueError) as err:
                raise EdgeDetectorError(
                    "detector returned an invalid detection"
                ) from err
            x1 = max(0, min(width, int(round(xmin * width))))
            y1 = max(0, min(height, int(round(ymin * height))))
            x2 = max(0, min(width, int(round(xmax * width))))
            y2 = max(0, min(height, int(round(ymax * height))))
            if x2 <= x1 or y2 <= y1:
                continue
            confidence = float(score)
            detections.append(
                {
                    "label": str(label),
                    "score": confidence,
                    "confidence": confidence,
                    "box": [x1, y1, x2, y2],
                }
            )
        return detections

    def detect(
        self,
        camera_id: str,
        data: bytes,
        frame_id: int,
        *,
        timeout: float | None = None,
    ) -> Any:
        with self._lock:
            if self._closed:
                raise EdgeDetectorError("detector pool is closed")
            future: Future[object] = self._pool.submit(
                DetectorTask(camera_id=camera_id, frame_id=frame_id, payload=data),
                timeout=timeout,
            )
        try:
            return future.result(timeout=timeout)
        except Exception as err:
            if isinstance(err, EdgeDetectorError):
                raise
            raise EdgeDetectorError(str(err)) from err

    def stats(self) -> dict[str, Any]:
        stats = self._pool.stats()
        data = {
            "device_count": stats.device_count,
            "worker_count": stats.worker_count,
            "pending_tasks": stats.pending_tasks,
            "in_flight_tasks": stats.in_flight_tasks,
            "busy_devices": stats.busy_devices,
            "submitted_tasks": stats.submitted_tasks,
            "completed_tasks": stats.completed_tasks,
            "failed_tasks": stats.failed_tasks,
            "timed_out_tasks": stats.timed_out_tasks,
            "cancelled_tasks": stats.cancelled_tasks,
            "batches_processed": stats.batches_processed,
            "tasks_batched": stats.tasks_batched,
            "max_batch_size_observed": stats.max_batch_size_observed,
            "peak_pending_tasks": stats.peak_pending_tasks,
            "closed": stats.closed,
        }
        return data

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._pool.close()


def build_edge_detector_pool(
    config: Any,
    *,
    threshold: float = 0.4,
    max_pending_tasks: int | None = None,
) -> EdgeDetectorPool | None:
    """Build a detector pool from the first configured model, if usable."""
    models = getattr(config, "models", None)
    if not models:
        return None
    model = models[0]
    labels_source = getattr(model, "merged_labelmap", None)
    if not labels_source:
        labels_source = getattr(model, "labelmap_path", None)
    raw_devices = list(getattr(model, "devices", None) or ["cpu"])
    devices: list[DetectorDevice] = []
    detectors: dict[str, Any] = {}
    for raw in raw_devices:
        try:
            spec = parse_device(raw)
            detector_config = build_detector_config(spec, model)
            detector = LocalObjectDetector(
                detector_config,
                labels=labels_source,
            )
        except Exception as err:
            logger.warning("Unable to initialize edge detector %s: %s", raw, err)
            continue
        device_id = str(raw)
        devices.append(
            DetectorDevice(
                device_id=device_id,
                kind=_device_kind(device_id),
                max_batch_size=8,
            )
        )
        detectors[device_id] = detector
    if not devices:
        return None
    return EdgeDetectorPool(
        devices,
        detectors,
        width=int(model.width),
        height=int(model.height),
        input_pixel_format=model.input_pixel_format,
        threshold=threshold,
        max_pending_tasks=max_pending_tasks,
    )


__all__ = [
    "EdgeDetectorError",
    "EdgeDetectorPool",
    "build_edge_detector_pool",
]
