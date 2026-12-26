#!/usr/bin/env python3
"""Collect a reproducible baseline for the single-node architecture.

The measurements intentionally model the current code paths instead of
starting real cameras or loading ML models:

- process count and shared memory are derived from the current per-camera
  process and SHM preallocation model;
- event processing latency uses a single consumer thread, matching the global
  object-processing queue;
- SQLite lock waits use WAL with the repository's cache and timeout settings;
- vector rebuild drops and recreates two 768-dimension tables and inserts
  deterministic vectors (SQLite-vec when installed, SQLite BLOB fallback);
- full broadcast measures serializing one all-camera stats snapshot and
  enqueueing it for every client.

Usage (from the repository root):

    python3 scripts/collect_scale_baseline.py --preset test --output baseline.json

Run ``--preset scale`` for the 1000-camera planning scenario. The report is
JSON and can be compared by its scenario fingerprint and metric values.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import queue
import random
import sqlite3
import sys
import tempfile
import threading
import time
from array import array
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DIMENSIONS = 768
SQLITE_CACHE_KIB = 512_000
VEC0_EXTENSION = Path(os.environ.get("VEC0_EXTENSION_PATH", "/usr/local/lib/vec0"))

TEST_PRESET = {
    "cameras": 10,
    "events": 200,
    "vector_events": 50,
    "clients": 5,
    "seed": 20261223,
}
SCALE_PRESET = {
    "cameras": 1000,
    "events": 2000,
    "vector_events": 500,
    "clients": 20,
    "seed": 20261223,
}


@dataclass(frozen=True)
class BaselineScenario:
    """Inputs that define one reproducible baseline run."""

    preset: str = "test"
    cameras: int = 10
    width: int = 1280
    height: int = 720
    shm_slots: int = 50
    events: int = 200
    vector_events: int = 50
    clients: int = 5
    writers: int = 4
    base_processes: int = 10
    python_processes_per_camera: int = 2
    ffmpeg_processes_per_camera: int = 2
    seed: int = 20261223
    sqlite_timeout_ms: int = 1000


def _percentile(values: list[float], percentile: float) -> float:
    """Return an interpolated percentile for a non-empty list."""
    if not values:
        return 0.0

    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)

    if lower == upper:
        return ordered[lower]

    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _latency_summary(values_ms: list[float]) -> dict[str, float]:
    """Summarize a list of millisecond measurements."""
    return {
        "count": len(values_ms),
        "p50_ms": round(_percentile(values_ms, 0.50), 3),
        "p95_ms": round(_percentile(values_ms, 0.95), 3),
        "max_ms": round(max(values_ms), 3) if values_ms else 0.0,
    }


def _synthetic_event(index: int, cameras: int, seed: int) -> dict[str, Any]:
    """Build one deterministic event-like payload."""
    rng = random.Random(seed + index)
    camera_number = index % max(cameras, 1)
    labels = ("person", "car", "truck", "bicycle", "dog")

    return {
        "id": f"{seed:x}-{index:08d}",
        "camera": f"camera-{camera_number:04d}",
        "label": labels[index % len(labels)],
        "score": round(0.5 + rng.random() * 0.5, 4),
        "start_time": 1_783_000_000.0 + index,
        "end_time": 1_783_000_003.0 + index,
        "box": [0.1, 0.2, 0.3, 0.4],
        "zones": ["driveway", "street"],
        "attributes": [{"recognized_license_plate": None}],
    }


def benchmark_processes_and_shm(scenario: BaselineScenario) -> dict[str, Any]:
    """Estimate processes and SHM from the current single-node design."""
    camera_python = scenario.cameras * scenario.python_processes_per_camera
    camera_ffmpeg = scenario.cameras * scenario.ffmpeg_processes_per_camera

    # Mirrors myVision/util/services.py:calculate_shm_requirements.
    bytes_per_frame = int(round(scenario.width * scenario.height * 1.5 + 270480))
    bytes_per_camera = bytes_per_frame * scenario.shm_slots
    bytes_per_camera_with_reserve = (
        bytes_per_frame * (scenario.cameras + 2) * scenario.shm_slots
    )

    return {
        "processes": {
            "cameras": scenario.cameras,
            "global_modeled_processes": scenario.base_processes,
            "python_per_camera": scenario.python_processes_per_camera,
            "ffmpeg_per_camera": scenario.ffmpeg_processes_per_camera,
            "camera_python_processes": camera_python,
            "camera_ffmpeg_processes": camera_ffmpeg,
            "modeled_total_processes": (
                scenario.base_processes + camera_python + camera_ffmpeg
            ),
            "note": (
                "The current maintainer starts one tracker and one capture "
                "process per camera. FFmpeg count is the typical detect plus "
                "record role; configuration can add more processes."
            ),
        },
        "shm": {
            "width": scenario.width,
            "height": scenario.height,
            "slots_per_camera": scenario.shm_slots,
            "bytes_per_frame_slot": bytes_per_frame,
            "bytes_per_camera": bytes_per_camera,
            "configured_total_gib": round(
                bytes_per_camera * scenario.cameras / (1024**3), 3
            ),
            "configured_with_two_camera_reserve_gib": round(
                bytes_per_camera_with_reserve / (1024**3), 3
            ),
            "minimum_20_slots_total_gib": round(
                bytes_per_frame * 20 * scenario.cameras / (1024**3), 3
            ),
            "note": (
                "Uses the same per-frame formula and SHM_MAX_FRAMES default "
                "(50) as calculate_shm_requirements; it includes a 2-camera "
                "dynamic reserve option."
            ),
        },
    }


def benchmark_event_processing(scenario: BaselineScenario) -> dict[str, Any]:
    """Measure a single-consumer synthetic event pipeline."""
    events = [
        _synthetic_event(index, scenario.cameras, scenario.seed)
        for index in range(scenario.events)
    ]
    event_queue: queue.Queue[tuple[float, dict[str, Any]] | None] = queue.Queue()
    processing_ms: list[float] = []
    queue_wait_ms: list[float] = []
    max_depth = 0

    started_at = time.perf_counter()
    for event in events:
        event_queue.put((time.perf_counter(), event))
        max_depth = max(max_depth, event_queue.qsize())
    event_queue.put(None)

    def consume() -> None:
        camera_state: dict[str, dict[str, Any]] = {}
        while True:
            item = event_queue.get()
            if item is None:
                return

            enqueued_at, event = item
            dequeued_at = time.perf_counter()

            payload = json.dumps(event, separators=(",", ":"))
            camera_state[event["camera"]] = {
                "label": event["label"],
                "box": event["box"],
                "updated": event["end_time"],
            }
            _ = len(payload)

            finished_at = time.perf_counter()
            queue_wait_ms.append((dequeued_at - enqueued_at) * 1000)
            processing_ms.append((finished_at - dequeued_at) * 1000)

    consumer = threading.Thread(target=consume, name="baseline-event-consumer")
    consumer.start()
    consumer.join()
    total_ms = (time.perf_counter() - started_at) * 1000

    return {
        "method": (
            "single consumer thread matching the shared detected-object queue; "
            "per-event JSON serialization and camera state update, no media I/O"
        ),
        "events": scenario.events,
        "total_ms": round(total_ms, 3),
        "events_per_second": round(
            scenario.events / (total_ms / 1000) if total_ms else 0.0, 1
        ),
        "max_queue_depth": max_depth,
        "processing": _latency_summary(processing_ms),
        "queue_wait": _latency_summary(queue_wait_ms),
    }


def benchmark_sqlite_write_wait(scenario: BaselineScenario) -> dict[str, Any]:
    """Measure concurrent WAL writer latency and lock waits."""
    rows = [
        (
            event["id"],
            event["camera"],
            event["label"],
            event["start_time"],
            json.dumps(event, separators=(",", ":")),
        )
        for event in (
            _synthetic_event(index, scenario.cameras, scenario.seed)
            for index in range(scenario.events)
        )
    ]
    writer_count = max(1, min(scenario.writers, scenario.events))
    chunks = [rows[index::writer_count] for index in range(writer_count)]

    latency_ms: list[float] = []
    busy_errors: list[str] = []
    completed = 0
    lock = threading.Lock()

    with tempfile.TemporaryDirectory(prefix="myvision-baseline-sqlite-") as tmp:
        db_path = Path(tmp) / "baseline.db"
        setup = sqlite3.connect(db_path)
        setup.execute("PRAGMA journal_mode=WAL")
        setup.execute("PRAGMA synchronous=NORMAL")
        setup.execute(
            """
            CREATE TABLE events (
                id TEXT PRIMARY KEY,
                camera TEXT NOT NULL,
                label TEXT NOT NULL,
                start_time REAL NOT NULL,
                payload TEXT NOT NULL
            )
            """
        )
        setup.commit()
        setup.close()

        def write_chunk(chunk: list[tuple[str, str, float, float, str]]) -> None:
            nonlocal completed

            connection = sqlite3.connect(
                db_path,
                timeout=scenario.sqlite_timeout_ms / 1000,
                isolation_level=None,
            )
            connection.execute(
                f"PRAGMA busy_timeout = {int(scenario.sqlite_timeout_ms)}"
            )
            connection.execute(f"PRAGMA cache_size = -{SQLITE_CACHE_KIB}")

            try:
                for row in chunk:
                    started = time.perf_counter()
                    try:
                        connection.execute("BEGIN IMMEDIATE")
                        connection.execute(
                            "INSERT INTO events "
                            "(id, camera, label, start_time, payload) "
                            "VALUES (?, ?, ?, ?, ?)",
                            row,
                        )
                        connection.commit()
                        with lock:
                            completed += 1
                    except sqlite3.OperationalError as error:
                        connection.rollback()
                        with lock:
                            busy_errors.append(str(error))
                    finally:
                        elapsed = (time.perf_counter() - started) * 1000
                        with lock:
                            latency_ms.append(elapsed)
            finally:
                connection.close()

        threads = [
            threading.Thread(
                target=write_chunk,
                args=(chunk,),
                name=f"baseline-sqlite-writer-{index}",
            )
            for index, chunk in enumerate(chunks)
            if chunk
        ]

        started_at = time.perf_counter()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        total_ms = (time.perf_counter() - started_at) * 1000

    return {
        "method": (
            "concurrent writers using SQLite WAL, cache_size=-512000 KiB and "
            "BEGIN IMMEDIATE per event; latency includes busy waits"
        ),
        "events": scenario.events,
        "completed": completed,
        "writers": writer_count,
        "timeout_ms": scenario.sqlite_timeout_ms,
        "legacy_timeout_seconds_at_camera_count": max(60, 10 * scenario.cameras),
        "cache_size_kib": SQLITE_CACHE_KIB,
        "total_ms": round(total_ms, 3),
        "events_per_second": round(
            completed / (total_ms / 1000) if total_ms else 0.0, 1
        ),
        "busy_errors": len(busy_errors),
        "write_latency": _latency_summary(latency_ms),
    }


def _deterministic_vector(index: int, dimensions: int = DIMENSIONS) -> bytes:
    """Create a fixed float32 vector without random or model inference."""
    base = (index % 13) / 13.0
    values = array(
        "f",
        (base + ((offset % 7) - 3) / 100.0 for offset in range(dimensions)),
    )
    return values.tobytes()


def benchmark_vector_rebuild(scenario: BaselineScenario) -> dict[str, Any]:
    """Measure dropping, recreating, and filling the two vector tables."""
    vector_rows = [
        (f"event-{index:08d}", _deterministic_vector(index))
        for index in range(scenario.vector_events)
    ]
    batch_size = 32
    backend = "sqlite-blob-fallback"
    extension_loaded = False
    failure_reason: str | None = None

    with tempfile.TemporaryDirectory(prefix="myvision-baseline-vector-") as tmp:
        db_path = Path(tmp) / "vectors.db"
        connection = sqlite3.connect(db_path)

        if VEC0_EXTENSION.exists():
            try:
                connection.enable_load_extension(True)
                connection.load_extension(str(VEC0_EXTENSION))
                connection.enable_load_extension(False)
                extension_loaded = True
                backend = "sqlite-vec"
            except (sqlite3.Error, OSError) as error:
                failure_reason = str(error)

        def create_tables() -> None:
            if extension_loaded:
                connection.execute(
                    "CREATE VIRTUAL TABLE vec_thumbnails USING vec0("
                    "id TEXT PRIMARY KEY, "
                    "thumbnail_embedding FLOAT[768] distance_metric=cosine)"
                )
                connection.execute(
                    "CREATE VIRTUAL TABLE vec_descriptions USING vec0("
                    "id TEXT PRIMARY KEY, "
                    "description_embedding FLOAT[768] distance_metric=cosine)"
                )
            else:
                connection.execute(
                    "CREATE TABLE vec_thumbnails ("
                    "id TEXT PRIMARY KEY, thumbnail_embedding BLOB)"
                )
                connection.execute(
                    "CREATE TABLE vec_descriptions ("
                    "id TEXT PRIMARY KEY, description_embedding BLOB)"
                )

        started_at = time.perf_counter()
        for table in ("vec_thumbnails", "vec_descriptions"):
            connection.execute(f"DROP TABLE IF EXISTS {table}")
        create_tables()

        for table, column in (
            ("vec_thumbnails", "thumbnail_embedding"),
            ("vec_descriptions", "description_embedding"),
        ):
            for start in range(0, len(vector_rows), batch_size):
                batch = vector_rows[start : start + batch_size]
                connection.executemany(
                    f"INSERT INTO {table} (id, {column}) VALUES (?, ?)",
                    batch,
                )
                connection.commit()

        total_ms = (time.perf_counter() - started_at) * 1000
        vector_count = len(vector_rows) * 2
        connection.close()

    return {
        "method": (
            "drop and recreate the thumbnail/description tables, then insert "
            "deterministic 768-dimension vectors in batches; excludes model "
            "inference and event scan time"
        ),
        "backend": backend,
        "extension_loaded": extension_loaded,
        "extension_failure": failure_reason,
        "vector_events": scenario.vector_events,
        "vectors_inserted": vector_count,
        "dimensions": DIMENSIONS,
        "batch_size": batch_size,
        "total_ms": round(total_ms, 3),
        "vectors_per_second": round(
            vector_count / (total_ms / 1000) if total_ms else 0.0, 1
        ),
    }


def _synthetic_stats_snapshot(cameras: int) -> dict[str, Any]:
    """Build a representative all-camera stats snapshot."""
    camera_stats: dict[str, Any] = {}
    for index in range(cameras):
        name = f"camera-{index:04d}"
        camera_stats[name] = {
            "camera_fps": 5.0,
            "process_fps": 4.9,
            "skipped_fps": 0.1,
            "skipped_pct": 2.0,
            "dropped_fps": 0.0,
            "dropped_pct": 0.0,
            "detection_fps": 1.2,
            "detection_enabled": True,
            "pid": 10_000 + index * 4,
            "capture_pid": 10_001 + index * 4,
            "ffmpeg_pid": 10_002 + index * 4,
            "audio_rms": 0.001,
            "audio_dBFS": -60.0,
            "governance": {
                "tier": "normal",
                "cap": 5,
                "dropped_frames": 0,
            },
            "connection_quality": "excellent",
            "expected_fps": 5.0,
            "reconnects_last_hour": 0,
            "stalls_last_hour": 0,
        }

    return {
        "cameras": camera_stats,
        "detectors": {"cpu1": {"inference_speed": 12.5, "detection_start": 0.0}},
        "camera_fps": round(cameras * 5.0, 2),
        "process_fps": round(cameras * 4.9, 2),
        "skipped_fps": round(cameras * 0.1, 2),
        "dropped_fps": 0.0,
        "detection_fps": round(cameras * 1.2, 2),
        "embeddings": {"index_version": 1, "reindex_progress": 0},
        "service_version": "baseline",
        "cpu_usages": {
            str(10_000 + index): {
                "cmdline": "frigate.capture",
                "cpu": "1.0",
                "mem": "0.2",
            }
            for index in range(cameras)
        },
    }


def benchmark_full_broadcast(scenario: BaselineScenario) -> dict[str, Any]:
    """Measure serializing and fanning out one all-camera stats message."""
    snapshot = _synthetic_stats_snapshot(scenario.cameras)
    started_at = time.perf_counter()
    payload = json.dumps(snapshot, separators=(",", ":"))
    serialize_ms = (time.perf_counter() - started_at) * 1000
    payload_bytes = len(payload.encode())

    queues = [queue.Queue(maxsize=256) for _ in range(scenario.clients)]
    started_fanout = time.perf_counter()
    queued = 0
    dropped = 0
    for client_queue in queues:
        if client_queue.full():
            dropped += 1
        else:
            client_queue.put(payload)
            queued += 1
    fanout_ms = (time.perf_counter() - started_fanout) * 1000

    return {
        "method": (
            "serialize one representative all-camera stats snapshot and enqueue "
            "it for every client connection"
        ),
        "cameras": scenario.cameras,
        "clients": scenario.clients,
        "payload_bytes": payload_bytes,
        "serialize_ms": round(serialize_ms, 3),
        "fanout_ms": round(fanout_ms, 3),
        "queued_clients": queued,
        "dropped_clients": dropped,
        "total_bytes_if_all_sent_once": payload_bytes * scenario.clients,
    }


def validate_scenario(scenario: BaselineScenario) -> None:
    """Validate scenario parameters early with a clear error."""
    if scenario.cameras < 1:
        raise ValueError("cameras must be at least 1")
    if scenario.width < 1 or scenario.height < 1:
        raise ValueError("width and height must be at least 1")
    if scenario.shm_slots < 1:
        raise ValueError("shm_slots must be at least 1")
    if scenario.events < 1:
        raise ValueError("events must be at least 1")
    if scenario.vector_events < 1:
        raise ValueError("vector_events must be at least 1")
    if scenario.clients < 1:
        raise ValueError("clients must be at least 1")
    if scenario.writers < 1:
        raise ValueError("writers must be at least 1")
    if scenario.base_processes < 0:
        raise ValueError("base_processes cannot be negative")
    if scenario.python_processes_per_camera < 0:
        raise ValueError("python_processes_per_camera cannot be negative")
    if scenario.ffmpeg_processes_per_camera < 0:
        raise ValueError("ffmpeg_processes_per_camera cannot be negative")
    if scenario.sqlite_timeout_ms < 1:
        raise ValueError("sqlite_timeout_ms must be at least 1")


def scenario_fingerprint(scenario: BaselineScenario) -> str:
    """Return a stable fingerprint of all scenario inputs."""
    canonical = json.dumps(asdict(scenario), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def collect_baseline(scenario: BaselineScenario) -> dict[str, Any]:
    """Run all baseline measurements for one scenario."""
    validate_scenario(scenario)

    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "input_fingerprint": scenario_fingerprint(scenario),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "cpu_count": os.cpu_count() or 0,
            "sqlite_version": sqlite3.sqlite_version,
            "vec0_extension_available": VEC0_EXTENSION.exists(),
        },
        "scenario": asdict(scenario),
        "architecture": benchmark_processes_and_shm(scenario),
        "benchmarks": {
            "event_processing": benchmark_event_processing(scenario),
            "sqlite_write_wait": benchmark_sqlite_write_wait(scenario),
            "vector_rebuild": benchmark_vector_rebuild(scenario),
            "full_broadcast": benchmark_full_broadcast(scenario),
        },
    }


def resolve_scenario(args: argparse.Namespace) -> BaselineScenario:
    """Resolve CLI overrides on top of the selected preset."""
    preset = TEST_PRESET if args.preset == "test" else SCALE_PRESET
    values = {
        key: getattr(args, key) if getattr(args, key) is not None else default
        for key, default in preset.items()
    }
    return BaselineScenario(preset=args.preset, **values)


def build_parser() -> argparse.ArgumentParser:
    """Create the baseline command line parser."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--preset",
        choices=("test", "scale"),
        default="test",
        help="scenario preset; explicit values override the preset (default: test)",
    )
    parser.add_argument("--cameras", type=int)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--shm-slots", type=int, default=50)
    parser.add_argument("--events", type=int)
    parser.add_argument("--vector-events", type=int)
    parser.add_argument("--clients", type=int)
    parser.add_argument("--writers", type=int, default=4)
    parser.add_argument("--base-processes", type=int, default=10)
    parser.add_argument("--python-processes-per-camera", type=int, default=2)
    parser.add_argument("--ffmpeg-processes-per-camera", type=int, default=2)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--sqlite-timeout-ms", type=int, default=1000)
    parser.add_argument(
        "--output",
        type=Path,
        help="write JSON report to this path instead of stdout",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the baseline collector and write its JSON report."""
    parser = build_parser()
    args = parser.parse_args(argv)
    scenario = resolve_scenario(args)

    try:
        report = collect_baseline(scenario)
    except ValueError as error:
        parser.error(str(error))

    serialized = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized, encoding="utf-8")
    else:
        sys.stdout.write(serialized)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
