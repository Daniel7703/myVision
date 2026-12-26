#!/usr/bin/env python3
"""Benchmark node-level detector pool batching throughput and latency.

The benchmark uses local fake GPU, NPU, and CPU devices. Each fake inference
batch sleeps for a configurable duration so the measurements include real
queueing, fair scheduling, batching windows, and thread handoff without
requiring model files or accelerator hardware.

Usage (from the repository root):

    python3 scripts/benchmark_detector_pool.py --output /tmp/detector-pool.json

The JSON report records task throughput and end-to-end p50/p95/p99/max latency,
plus per-device batch counts and batch sizes.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from collections.abc import Sequence
from concurrent.futures import Future, wait
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from myVision.scale.detector_pool import (  # noqa: E402
    DetectorDevice,
    DetectorPool,
    DetectorTask,
    DeviceKind,
)


@dataclass(frozen=True)
class DetectorBenchmarkScenario:
    """Inputs that define one reproducible detector pool benchmark run."""

    cameras: int = 24
    tasks_per_camera: int = 20
    batch_window_ms: float = 0.5
    simulated_batch_ms: float = 0.5

    def __post_init__(self) -> None:
        if self.cameras < 1:
            raise ValueError("cameras must be at least 1")
        if self.tasks_per_camera < 1:
            raise ValueError("tasks_per_camera must be at least 1")
        if self.batch_window_ms < 0:
            raise ValueError("batch_window_ms must not be negative")
        if self.simulated_batch_ms < 0:
            raise ValueError("simulated_batch_ms must not be negative")


DEFAULT_DEVICES: tuple[DetectorDevice, ...] = (
    DetectorDevice("gpu-0", DeviceKind.GPU, max_batch_size=8),
    DetectorDevice("npu-0", DeviceKind.NPU, max_batch_size=4),
    DetectorDevice("cpu-0", DeviceKind.CPU, max_batch_size=2),
)


def _percentile(values: Sequence[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _latency_summary(values_ms: list[float]) -> dict[str, float]:
    return {
        "p50": round(_percentile(values_ms, 0.50), 3),
        "p95": round(_percentile(values_ms, 0.95), 3),
        "p99": round(_percentile(values_ms, 0.99), 3),
        "max": round(max(values_ms, default=0.0), 3),
    }


def collect_detector_benchmark(
    scenario: DetectorBenchmarkScenario | None = None,
    devices: Sequence[DetectorDevice] = DEFAULT_DEVICES,
) -> dict[str, object]:
    """Run the fake-device workload and return throughput and latency metrics."""
    resolved = scenario or DetectorBenchmarkScenario()
    if not devices:
        raise ValueError("at least one detector device is required")

    total_tasks = resolved.cameras * resolved.tasks_per_camera
    lock = threading.Lock()
    per_device_batches: dict[str, list[int]] = {
        device.device_id: [] for device in devices
    }
    per_device_tasks: dict[str, int] = {device.device_id: 0 for device in devices}
    latencies_ms: list[float] = []
    errors: list[BaseException] = []
    all_recorded = threading.Event()

    def detector(
        device: DetectorDevice, tasks: Sequence[DetectorTask]
    ) -> Sequence[object]:
        if resolved.simulated_batch_ms > 0:
            time.sleep(resolved.simulated_batch_ms / 1000)
        with lock:
            per_device_batches[device.device_id].append(len(tasks))
            per_device_tasks[device.device_id] += len(tasks)
        return [task.frame_id for task in tasks]

    def record_done(done: Future[object], submitted: float) -> None:
        try:
            done.result()
        except BaseException as err:
            with lock:
                errors.append(err)
        else:
            completed_at = time.monotonic()
            with lock:
                latencies_ms.append((completed_at - submitted) * 1000)
        with lock:
            if len(errors) + len(latencies_ms) == total_tasks:
                all_recorded.set()

    pool = DetectorPool(
        devices,
        detector,
        batch_window=resolved.batch_window_ms / 1000,
        name="benchmark",
    )
    futures: list[Future[object]] = []
    task_kinds = [device.kind for device in devices]
    try:
        started = time.monotonic()
        for camera_index in range(resolved.cameras):
            camera_id = f"cam-{camera_index:03d}"
            for frame_index in range(resolved.tasks_per_camera):
                kind = task_kinds[(camera_index + frame_index) % len(task_kinds)]
                submitted_at = time.monotonic()
                future = pool.submit(
                    DetectorTask(
                        camera_id=camera_id,
                        frame_id=frame_index,
                        device_kind=kind,
                    )
                )
                future.add_done_callback(partial(record_done, submitted=submitted_at))
                futures.append(future)

        _, pending = wait(futures, timeout=30)
        if pending:
            raise TimeoutError(f"detector benchmark left {len(pending)} tasks pending")
        if not all_recorded.wait(timeout=5):
            raise TimeoutError("detector benchmark callbacks did not finish")
        elapsed_seconds = time.monotonic() - started
    finally:
        pool.shutdown(wait=True)

    if errors:
        raise RuntimeError(
            f"detector benchmark had {len(errors)} failed tasks: {errors[0]!r}"
        )

    report: dict[str, object] = {
        "schema_version": 1,
        "scenario": asdict(resolved),
        "devices": [
            {
                "device_id": device.device_id,
                "kind": device.kind.value,
                "max_batch_size": device.max_batch_size,
            }
            for device in devices
        ],
        "tasks": total_tasks,
        "completed": len(latencies_ms),
        "errors": len(errors),
        "elapsed_ms": round(elapsed_seconds * 1000, 3),
        "throughput_tasks_per_s": round(
            len(latencies_ms) / max(elapsed_seconds, 1e-9), 1
        ),
        "latency_ms": _latency_summary(latencies_ms),
        "batches": sum(len(batches) for batches in per_device_batches.values()),
        "max_batch_size_observed": max(
            (
                batch_size
                for batches in per_device_batches.values()
                for batch_size in batches
            ),
            default=0,
        ),
        "per_device": {
            device_id: {
                "tasks": per_device_tasks[device_id],
                "batches": len(per_device_batches[device_id]),
                "max_batch_size": max(per_device_batches[device_id], default=0),
            }
            for device_id in sorted(per_device_batches)
        },
    }
    return report


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark the node-level detector pool."
    )
    parser.add_argument("--cameras", type=int, default=24)
    parser.add_argument("--tasks-per-camera", type=int, default=20)
    parser.add_argument("--batch-window-ms", type=float, default=0.5)
    parser.add_argument("--simulated-batch-ms", type=float, default=0.5)
    parser.add_argument("--output", type=Path)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    report = collect_detector_benchmark(
        DetectorBenchmarkScenario(
            cameras=args.cameras,
            tasks_per_camera=args.tasks_per_camera,
            batch_window_ms=args.batch_window_ms,
            simulated_batch_ms=args.simulated_batch_ms,
        )
    )
    payload = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload)
        print(f"Wrote detector pool benchmark to {args.output}")
    else:
        print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
