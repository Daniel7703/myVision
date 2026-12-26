"""Collect synthetic load and capacity validation metrics for scale planning.

Run from the repository root:

    python3 scripts/collect_scale_capacity_report.py --preset test --output /tmp/report.json
    python3 scripts/collect_scale_capacity_report.py --preset full --output /tmp/report.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from myVision.scale.ingest import IdempotentBatchIngestor  # noqa: E402
from myVision.scale.media import MediaLocation  # noqa: E402
from myVision.scale.media_index import (  # noqa: E402
    CameraAccessPolicy,
    SqliteMediaLocator,
)
from myVision.scale.scheduler import (  # noqa: E402
    CameraDemand,
    CapacityAwareScheduler,
    NodeCandidate,
    NodeCapacity,
    NodeUsage,
)
from myVision.scale.vector import ModelVersion  # noqa: E402
from myVision.scale.vector_backfill import (  # noqa: E402
    BackfillCameraTarget,
    BackfillEmbedder,
    BackfillEvent,
    BackfillEventSource,
    MemoryBackfillCheckpointStore,
    VectorBackfillEngine,
)
from myVision.scale.vector_store import SqliteVectorStore  # noqa: E402

DEFAULT_SEED = 20261223
RETENTION_DAYS = 90
RECORDING_BITRATE_MBPS = 4.0
DESIGN_RECORDING_BITRATE_MBPS = 2.0
VECTOR_DIMENSIONS = 512
DESIGN_VECTOR_DIMENSIONS = 768
METADATA_BYTES_PER_RECORD = 512
WRITE_AMPLIFICATION = 1.25
DESIGN_BYTES_PER_EVENT = 6144
BYTES_PER_MIB = 1024 * 1024
BYTES_PER_GIB = 1024 * 1024 * 1024
BYTES_PER_TIB = 1024 * 1024 * 1024 * 1024
BYTES_PER_MB_DECIMAL = 1_000_000
BYTES_PER_GB_DECIMAL = 1_000_000_000
BYTES_PER_TB_DECIMAL = 1_000_000_000_000
EDGE_HOT_CACHE_DAYS = 7


@dataclass(frozen=True, slots=True)
class CapacityScenario:
    name: str
    cameras: int
    nodes: int
    sites: int
    event_profiles: tuple[int, ...]
    ingest_items: int
    ingest_batch_size: int
    media_items: int
    media_samples: int
    backfill_events: int
    backfill_cameras: int


PRESETS: dict[str, CapacityScenario] = {
    "test": CapacityScenario(
        name="test",
        cameras=16,
        nodes=4,
        sites=2,
        event_profiles=(1_000_000,),
        ingest_items=200,
        ingest_batch_size=50,
        media_items=100,
        media_samples=20,
        backfill_events=24,
        backfill_cameras=4,
    ),
    "full": CapacityScenario(
        name="full",
        cameras=1000,
        nodes=16,
        sites=4,
        event_profiles=(1_000_000, 2_000_000, 5_000_000),
        ingest_items=4000,
        ingest_batch_size=50,
        media_items=1000,
        media_samples=100,
        backfill_events=160,
        backfill_cameras=4,
    ),
}


def _round(value: float, digits: int = 6) -> float:
    return round(float(value), digits)


def _percentile(sorted_values: list[float], percentile: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    fraction = position - lower
    return (
        sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * fraction
    )


def _latency_summary(samples_ms: list[float]) -> dict[str, Any]:
    if not samples_ms:
        return {"count": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
    ordered = sorted(float(value) for value in samples_ms)
    return {
        "count": len(ordered),
        "p50_ms": _round(_percentile(ordered, 0.50)),
        "p95_ms": _round(_percentile(ordered, 0.95)),
        "max_ms": _round(ordered[-1]),
    }


def _memory_total_bytes() -> int | None:
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    return int(parts[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _gpu_usage() -> dict[str, Any]:
    executable = shutil.which("nvidia-smi")
    if executable is None:
        return {"available": False, "utilization_percent": None}
    try:
        completed = subprocess.run(
            [
                executable,
                "--query-gpu=utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {"available": False, "utilization_percent": None}
    values: list[float] = []
    for line in completed.stdout.splitlines():
        try:
            values.append(float(line.strip()))
        except ValueError:
            continue
    return {
        "available": bool(values),
        "utilization_percent": _round(sum(values) / len(values), 2) if values else None,
    }


def _npu_usage() -> dict[str, Any]:
    devices = ["/dev/davinci0", "/dev/accel0", "/dev/rknpu"]
    available = any(Path(device).exists() for device in devices)
    return {"available": available, "utilization_percent": None}


def _environment() -> dict[str, Any]:
    try:
        load_average = list(os.getloadavg())
    except OSError:
        load_average = []
    return {
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "cpu_count": os.cpu_count() or 1,
        "load_average": [_round(value, 3) for value in load_average],
        "memory_total_bytes": _memory_total_bytes(),
        "gpu": _gpu_usage(),
        "npu": _npu_usage(),
    }


def _bytes_per_event(model_dimensions: int = VECTOR_DIMENSIONS) -> int:
    vector_bytes = model_dimensions * 4
    raw = 2 * (vector_bytes + METADATA_BYTES_PER_RECORD)
    return int(round(raw * WRITE_AMPLIFICATION))


def _recording_bytes_per_camera(
    bitrate_mbps: float,
    retention_days: int = RETENTION_DAYS,
) -> float:
    return bitrate_mbps * 1_000_000 / 8 * 86400 * retention_days


def storage_projection(scenario: CapacityScenario) -> dict[str, Any]:
    """Calculate event, thumbnail, and recording storage from documented baselines."""
    bytes_per_event = _bytes_per_event(VECTOR_DIMENSIONS)
    design_bytes_per_event = DESIGN_BYTES_PER_EVENT
    vector_dimension_deviation = (
        (VECTOR_DIMENSIONS - DESIGN_VECTOR_DIMENSIONS) / DESIGN_VECTOR_DIMENSIONS * 100
    )
    event_storage_deviation = (
        (bytes_per_event - design_bytes_per_event) / design_bytes_per_event * 100
    )
    recording_per_camera_raw = _recording_bytes_per_camera(RECORDING_BITRATE_MBPS)
    recording_per_camera_provisioned = recording_per_camera_raw / 0.7
    design_recording_per_camera_raw = _recording_bytes_per_camera(
        DESIGN_RECORDING_BITRATE_MBPS
    )
    recording_deviation = (
        (RECORDING_BITRATE_MBPS - DESIGN_RECORDING_BITRATE_MBPS)
        / DESIGN_RECORDING_BITRATE_MBPS
        * 100
    )

    event_profiles: list[dict[str, Any]] = []
    for daily_events in scenario.event_profiles:
        daily_bytes = daily_events * bytes_per_event
        retained_bytes = daily_bytes * RETENTION_DAYS
        provisioned_bytes = retained_bytes / 0.7
        design_daily_bytes = daily_events * design_bytes_per_event
        design_retained_bytes = design_daily_bytes * RETENTION_DAYS
        thumbnail_daily_bytes = daily_events * 100 * 1024
        thumbnail_retained_bytes = thumbnail_daily_bytes * RETENTION_DAYS
        event_profiles.append(
            {
                "events_per_day": daily_events,
                "average_events_per_second": _round(daily_events / 86400, 4),
                "peak_5x_events_per_second": _round(daily_events / 86400 * 5, 4),
                "peak_10x_events_per_second": _round(daily_events / 86400 * 10, 4),
                "bytes_per_event": bytes_per_event,
                "daily_event_storage_bytes": daily_bytes,
                "daily_event_storage_gb": _round(daily_bytes / BYTES_PER_GB_DECIMAL, 3),
                "retained_event_storage_bytes": retained_bytes,
                "retained_event_storage_gib": _round(retained_bytes / BYTES_PER_GIB, 3),
                "provisioned_event_storage_bytes": provisioned_bytes,
                "provisioned_event_storage_gib": _round(
                    provisioned_bytes / BYTES_PER_GIB, 3
                ),
                "design_retained_event_storage_bytes": design_retained_bytes,
                "deviation_from_design_percent": _round(
                    (retained_bytes - design_retained_bytes)
                    / design_retained_bytes
                    * 100,
                    3,
                ),
                "thumbnail_daily_storage_gb": _round(
                    thumbnail_daily_bytes / BYTES_PER_GB_DECIMAL, 3
                ),
                "thumbnail_retained_storage_tb": _round(
                    thumbnail_retained_bytes / BYTES_PER_TB_DECIMAL, 3
                ),
            }
        )

    recording_total_raw = recording_per_camera_raw * scenario.cameras
    recording_total_provisioned = recording_per_camera_provisioned * scenario.cameras
    design_recording_total_raw = design_recording_per_camera_raw * scenario.cameras
    edge_hot_cache_raw = (
        _recording_bytes_per_camera(RECORDING_BITRATE_MBPS, EDGE_HOT_CACHE_DAYS)
        * scenario.cameras
    )
    return {
        "assumptions": {
            "retention_days": RETENTION_DAYS,
            "vector_dimensions": VECTOR_DIMENSIONS,
            "float_bytes": 4,
            "modalities": 2,
            "metadata_bytes_per_record": METADATA_BYTES_PER_RECORD,
            "write_amplification": WRITE_AMPLIFICATION,
            "provisioning_reserve_ratio": 0.3,
            "recording_bitrate_mbps": RECORDING_BITRATE_MBPS,
            "thumbnail_bytes_per_event": 100 * 1024,
            "edge_hot_cache_days": EDGE_HOT_CACHE_DAYS,
        },
        "event_profiles": event_profiles,
        "recording": {
            "cameras": scenario.cameras,
            "per_camera_daily_gb": _round(
                recording_per_camera_raw / RETENTION_DAYS / BYTES_PER_GB_DECIMAL, 3
            ),
            "per_camera_retained_tb": _round(
                recording_per_camera_raw / BYTES_PER_TB_DECIMAL, 3
            ),
            "per_camera_provisioned_tb": _round(
                recording_per_camera_provisioned / BYTES_PER_TB_DECIMAL, 3
            ),
            "cluster_daily_gb": _round(
                recording_total_raw / RETENTION_DAYS / BYTES_PER_GB_DECIMAL, 3
            ),
            "cluster_retained_tb": _round(
                recording_total_raw / BYTES_PER_TB_DECIMAL, 3
            ),
            "cluster_provisioned_tb": _round(
                recording_total_provisioned / BYTES_PER_TB_DECIMAL, 3
            ),
            "edge_hot_cache_cluster_raw_tb": _round(
                edge_hot_cache_raw / BYTES_PER_TB_DECIMAL, 3
            ),
            "design_cluster_retained_tb": _round(
                design_recording_total_raw / BYTES_PER_TB_DECIMAL, 3
            ),
            "deviation_from_design_percent": _round(recording_deviation, 3),
        },
        "deviations_from_design": [
            {
                "dimension": "vector_dimensions",
                "design": DESIGN_VECTOR_DIMENSIONS,
                "implementation_baseline": VECTOR_DIMENSIONS,
                "deviation_percent": _round(vector_dimension_deviation, 3),
                "explanation": (
                    "Scale baseline uses 512-dimensional float32 vectors; design "
                    "baseline assumed 768 dimensions."
                ),
            },
            {
                "dimension": "event_storage_bytes_per_event",
                "design": design_bytes_per_event,
                "implementation_baseline": bytes_per_event,
                "deviation_percent": _round(event_storage_deviation, 3),
                "explanation": (
                    "512-dim dual-modality vectors plus 512 byte metadata per record "
                    "and 1.25 write amplification produce 6400 bytes per event."
                ),
            },
            {
                "dimension": "recording_bitrate_mbps",
                "design": DESIGN_RECORDING_BITRATE_MBPS,
                "implementation_baseline": RECORDING_BITRATE_MBPS,
                "deviation_percent": _round(recording_deviation, 3),
                "explanation": (
                    "Capacity baseline uses 4 Mbps 1080p recording streams; design "
                    "planning assumed 2 Mbps."
                ),
            },
        ],
    }


def _node_plan(scenario: CapacityScenario) -> list[dict[str, Any]]:
    nodes_per_site = max(1, scenario.nodes // scenario.sites)
    gpu_nodes_per_site = max(1, (nodes_per_site + 1) // 2)
    nodes: list[dict[str, Any]] = []
    for index in range(scenario.nodes):
        site_index = index % scenario.sites
        node_index = index // scenario.sites
        capability = "gpu" if node_index < gpu_nodes_per_site else "npu"
        nodes.append(
            {
                "node_id": f"edge-{index + 1}",
                "site_id": f"site-{site_index + 1}",
                "capability": capability,
            }
        )
    return nodes


def run_scheduler_validation(
    scenario: CapacityScenario,
    events_per_day: int,
) -> dict[str, Any]:
    """Place all synthetic cameras across edge nodes with capacity-aware scheduling."""
    nodes = _node_plan(scenario)
    sites = sorted({node["site_id"] for node in nodes})
    usable_fraction = 0.7
    recording_bytes = _recording_bytes_per_camera(RECORDING_BITRATE_MBPS)
    event_bytes_per_camera = (
        events_per_day
        / scenario.cameras
        * _bytes_per_event(VECTOR_DIMENSIONS)
        * RETENTION_DAYS
    )
    storage_per_camera = recording_bytes + event_bytes_per_camera
    capacity = NodeCapacity(
        max_cameras=100,
        max_event_rate=200.0,
        max_embedding_rate=250.0,
        max_storage_bytes=int(400 * BYTES_PER_TB_DECIMAL),
        max_accelerator_slots=100,
        reserved_ratio=0.3,
    )
    usages: dict[str, NodeUsage] = {node["node_id"]: NodeUsage() for node in nodes}
    scheduler = CapacityAwareScheduler()
    samples_ms: list[float] = []
    accepted = 0
    rejected_reasons: dict[str, int] = {}
    assignment_counts: dict[str, int] = {node["node_id"]: 0 for node in nodes}
    camera_events_per_second = events_per_day / scenario.cameras / 86400
    embedding_rate_per_camera = camera_events_per_second * 2

    for camera_index in range(scenario.cameras):
        site_id = sites[camera_index % len(sites)]
        site_cameras = sum(
            1
            for index in range(camera_index, scenario.cameras, len(sites))
            if index == camera_index
        )
        del site_cameras
        local_index = camera_index // len(sites)
        capability = "gpu" if local_index % 2 == 0 else "npu"
        demand = CameraDemand(
            camera_id=f"camera-{camera_index + 1}",
            site_id=site_id,
            required_capabilities=frozenset({capability}),
            camera_slots=1,
            event_rate=camera_events_per_second,
            embedding_rate=embedding_rate_per_camera,
            storage_bytes=int(storage_per_camera),
            accelerator_slots=1,
        )
        candidates = [
            NodeCandidate(
                node_id=node["node_id"],
                site_id=node["site_id"],
                capabilities=frozenset({node["capability"]}),
                capacity=capacity,
                usage=usages[node["node_id"]],
                healthy=True,
            )
            for node in nodes
        ]
        started = time.perf_counter()
        decision = scheduler.select_node(demand, candidates)
        samples_ms.append((time.perf_counter() - started) * 1000.0)
        if decision.accepted and decision.node_id is not None:
            accepted += 1
            node_id = decision.node_id
            assignment_counts[node_id] += 1
            current = usages[node_id]
            usages[node_id] = NodeUsage(
                cameras=current.cameras + demand.camera_slots,
                event_rate=current.event_rate + demand.event_rate,
                embedding_rate=current.embedding_rate + demand.embedding_rate,
                storage_bytes=current.storage_bytes + demand.storage_bytes,
                accelerator_slots=current.accelerator_slots + demand.accelerator_slots,
            )
        else:
            reason = decision.reason.value
            rejected_reasons[reason] = rejected_reasons.get(reason, 0) + 1

    counts = list(assignment_counts.values())
    total_usable_camera_capacity = len(nodes) * capacity.max_cameras * usable_fraction
    return {
        "events_per_day": events_per_day,
        "nodes": len(nodes),
        "sites": len(sites),
        "capabilities": {
            "gpu_nodes": sum(1 for node in nodes if node["capability"] == "gpu"),
            "npu_nodes": sum(1 for node in nodes if node["capability"] == "npu"),
        },
        "cameras": scenario.cameras,
        "accepted": accepted,
        "rejected": scenario.cameras - accepted,
        "rejected_reasons": rejected_reasons,
        "cameras_per_node": {
            "min": min(counts) if counts else 0,
            "max": max(counts) if counts else 0,
            "average": _round(sum(counts) / len(counts), 3) if counts else 0.0,
        },
        "node_utilization": {
            "camera_capacity_utilization_percent": _round(
                scenario.cameras / (len(nodes) * capacity.max_cameras) * 100, 3
            ),
            "usable_camera_capacity_percent": _round(
                scenario.cameras / total_usable_camera_capacity * 100, 3
            ),
            "accelerator_slot_utilization_percent": _round(
                scenario.cameras / (len(nodes) * capacity.max_accelerator_slots) * 100,
                3,
            ),
            "storage_utilization_percent": _round(
                sum(usage.storage_bytes for usage in usages.values())
                / (len(nodes) * capacity.max_storage_bytes)
                * 100,
                3,
            ),
            "max_event_rate_utilization_percent": _round(
                max(usage.event_rate for usage in usages.values())
                / capacity.max_event_rate
                * 100,
                3,
            ),
            "max_embedding_rate_utilization_percent": _round(
                max(usage.embedding_rate for usage in usages.values())
                / capacity.max_embedding_rate
                * 100,
                3,
            ),
        },
        "placement_latency": _latency_summary(samples_ms),
    }


def run_ingest_validation(scenario: CapacityScenario) -> dict[str, Any]:
    ingestor = IdempotentBatchIngestor(":memory:")
    try:
        items = [
            {
                "item_id": f"item-{index}",
                "idempotency_key": f"key-{index}",
                "kind": "event",
                "payload": {
                    "event_id": f"event-{index}",
                    "camera": f"camera-{index % scenario.cameras + 1}",
                    "label": "person",
                    "score": 0.9,
                },
                "sequence": index,
            }
            for index in range(scenario.ingest_items)
        ]
        batch_size = max(1, scenario.ingest_batch_size)
        samples_ms: list[float] = []
        applied = duplicates = failed = 0
        acknowledged = 0
        first_batch = items[:batch_size]
        cpu_started = time.process_time()
        wall_started = time.perf_counter()
        for start in range(0, len(items), batch_size):
            batch = items[start : start + batch_size]
            batch_index = start // batch_size
            node_id = f"edge-{batch_index % scenario.nodes + 1}"
            step_started = time.perf_counter()
            result = ingestor.ingest_batch(
                node_id,
                batch,
                batch_id=f"batch-{batch_index}",
                now=1000.0 + batch_index,
            )
            samples_ms.append((time.perf_counter() - step_started) * 1000.0)
            applied += result.applied
            duplicates += result.duplicates
            failed += result.failed
            acknowledged += len(result.acknowledged_item_ids)
        replay = ingestor.ingest_batch(
            "edge-1",
            first_batch,
            batch_id="batch-duplicate-replay",
            now=2000.0,
        )
        wall_seconds = time.perf_counter() - wall_started
        cpu_seconds = time.process_time() - cpu_started
        store_stats = ingestor.stats().to_dict()
    finally:
        ingestor.close()

    return {
        "items": len(items),
        "batch_size": batch_size,
        "batch_count": len(samples_ms),
        "applied": applied,
        "duplicates": duplicates,
        "failed": failed,
        "acknowledged": acknowledged,
        "duplicate_replay": {
            "items": len(first_batch),
            "duplicates": replay.duplicates,
            "applied": replay.applied,
            "acknowledged": replay.acknowledged,
        },
        "throughput_items_per_second": _round(len(items) / wall_seconds, 3)
        if wall_seconds > 0
        else 0.0,
        "wall_seconds": _round(wall_seconds),
        "batch_latency": _latency_summary(samples_ms),
        "cpu_seconds": _round(cpu_seconds),
        "process_cpu_percent": _round(
            cpu_seconds / wall_seconds * 100 if wall_seconds > 0 else 0.0, 3
        ),
        "store_stats": store_stats,
    }


def run_media_index_validation(scenario: CapacityScenario) -> dict[str, Any]:
    locator = SqliteMediaLocator(":memory:")
    try:
        put_samples: list[float] = []
        get_samples: list[float] = []
        query_samples: list[float] = []
        list_samples: list[float] = []
        authorized = 0
        for index in range(scenario.media_items):
            camera_id = f"camera-{index % scenario.cameras + 1}"
            node_id = f"edge-{index % scenario.nodes + 1}"
            location = MediaLocation(
                media_id=f"recording:{index}",
                event_id=f"event-{index}",
                camera_id=camera_id,
                kind="recording",
                node_id=node_id,
                uri=f"https://{node_id}.local/media/recording-{index}.mp4",
                available=True,
            )
            started = time.perf_counter()
            locator.put(location)
            put_samples.append((time.perf_counter() - started) * 1000.0)

        sample_count = min(scenario.media_items, max(1, scenario.media_samples))
        for index in range(sample_count):
            camera_id = f"camera-{index % scenario.cameras + 1}"
            media_id = f"recording:{index}"
            started = time.perf_counter()
            found = locator.get(media_id)
            get_samples.append((time.perf_counter() - started) * 1000.0)
            if found is None:
                raise RuntimeError(f"media index lookup failed for {media_id}")
            started = time.perf_counter()
            decision = locator.query_playback(
                media_id,
                "viewer",
                CameraAccessPolicy([camera_id]),
                ttl_seconds=300,
                now=1000.0,
            )
            query_samples.append((time.perf_counter() - started) * 1000.0)
            if decision.authorized:
                authorized += 1
            started = time.perf_counter()
            matches = locator.list_locations(event_id=f"event-{index}")
            list_samples.append((time.perf_counter() - started) * 1000.0)
            if len(matches) != 1:
                raise RuntimeError(f"media index event query failed for event-{index}")
    finally:
        locator.close()

    return {
        "locations": scenario.media_items,
        "put": _latency_summary(put_samples),
        "get": _latency_summary(get_samples),
        "query_playback": _latency_summary(query_samples),
        "list_locations": _latency_summary(list_samples),
        "authorized_playback_queries": authorized,
    }


class SyntheticEventSource(BackfillEventSource):
    def __init__(self, events: list[BackfillEvent]) -> None:
        self.events = events
        self.calls = 0

    def iter_events(
        self,
        camera_id: str,
        start_time: float,
        end_time: float,
        *,
        site_id: str = "default",
        before: tuple[float, str] | None = None,
        limit: int | None = None,
    ):
        self.calls += 1
        matching = [
            event
            for event in self.events
            if event.camera_id == camera_id
            and start_time <= event.start_time < end_time
        ]
        matching.sort(
            key=lambda event: (event.start_time, event.event_id), reverse=True
        )
        if before is not None:
            before_time, before_id = before
            matching = [
                event
                for event in matching
                if event.start_time < before_time
                or (event.start_time == before_time and event.event_id < before_id)
            ]
        if limit is not None:
            matching = matching[:limit]
        for event in matching:
            yield BackfillEvent(
                event_id=event.event_id,
                camera_id=event.camera_id,
                site_id=site_id,
                start_time=event.start_time,
                label=event.label,
                attributes=event.attributes,
                thumbnail=event.thumbnail,
                description=event.description,
            )


class SyntheticEmbedder(BackfillEmbedder):
    def __init__(self, dimensions: int = VECTOR_DIMENSIONS) -> None:
        self.dimensions = dimensions
        self.calls = 0

    def _embed(self, seed: int) -> tuple[float, ...]:
        self.calls += 1
        base = ((seed % 17) + 1) / 100.0
        return tuple((base + (index % 13) / 1000.0) for index in range(self.dimensions))

    def embed_thumbnail(
        self, event: BackfillEvent, thumbnail: bytes
    ) -> tuple[float, ...]:
        del thumbnail
        return self._embed(event.start_time)

    def embed_description(
        self, event: BackfillEvent, description: str
    ) -> tuple[float, ...]:
        del description
        return self._embed(event.start_time + 1.0)


def run_backfill_validation(scenario: CapacityScenario) -> dict[str, Any]:
    now = 1_700_000_000.0
    events: list[BackfillEvent] = []
    for index in range(scenario.backfill_events):
        camera_id = f"camera-{index % scenario.backfill_cameras + 1}"
        events.append(
            BackfillEvent(
                event_id=f"event-{index}",
                camera_id=camera_id,
                start_time=now - 60.0 - index * 30.0,
                site_id="site-1",
                label="person",
                attributes={"zone": "front"},
                thumbnail=b"thumbnail-bytes",
                description="person near the front door",
            )
        )
    source = SyntheticEventSource(events)
    embedder = SyntheticEmbedder(VECTOR_DIMENSIONS)
    store = SqliteVectorStore(":memory:")
    model = ModelVersion("embedding", "1", VECTOR_DIMENSIONS, "prep-1")
    targets = [
        BackfillCameraTarget(
            camera_id=f"camera-{index + 1}",
            site_id="site-1",
            retention_days=RETENTION_DAYS,
        )
        for index in range(scenario.backfill_cameras)
    ]
    engine = VectorBackfillEngine(
        source,
        store,
        embedder,
        model,
        checkpoint_store=MemoryBackfillCheckpointStore(),
        checkpoint_key=f"capacity-{scenario.name}",
        shard_seconds=30 * 86400,
    )
    cpu_started = time.process_time()
    started = time.perf_counter()
    try:
        result = engine.run(targets=targets, now=now)
        wall_seconds = time.perf_counter() - started
        cpu_seconds = time.process_time() - cpu_started
        thumbnail_count = store.count(model=model, modality="thumbnail")
        description_count = store.count(model=model, modality="description")
    finally:
        store.close()

    embedded = result.total_embedded_thumbnails + result.total_embedded_descriptions
    average_dual_embeds = 1_000_000 / 86400 * 2
    return {
        "events": scenario.backfill_events,
        "cameras": scenario.backfill_cameras,
        "embedded_embeddings": embedded,
        "thumbnail_vectors": thumbnail_count,
        "description_vectors": description_count,
        "throughput_embeddings_per_second": _round(embedded / wall_seconds, 3)
        if wall_seconds > 0
        else 0.0,
        "events_per_second": _round(result.total_processed_events / wall_seconds, 3)
        if wall_seconds > 0
        else 0.0,
        "wall_seconds": _round(wall_seconds),
        "cpu_seconds": _round(cpu_seconds),
        "process_cpu_percent": _round(
            cpu_seconds / wall_seconds * 100 if wall_seconds > 0 else 0.0, 3
        ),
        "result": result.to_dict(),
        "ninety_day_1m_per_day_projection": {
            "events": 90_000_000,
            "embeddings_dual_modality": 180_000_000,
            "average_embeddings_per_second": _round(average_dual_embeds, 4),
            "estimated_days_at_500_embeddings_per_second": _round(
                180_000_000 / 500 / 86400, 3
            ),
            "estimated_days_at_1000_embeddings_per_second": _round(
                180_000_000 / 1000 / 86400, 3
            ),
        },
    }


def collect_report(scenario: CapacityScenario) -> dict[str, Any]:
    started_wall = time.perf_counter()
    started_cpu = time.process_time()
    environment = _environment()
    scheduler_profiles = [
        run_scheduler_validation(scenario, daily_events)
        for daily_events in scenario.event_profiles
    ]
    ingest = run_ingest_validation(scenario)
    media_index = run_media_index_validation(scenario)
    backfill = run_backfill_validation(scenario)
    storage = storage_projection(scenario)
    wall_seconds = time.perf_counter() - started_wall
    cpu_seconds = time.process_time() - started_cpu
    environment_end = _environment()
    environment["load_average_end"] = environment_end["load_average"]
    return {
        "report": "scale-capacity-validation",
        "version": 1,
        "preset": scenario.name,
        "seed": DEFAULT_SEED,
        "environment": environment,
        "resource_usage": {
            "wall_seconds": _round(wall_seconds),
            "process_cpu_seconds": _round(cpu_seconds),
            "process_cpu_utilization_percent": _round(
                cpu_seconds / wall_seconds * 100 if wall_seconds > 0 else 0.0, 3
            ),
            "cpu_count": environment["cpu_count"],
            "gpu": environment["gpu"],
            "npu": environment["npu"],
            "planned_accelerator_slots": {"gpu": 8, "npu": 8},
            "note": (
                "GPU and NPU utilization is reported when a physical accelerator "
                "is detected; otherwise it is null and the scheduler uses logical "
                "gpu/npu capability slots."
            ),
        },
        "scheduler": {
            "nodes": scenario.nodes,
            "sites": scenario.sites,
            "profiles": scheduler_profiles,
        },
        "ingest": ingest,
        "media_index": media_index,
        "vector_backfill": backfill,
        "storage": storage,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", choices=sorted(PRESETS), default="test")
    parser.add_argument("--output", help="Optional JSON report output path.")
    args = parser.parse_args(argv)
    report = collect_report(PRESETS[args.preset])
    serialized = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(serialized + "\n", encoding="utf-8")
    else:
        print(serialized)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
