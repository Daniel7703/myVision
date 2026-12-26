"""Aggregated capacity, retention, and runtime metrics by node, site, and camera."""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any, cast

from peewee import OperationalError, fn

from myVision.config import FrigateConfig
from myVision.models import Event, EventVector, Recordings
from myVision.scale.config_policy import ConfigPolicyResolver
from myVision.scale.leases import LeaseState
from myVision.scale.node_registry import NodeRegistry, NodeStatus
from myVision.scale.ownership import OwnershipCoordinator
from myVision.scale.scheduler import (
    CameraDemand,
    NodeCapacity,
    NodeUsage,
    budget_to_node_capacity,
    build_node_candidates,
    capacity_violations,
    headroom_violations,
)

DEFAULT_METRICS_WINDOW_SECONDS = 3600.0
BYTES_PER_MEBIBYTE = 1024 * 1024
SECONDS_PER_DAY = 86400.0
VECTOR_INDEX_OVERHEAD_BYTES = 64


class CapacityMetricsError(ValueError):
    """Base error for capacity metrics query validation."""


class UnknownCapacityScopeError(CapacityMetricsError):
    """Raised when a requested node, site, or camera does not exist."""


def _validate_window_seconds(value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise CapacityMetricsError("window_seconds must be a positive finite number")
    return float(value)


def _default_retention_days(config: FrigateConfig) -> int:
    policy = getattr(config, "retention_policy", None)
    if policy is None:
        return 90
    resolved = getattr(policy, "resolved_days", None)
    if callable(resolved):
        value = resolved()
        if isinstance(value, int):
            return value
    return 90


def _lookup_number(
    data: Mapping[str, Any],
    paths: Sequence[tuple[str, ...]],
) -> float | None:
    for path in paths:
        current: object = data
        found = True
        for key in path:
            if not isinstance(current, Mapping) or key not in current:
                found = False
                break
            current = current[key]
        if not found or isinstance(current, bool):
            continue
        if isinstance(current, (int, float)):
            numeric = float(current)
            if math.isfinite(numeric):
                return numeric
    return None


def _lookup_non_negative(
    data: Mapping[str, Any],
    paths: Sequence[tuple[str, ...]],
) -> float | None:
    value = _lookup_number(data, paths)
    if value is None or value < 0:
        return None
    return value


def _lookup_utilization(
    data: Mapping[str, Any],
    paths: Sequence[tuple[str, ...]],
) -> float:
    value = _lookup_number(data, paths)
    if value is None or value < 0:
        return 0.0
    if 1 < value <= 100:
        value = value / 100.0
    return max(0.0, min(1.0, value))


def _vector_table_available() -> bool:
    database = EventVector._meta.database
    try:
        tables = database.get_tables()
    except OperationalError:
        return False
    return EventVector._meta.table_name in tables


def _camera_db_aggregates(
    window_start: float,
) -> tuple[
    dict[str, int], dict[str, float], dict[str, float], dict[str, int], dict[str, int]
]:
    event_counts: dict[str, int] = {}
    total_recording_mb: dict[str, float] = {}
    recent_recording_mb: dict[str, float] = {}
    vector_counts: dict[str, int] = {}
    vector_bytes: dict[str, int] = {}

    event_rows = cast(
        list[dict[str, Any]],
        list(
            Event.select(
                Event.camera.alias("camera"),
                fn.COUNT(Event.id).alias("count"),
            )
            .where(Event.start_time >= window_start)
            .group_by(Event.camera)
            .dicts()
        ),
    )
    for row in event_rows:
        camera = row.get("camera")
        if isinstance(camera, str):
            event_counts[camera] = int(row.get("count") or 0)

    recording_rows = cast(
        list[dict[str, Any]],
        list(
            Recordings.select(
                Recordings.camera.alias("camera"),
                fn.SUM(Recordings.segment_size).alias("size"),
            )
            .group_by(Recordings.camera)
            .dicts()
        ),
    )
    for row in recording_rows:
        camera = row.get("camera")
        if isinstance(camera, str):
            total_recording_mb[camera] = float(row.get("size") or 0.0)

    recent_rows = cast(
        list[dict[str, Any]],
        list(
            Recordings.select(
                Recordings.camera.alias("camera"),
                fn.SUM(Recordings.segment_size).alias("size"),
            )
            .where(Recordings.start_time >= window_start)
            .group_by(Recordings.camera)
            .dicts()
        ),
    )
    for row in recent_rows:
        camera = row.get("camera")
        if isinstance(camera, str):
            recent_recording_mb[camera] = float(row.get("size") or 0.0)

    if _vector_table_available():
        vector_rows = cast(
            list[dict[str, Any]],
            list(
                EventVector.select(
                    EventVector.camera_id.alias("camera"),
                    fn.COUNT(EventVector.event_id).alias("count"),
                    fn.SUM(fn.LENGTH(EventVector.embedding)).alias("size"),
                )
                .group_by(EventVector.camera_id)
                .dicts()
            ),
        )
        for row in vector_rows:
            camera = row.get("camera")
            if isinstance(camera, str):
                vector_counts[camera] = int(row.get("count") or 0)
                vector_bytes[camera] = int(row.get("size") or 0)

    return (
        event_counts,
        total_recording_mb,
        recent_recording_mb,
        vector_counts,
        vector_bytes,
    )


def _capacity_payload(
    capacity: NodeCapacity,
    usage: NodeUsage,
    site_id: str | None,
) -> dict[str, Any]:
    demand = CameraDemand(
        camera_id="__capacity__", site_id=site_id or "", camera_slots=0
    )
    hard = capacity_violations(capacity, usage, demand)
    headroom_violations_found = headroom_violations(capacity, usage, demand)
    usable = 1.0 - capacity.reserved_ratio
    return {
        "capacity": asdict(capacity),
        "usage": asdict(usage),
        "capacity_headroom": {
            "cameras": max(0.0, capacity.max_cameras * usable - usage.cameras),
            "event_rate": max(0.0, capacity.max_event_rate * usable - usage.event_rate),
            "embedding_rate": max(
                0.0, capacity.max_embedding_rate * usable - usage.embedding_rate
            ),
            "storage_bytes": max(
                0.0, capacity.max_storage_bytes * usable - usage.storage_bytes
            ),
            "accelerator_slots": max(
                0.0,
                capacity.max_accelerator_slots * usable - usage.accelerator_slots,
            ),
            "reserved_ratio": capacity.reserved_ratio,
        },
        "capacity_violations": list(hard),
        "hard_violations": list(hard),
        "headroom_violations": list(headroom_violations_found),
        "within_capacity": not hard,
        "has_headroom": not headroom_violations_found,
    }


def _aggregate_retention(
    *,
    recording_storage_bytes: float,
    storage_growth_bytes_per_day: float,
    vector_index_bytes: int,
    retention_target_days: int,
) -> dict[str, Any]:
    storage_bytes = recording_storage_bytes + vector_index_bytes
    if storage_growth_bytes_per_day > 0:
        estimated_retention_days = storage_bytes / storage_growth_bytes_per_day
    else:
        estimated_retention_days = float(retention_target_days)
    return {
        "storage_bytes": storage_bytes,
        "estimated_retention_days": estimated_retention_days,
        "required_storage_bytes": int(
            round(storage_growth_bytes_per_day * retention_target_days)
        ),
    }


def _attach_alerts(payload: dict[str, Any], alerts: Sequence[dict[str, Any]]) -> None:
    payload["alerts"] = list(alerts)
    payload["alert_count"] = len(alerts)
    payload["has_alerts"] = bool(alerts)


def _evaluate_scope_alerts(
    scope: str,
    payload: Mapping[str, Any],
    thresholds: Mapping[str, Any],
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if scope == "node":
        identifier = str(payload["node_id"])
    elif scope == "site":
        identifier = str(payload["site_id"])
    else:
        identifier = str(payload["camera_id"])
    site_id = payload.get("site_id")
    node_id = payload.get("node_id")
    camera_id = payload.get("camera_id")
    if scope == "node":
        affected_nodes = [identifier]
    elif scope == "camera":
        affected_nodes = [node_id] if isinstance(node_id, str) else []
    else:
        affected_nodes = [
            str(item) for item in payload.get("node_ids", []) if isinstance(item, str)
        ]
    affected_site = site_id if isinstance(site_id, str) else None

    def add_alert(
        alert_type: str,
        metric: str,
        current: float,
        threshold: float,
        unit: str,
        message: str,
        severity: str = "warning",
        dimension: str | None = None,
    ) -> None:
        events.append(
            {
                "alert_id": f"{scope}:{identifier}:{alert_type}",
                "type": alert_type,
                "severity": severity,
                "scope": scope,
                "site_id": affected_site,
                "node_id": node_id if isinstance(node_id, str) else None,
                "camera_id": camera_id if isinstance(camera_id, str) else None,
                "metric": metric,
                "current": float(current),
                "threshold": float(threshold),
                "unit": unit,
                "dimension": dimension,
                "message": message,
                "affected_node_ids": list(affected_nodes),
                "affected_site_id": affected_site,
            }
        )

    event_threshold = thresholds.get("event_rate")
    if isinstance(event_threshold, (int, float)) and not isinstance(
        event_threshold, bool
    ):
        current_rate = float(payload.get("event_rate", 0.0) or 0.0)
        if current_rate > float(event_threshold):
            add_alert(
                "event_rate_exceeded",
                "event_rate",
                current_rate,
                float(event_threshold),
                "events_per_second",
                f"{scope} {identifier} event rate exceeds configured threshold",
            )

    ratio_threshold = thresholds.get("capacity_ratio")
    capacity = payload.get("capacity")
    usage = payload.get("usage")
    if (
        isinstance(ratio_threshold, (int, float))
        and not isinstance(ratio_threshold, bool)
        and isinstance(capacity, Mapping)
        and isinstance(usage, Mapping)
    ):
        max_ratio = 0.0
        max_dimension: str | None = None
        dimension_pairs = (
            ("cameras", "max_cameras"),
            ("event_rate", "max_event_rate"),
            ("embedding_rate", "max_embedding_rate"),
            ("storage_bytes", "max_storage_bytes"),
            ("accelerator_slots", "max_accelerator_slots"),
        )
        for dimension, capacity_key in dimension_pairs:
            limit_value = capacity.get(capacity_key)
            used_value = usage.get(dimension)
            if not isinstance(limit_value, (int, float)) or not isinstance(
                used_value, (int, float)
            ):
                continue
            if limit_value <= 0:
                continue
            ratio = float(used_value) / float(limit_value)
            if ratio > max_ratio:
                max_ratio = ratio
                max_dimension = dimension
        if max_ratio > float(ratio_threshold):
            severity = (
                "critical"
                if max_ratio >= 1.0 or bool(payload.get("hard_violations"))
                else "warning"
            )
            add_alert(
                "capacity_ratio_exceeded",
                "capacity_ratio",
                max_ratio,
                float(ratio_threshold),
                "ratio",
                f"{scope} {identifier} capacity ratio exceeds configured threshold",
                severity=severity,
                dimension=max_dimension,
            )

    latency_threshold = thresholds.get("embedding_latency_ms")
    if isinstance(latency_threshold, (int, float)) and not isinstance(
        latency_threshold, bool
    ):
        latency = float(payload.get("embedding_latency_ms", 0.0) or 0.0)
        if latency > float(latency_threshold):
            add_alert(
                "embedding_latency_exceeded",
                "embedding_latency_ms",
                latency,
                float(latency_threshold),
                "milliseconds",
                f"{scope} {identifier} embedding latency exceeds configured threshold",
            )

    retention_threshold = thresholds.get("retention_warning_days")
    if isinstance(retention_threshold, (int, float)) and not isinstance(
        retention_threshold, bool
    ):
        estimated = float(payload.get("estimated_retention_days", 0.0) or 0.0)
        if estimated < float(retention_threshold):
            add_alert(
                "retention_below_target",
                "estimated_retention_days",
                estimated,
                float(retention_threshold),
                "days",
                f"{scope} {identifier} estimated retention is below configured threshold",
            )
    return events


def _average(values: Sequence[float | None]) -> float:
    present = [value for value in values if value is not None]
    if not present:
        return 0.0
    return sum(present) / len(present)


def _runtime_latency_ms(status: NodeStatus | None) -> float:
    if status is None:
        return 0.0
    runtime = status.runtime_status
    value = _lookup_non_negative(
        runtime,
        (
            ("embedding_latency_ms",),
            ("embedding_queue_latency_ms",),
            ("embedding", "latency_ms"),
            ("embedding", "queue_latency_ms"),
            ("backpressure", "embedding", "latency_ms"),
            ("backpressure", "embedding", "queue_latency_ms"),
        ),
    )
    return 0.0 if value is None else value


def _runtime_utilization(
    status: NodeStatus | None,
    paths: Sequence[tuple[str, ...]],
) -> float:
    if status is None:
        return 0.0
    return _lookup_utilization(status.runtime_status, paths)


def collect_capacity_metrics(
    config: FrigateConfig,
    *,
    node_registry: NodeRegistry,
    ownership_coordinator: OwnershipCoordinator,
    site_id: str | None = None,
    node_id: str | None = None,
    camera_id: str | None = None,
    window_seconds: float = DEFAULT_METRICS_WINDOW_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """Collect scoped node, site, and camera capacity metrics."""
    window = _validate_window_seconds(window_seconds)
    current_time = time.time() if now is None else float(now)
    if not math.isfinite(current_time) or current_time <= 0:
        raise CapacityMetricsError("now must be a positive finite number")
    window_start = current_time - window

    known_sites = set(config.sites)
    for node_config in config.edge_nodes.values():
        if node_config.site is not None:
            known_sites.add(node_config.site)
    if site_id is not None and site_id not in known_sites:
        raise UnknownCapacityScopeError(f"Unknown site: {site_id}")
    if camera_id is not None and camera_id not in config.cameras:
        raise UnknownCapacityScopeError(f"Unknown camera: {camera_id}")
    if node_id is not None and node_id not in config.edge_nodes:
        raise UnknownCapacityScopeError(f"Unknown edge node: {node_id}")

    statuses = {status.node_id: status for status in node_registry.list_statuses()}
    candidates = build_node_candidates(
        config,
        usages=ownership_coordinator.node_usages(),
        node_registry=node_registry,
    )
    candidate_by_node = {candidate.node_id: candidate for candidate in candidates}
    resolver = ConfigPolicyResolver(config)
    default_retention = _default_retention_days(config)

    leases = ownership_coordinator.lease_manager.list_leases()
    camera_to_node: dict[str, str] = {}
    for lease in leases:
        if lease.state is LeaseState.ACTIVE:
            camera_to_node[lease.camera_id] = lease.node_id

    (
        event_counts,
        total_recording_mb,
        recent_recording_mb,
        vector_counts,
        vector_bytes,
    ) = _camera_db_aggregates(window_start)

    camera_sites: dict[str, str | None] = {}
    for configured_camera_id, camera_config in config.cameras.items():
        camera_sites[configured_camera_id] = getattr(camera_config, "site", None)

    node_camera_ids: dict[str, set[str]] = {key: set() for key in config.edge_nodes}
    for configured_camera_id, lease_node_id in camera_to_node.items():
        if configured_camera_id in config.cameras and lease_node_id in node_camera_ids:
            node_camera_ids[lease_node_id].add(configured_camera_id)

    selected_camera_ids: list[str] = []
    for configured_camera_id in sorted(config.cameras):
        configured_site = camera_sites[configured_camera_id]
        assigned_node = camera_to_node.get(configured_camera_id)
        if site_id is not None and configured_site != site_id:
            continue
        if camera_id is not None and configured_camera_id != camera_id:
            continue
        if node_id is not None and assigned_node != node_id:
            continue
        selected_camera_ids.append(configured_camera_id)

    selected_node_ids: list[str] = []
    for configured_node_id in sorted(config.edge_nodes):
        node_site = config.edge_nodes[configured_node_id].site
        if site_id is not None and node_site != site_id:
            continue
        if node_id is not None and configured_node_id != node_id:
            continue
        if camera_id is not None:
            assigned = camera_to_node.get(camera_id)
            if assigned != configured_node_id:
                continue
        selected_node_ids.append(configured_node_id)

    selected_site_ids: list[str] = []
    if site_id is not None:
        selected_site_ids = [site_id]
    else:
        candidate_sites = set(known_sites)
        if node_id is not None:
            node_site = config.edge_nodes[node_id].site
            candidate_sites = {node_site} if node_site is not None else set()
        if camera_id is not None:
            camera_site = camera_sites.get(camera_id)
            candidate_sites = ({camera_site} if camera_site is not None else set()) & (
                {config.edge_nodes[node_id].site}
                if node_id is not None and config.edge_nodes[node_id].site is not None
                else candidate_sites
            )
        selected_site_ids = sorted(
            selected_site for selected_site in candidate_sites if selected_site
        )

    camera_metrics_by_id: dict[str, dict[str, Any]] = {}
    for configured_camera_id in selected_camera_ids:
        target_days = int(resolver.retention_days(configured_camera_id).value)
        events = event_counts.get(configured_camera_id, 0)
        recording_bytes = (
            total_recording_mb.get(configured_camera_id, 0.0) * BYTES_PER_MEBIBYTE
        )
        recent_bytes = (
            recent_recording_mb.get(configured_camera_id, 0.0) * BYTES_PER_MEBIBYTE
        )
        daily_growth = recent_bytes * SECONDS_PER_DAY / window
        vector_count = vector_counts.get(configured_camera_id, 0)
        embedding_bytes = vector_bytes.get(configured_camera_id, 0)
        vector_index_bytes = (
            embedding_bytes + vector_count * VECTOR_INDEX_OVERHEAD_BYTES
        )
        retention = _aggregate_retention(
            recording_storage_bytes=recording_bytes,
            storage_growth_bytes_per_day=daily_growth,
            vector_index_bytes=vector_index_bytes,
            retention_target_days=target_days,
        )
        assigned_node = camera_to_node.get(configured_camera_id)
        payload: dict[str, Any] = {
            "scope": "camera",
            "camera_id": configured_camera_id,
            "site_id": camera_sites.get(configured_camera_id),
            "node_id": assigned_node,
            "event_rate": events / window,
            "events_in_window": events,
            "window_seconds": window,
            "recording_storage_bytes": recording_bytes,
            "storage_growth_bytes_per_day": daily_growth,
            "vector_count": vector_count,
            "vector_embedding_bytes": embedding_bytes,
            "vector_index_bytes": vector_index_bytes,
            "retention_target_days": target_days,
            **retention,
        }
        camera_metrics_by_id[configured_camera_id] = payload

    node_metrics: list[dict[str, Any]] = []
    node_metrics_by_id: dict[str, dict[str, Any]] = {}
    status_by_node = statuses
    for configured_node_id in selected_node_ids:
        node_config = config.edge_nodes[configured_node_id]
        node_site = node_config.site
        status = status_by_node.get(configured_node_id)
        candidate = candidate_by_node.get(configured_node_id)
        assigned_cameras = sorted(
            camera_id_key
            for camera_id_key in node_camera_ids.get(configured_node_id, set())
            if camera_id_key in camera_metrics_by_id
        )
        assigned_metrics = [
            camera_metrics_by_id[camera_key] for camera_key in assigned_cameras
        ]
        events = sum(int(item["events_in_window"]) for item in assigned_metrics)
        event_rate = events / window
        recording_bytes = sum(
            float(item["recording_storage_bytes"]) for item in assigned_metrics
        )
        daily_growth = sum(
            float(item["storage_growth_bytes_per_day"]) for item in assigned_metrics
        )
        vector_count = sum(int(item["vector_count"]) for item in assigned_metrics)
        embedding_bytes = sum(
            int(item["vector_embedding_bytes"]) for item in assigned_metrics
        )
        vector_index_bytes = sum(
            int(item["vector_index_bytes"]) for item in assigned_metrics
        )
        target_days = (
            max(int(item["retention_target_days"]) for item in assigned_metrics)
            if assigned_metrics
            else default_retention
        )
        retention = _aggregate_retention(
            recording_storage_bytes=recording_bytes,
            storage_growth_bytes_per_day=daily_growth,
            vector_index_bytes=vector_index_bytes,
            retention_target_days=target_days,
        )
        runtime = {} if status is None else status.runtime_status
        runtime_embedding_rate = _lookup_non_negative(
            runtime,
            (
                ("embedding_rate",),
                ("embedding", "rate"),
                ("embedding", "tasks_per_second"),
            ),
        )
        runtime_accelerator_slots = _lookup_non_negative(
            runtime, (("accelerator_slots",),)
        )
        lease_usage = NodeUsage() if candidate is None else candidate.usage
        planning_usage = NodeUsage(
            cameras=max(len(assigned_cameras), lease_usage.cameras),
            event_rate=event_rate,
            embedding_rate=(
                lease_usage.embedding_rate
                if runtime_embedding_rate is None
                else runtime_embedding_rate
            ),
            storage_bytes=int(round(float(retention["storage_bytes"]))),
            accelerator_slots=(
                lease_usage.accelerator_slots
                if runtime_accelerator_slots is None
                else int(round(runtime_accelerator_slots))
            ),
        )
        capacity = (
            budget_to_node_capacity(node_config.capacity_budget)
            if candidate is None
            else candidate.capacity
        )
        capacity_fields = _capacity_payload(capacity, planning_usage, node_site)
        latency_ms = _runtime_latency_ms(status)
        embedding_pending = _lookup_non_negative(
            runtime,
            (
                ("embedding_pending_tasks",),
                ("embedding", "pending_tasks"),
                ("backpressure", "embedding", "pending_tasks"),
                ("backpressure", "embedding", "pending_count"),
            ),
        )
        embedding_rejections = _lookup_non_negative(
            runtime,
            (
                ("embedding_backpressure_rejections",),
                ("embedding", "backpressure_rejections"),
                ("backpressure", "embedding", "backpressure_rejections"),
                ("backpressure", "embedding", "rejections"),
            ),
        )
        node_payload: dict[str, Any] = {
            "scope": "node",
            "node_id": configured_node_id,
            "site_id": node_site,
            "camera_ids": assigned_cameras,
            "event_rate": event_rate,
            "events_in_window": events,
            "window_seconds": window,
            "recording_storage_bytes": recording_bytes,
            "storage_growth_bytes_per_day": daily_growth,
            "vector_count": vector_count,
            "vector_embedding_bytes": embedding_bytes,
            "vector_index_bytes": vector_index_bytes,
            "retention_target_days": target_days,
            **retention,
            **capacity_fields,
            "healthy": False if status is None else status.healthy,
            "degraded": False if status is None else status.degraded,
            "degraded_reasons": (
                [] if status is None else list(status.degraded_reasons)
            ),
            "cordoned": False if status is None else status.cordoned,
            "draining": False if status is None else status.draining,
            "embedding_latency_ms": latency_ms,
            "embedding_queue_latency_ms": latency_ms,
            "embedding_pending_tasks": (
                0 if embedding_pending is None else int(embedding_pending)
            ),
            "embedding_backpressure_rejections": (
                0 if embedding_rejections is None else int(embedding_rejections)
            ),
            "gpu_utilization": _runtime_utilization(
                status,
                (
                    ("gpu_utilization",),
                    ("gpu", "utilization"),
                    ("utilization", "gpu"),
                    ("accelerator", "gpu_utilization"),
                ),
            ),
            "npu_utilization": _runtime_utilization(
                status,
                (
                    ("npu_utilization",),
                    ("npu", "utilization"),
                    ("utilization", "npu"),
                    ("accelerator", "npu_utilization"),
                ),
            ),
            "disk_free_bytes": (None if status is None else status.disk_free_bytes),
            "storage_headroom_bytes": (
                None if status is None else status.storage_headroom_bytes
            ),
            "drop_counters": {} if status is None else dict(status.drop_counters),
        }
        _attach_alerts(
            node_payload,
            _evaluate_scope_alerts(
                "node",
                node_payload,
                resolver.capacity_alert_thresholds_for_site(node_site),
            ),
        )
        node_metrics.append(node_payload)
        node_metrics_by_id[configured_node_id] = node_payload

    for camera_payload in camera_metrics_by_id.values():
        camera_node = camera_payload["node_id"]
        camera_node_payload: dict[str, Any] | None = (
            None
            if not isinstance(camera_node, str)
            else node_metrics_by_id.get(camera_node)
        )
        if camera_node_payload is None:
            camera_payload["embedding_latency_ms"] = 0.0
            camera_payload["embedding_queue_latency_ms"] = 0.0
            camera_payload["gpu_utilization"] = 0.0
            camera_payload["npu_utilization"] = 0.0
            camera_payload["capacity_headroom"] = None
            camera_payload["within_capacity"] = True
            camera_payload["has_headroom"] = True
            continue
        for key in (
            "embedding_latency_ms",
            "embedding_queue_latency_ms",
            "gpu_utilization",
            "npu_utilization",
            "capacity_headroom",
            "within_capacity",
            "has_headroom",
        ):
            camera_payload[key] = camera_node_payload[key]

    for camera_key, camera_payload in camera_metrics_by_id.items():
        camera_site = camera_payload.get("site_id")
        _attach_alerts(
            camera_payload,
            _evaluate_scope_alerts(
                "camera",
                camera_payload,
                resolver.capacity_alert_thresholds_for_site(
                    camera_site if isinstance(camera_site, str) else None
                ),
            ),
        )

    site_metrics: list[dict[str, Any]] = []
    for selected_site_id in selected_site_ids:
        site_cameras = [
            payload
            for payload in camera_metrics_by_id.values()
            if payload["site_id"] == selected_site_id
        ]
        site_nodes = [
            payload
            for payload in node_metrics
            if payload["site_id"] == selected_site_id
        ]
        events = sum(int(item["events_in_window"]) for item in site_cameras)
        event_rate = events / window
        recording_bytes = sum(
            float(item["recording_storage_bytes"]) for item in site_cameras
        )
        daily_growth = sum(
            float(item["storage_growth_bytes_per_day"]) for item in site_cameras
        )
        vector_count = sum(int(item["vector_count"]) for item in site_cameras)
        embedding_bytes = sum(
            int(item["vector_embedding_bytes"]) for item in site_cameras
        )
        vector_index_bytes = sum(
            int(item["vector_index_bytes"]) for item in site_cameras
        )
        target_days = (
            max(int(item["retention_target_days"]) for item in site_cameras)
            if site_cameras
            else default_retention
        )
        retention = _aggregate_retention(
            recording_storage_bytes=recording_bytes,
            storage_growth_bytes_per_day=daily_growth,
            vector_index_bytes=vector_index_bytes,
            retention_target_days=target_days,
        )
        site_config = config.sites.get(selected_site_id)
        site_budget = None if site_config is None else site_config.capacity_budget
        site_capacity = budget_to_node_capacity(
            site_budget, base=config.capacity_budget
        )
        site_embedding_rate = sum(
            float(item["usage"]["embedding_rate"]) for item in site_nodes
        )
        site_accelerator_slots = sum(
            float(item["usage"]["accelerator_slots"]) for item in site_nodes
        )
        site_usage = NodeUsage(
            cameras=len(site_cameras),
            event_rate=event_rate,
            embedding_rate=site_embedding_rate,
            storage_bytes=int(round(float(retention["storage_bytes"]))),
            accelerator_slots=int(round(site_accelerator_slots)),
        )
        capacity_fields = _capacity_payload(site_capacity, site_usage, selected_site_id)
        site_payload = {
            "scope": "site",
            "site_id": selected_site_id,
            "node_ids": sorted(cast(str, item["node_id"]) for item in site_nodes),
            "node_count": len(site_nodes),
            "camera_ids": sorted(cast(str, item["camera_id"]) for item in site_cameras),
            "camera_count": len(site_cameras),
            "event_rate": event_rate,
            "events_in_window": events,
            "window_seconds": window,
            "recording_storage_bytes": recording_bytes,
            "storage_growth_bytes_per_day": daily_growth,
            "vector_count": vector_count,
            "vector_embedding_bytes": embedding_bytes,
            "vector_index_bytes": vector_index_bytes,
            "retention_target_days": target_days,
            **retention,
            **capacity_fields,
            "embedding_latency_ms": _average(
                [float(item["embedding_latency_ms"]) for item in site_nodes]
            ),
            "embedding_queue_latency_ms": _average(
                [float(item["embedding_queue_latency_ms"]) for item in site_nodes]
            ),
            "gpu_utilization": _average(
                [float(item["gpu_utilization"]) for item in site_nodes]
            ),
            "npu_utilization": _average(
                [float(item["npu_utilization"]) for item in site_nodes]
            ),
            "degraded_node_count": sum(1 for item in site_nodes if item["degraded"]),
        }
        _attach_alerts(
            site_payload,
            _evaluate_scope_alerts(
                "site",
                site_payload,
                resolver.capacity_alert_thresholds_for_site(selected_site_id),
            ),
        )
        site_metrics.append(site_payload)

    cameras = [camera_metrics_by_id[key] for key in sorted(camera_metrics_by_id)]
    summary_events = sum(int(item["events_in_window"]) for item in cameras)
    summary_recording_bytes = sum(
        float(item["recording_storage_bytes"]) for item in cameras
    )
    summary_daily_growth = sum(
        float(item["storage_growth_bytes_per_day"]) for item in cameras
    )
    summary_vector_count = sum(int(item["vector_count"]) for item in cameras)
    summary_embedding_bytes = sum(
        int(item["vector_embedding_bytes"]) for item in cameras
    )
    summary_vector_index_bytes = sum(
        int(item["vector_index_bytes"]) for item in cameras
    )
    summary_target = (
        max(int(item["retention_target_days"]) for item in cameras)
        if cameras
        else default_retention
    )
    summary_retention = _aggregate_retention(
        recording_storage_bytes=summary_recording_bytes,
        storage_growth_bytes_per_day=summary_daily_growth,
        vector_index_bytes=summary_vector_index_bytes,
        retention_target_days=summary_target,
    )
    all_alerts: list[dict[str, Any]] = []
    for payload in [*node_metrics, *site_metrics, *cameras]:
        raw_alerts = payload.get("alerts")
        if isinstance(raw_alerts, list):
            all_alerts.extend(item for item in raw_alerts if isinstance(item, dict))
    all_alerts.sort(key=lambda item: str(item.get("alert_id", "")))
    alerts_by_severity: dict[str, int] = {}
    for alert in all_alerts:
        severity = str(alert.get("severity", "warning"))
        alerts_by_severity[severity] = alerts_by_severity.get(severity, 0) + 1
    return {
        "filters": {
            "site_id": site_id,
            "node_id": node_id,
            "camera_id": camera_id,
            "window_seconds": window,
        },
        "generated_at": current_time,
        "nodes": node_metrics,
        "sites": site_metrics,
        "cameras": cameras,
        "alerts": all_alerts,
        "alert_count": len(all_alerts),
        "alerts_by_severity": alerts_by_severity,
        "summary": {
            "node_count": len(node_metrics),
            "site_count": len(site_metrics),
            "camera_count": len(cameras),
            "event_rate": summary_events / window,
            "events_in_window": summary_events,
            "recording_storage_bytes": summary_recording_bytes,
            "storage_growth_bytes_per_day": summary_daily_growth,
            "vector_count": summary_vector_count,
            "vector_embedding_bytes": summary_embedding_bytes,
            "vector_index_bytes": summary_vector_index_bytes,
            "retention_target_days": summary_target,
            **summary_retention,
            "embedding_latency_ms": _average(
                [float(item["embedding_latency_ms"]) for item in node_metrics]
            ),
            "gpu_utilization": _average(
                [float(item["gpu_utilization"]) for item in node_metrics]
            ),
            "npu_utilization": _average(
                [float(item["npu_utilization"]) for item in node_metrics]
            ),
            "within_capacity": all(
                bool(item["within_capacity"]) for item in node_metrics
            ),
            "has_headroom": all(bool(item["has_headroom"]) for item in node_metrics),
            "degraded_node_count": sum(1 for item in node_metrics if item["degraded"]),
        },
    }
