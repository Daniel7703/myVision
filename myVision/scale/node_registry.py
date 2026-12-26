"""Persistent edge node registry for identity, capabilities, and heartbeats."""

from __future__ import annotations

import copy
import json
import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class NodeRegistryError(RuntimeError):
    """Base error for node registry operations."""


class NodeRegistryClosedError(NodeRegistryError):
    """Raised when using a closed node registry."""


class InvalidNodeRegistrationError(NodeRegistryError, ValueError):
    """Raised when node identity or capability data is invalid."""


class NodeNotFoundError(NodeRegistryError):
    """Raised when a node identity is not registered."""


class NodeHealthState(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    STALE = "stale"
    UNHEALTHY = "unhealthy"


_CAPABILITY_FIELDS = frozenset(
    {
        "gpu",
        "npu",
        "embedding_models",
        "stream_capacity",
        "streams",
        "cpu_cores",
        "cpu",
        "memory_bytes",
        "memory",
        "disk_bytes",
        "disk",
        "network_mbps",
        "network",
        "features",
        "capabilities",
    }
)
_CAPACITY_KEYS = (
    "embedding_models",
    "stream_capacity",
    "streams",
    "cpu_cores",
    "cpu",
    "memory_bytes",
    "memory",
    "disk_bytes",
    "disk",
    "network_mbps",
    "network",
)
_PAYLOAD_CAPABILITY_FIELDS = (
    "gpu",
    "npu",
    "embedding_models",
    "stream_capacity",
    "streams",
    "cpu_cores",
    "cpu",
    "memory_bytes",
    "memory",
    "disk_bytes",
    "disk",
    "network_mbps",
    "network",
    "features",
)


def _validate_finite_float(
    value: object, name: str, minimum: float | None = None
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidNodeRegistrationError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise InvalidNodeRegistrationError(f"{name} must be finite")
    if minimum is not None and number < minimum:
        raise InvalidNodeRegistrationError(f"{name} must be at least {minimum}")
    return number


def _validate_int(value: object, name: str, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidNodeRegistrationError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise InvalidNodeRegistrationError(f"{name} must be at least {minimum}")
    return value


def _validate_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise InvalidNodeRegistrationError(f"{name} must be a boolean")
    return value


def _validate_label(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise InvalidNodeRegistrationError(f"{name} must be a string")
    normalized = value.strip()
    if not normalized:
        raise InvalidNodeRegistrationError(f"{name} must not be empty")
    if len(normalized) > 128:
        raise InvalidNodeRegistrationError(f"{name} is too long")
    return normalized


def _validate_label_collection(value: object, name: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise InvalidNodeRegistrationError(f"{name} must be a list of strings")
    items: list[str] = []
    for entry in value:
        items.append(_validate_label(entry, name))
    return tuple(sorted(set(items)))


def _validate_features(value: object) -> tuple[frozenset[str], bool, bool]:
    labels = _validate_label_collection(value, "features")
    gpu = False
    npu = False
    features: set[str] = set()
    for raw in labels:
        lowered = raw.lower()
        if lowered == "gpu":
            gpu = True
        elif lowered == "npu":
            npu = True
        else:
            features.add(raw)
    return frozenset(features), gpu, npu


@dataclass(frozen=True, slots=True)
class NodeCapabilities:
    """Structured and label-based capability advertisement for an edge node."""

    gpu: bool = False
    npu: bool = False
    embedding_models: tuple[str, ...] = ()
    stream_capacity: int = 0
    cpu_cores: float = 0.0
    memory_bytes: int = 0
    disk_bytes: int = 0
    network_mbps: float = 0.0
    features: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        gpu = _validate_bool(self.gpu, "gpu")
        npu = _validate_bool(self.npu, "npu")
        embedding_models = _validate_label_collection(
            self.embedding_models, "embedding_models"
        )
        stream_capacity = _validate_int(
            self.stream_capacity, "stream_capacity", minimum=0
        )
        cpu_cores = _validate_finite_float(self.cpu_cores, "cpu_cores", minimum=0.0)
        memory_bytes = _validate_int(self.memory_bytes, "memory_bytes", minimum=0)
        disk_bytes = _validate_int(self.disk_bytes, "disk_bytes", minimum=0)
        network_mbps = _validate_finite_float(
            self.network_mbps, "network_mbps", minimum=0.0
        )
        raw_features: object = self.features
        if isinstance(raw_features, (str, bytes)) or not isinstance(
            raw_features, Iterable
        ):
            raise InvalidNodeRegistrationError(
                "features must be a collection of strings"
            )
        validated_features = frozenset(
            _validate_label(item, "features") for item in raw_features
        )
        object.__setattr__(self, "gpu", gpu)
        object.__setattr__(self, "npu", npu)
        object.__setattr__(self, "embedding_models", embedding_models)
        object.__setattr__(self, "stream_capacity", stream_capacity)
        object.__setattr__(self, "cpu_cores", cpu_cores)
        object.__setattr__(self, "memory_bytes", memory_bytes)
        object.__setattr__(self, "disk_bytes", disk_bytes)
        object.__setattr__(self, "network_mbps", network_mbps)
        object.__setattr__(self, "features", validated_features)

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, Any] | Iterable[str] | None
    ) -> NodeCapabilities:
        """Build capabilities from a mapping or a list of capability labels."""
        if data is None:
            return cls()
        if not isinstance(data, Mapping):
            feature_labels, gpu, npu = _validate_features(data)
            return cls(gpu=gpu, npu=npu, features=feature_labels)

        unknown = set(data) - _CAPABILITY_FIELDS
        if unknown:
            names = ", ".join(sorted(str(key) for key in unknown))
            raise InvalidNodeRegistrationError(f"unknown capability fields: {names}")

        feature_set: set[str] = set()
        gpu = False
        npu = False

        if "features" in data:
            extra_features, feature_gpu, feature_npu = _validate_features(
                data["features"]
            )
            feature_set.update(extra_features)
            gpu = gpu or feature_gpu
            npu = npu or feature_npu
        if "capabilities" in data and data["capabilities"] is not None:
            extra_features, capability_gpu, capability_npu = _validate_features(
                data["capabilities"]
            )
            feature_set.update(extra_features)
            gpu = gpu or capability_gpu
            npu = npu or capability_npu

        if "gpu" in data:
            gpu = _validate_bool(data["gpu"], "gpu")
        if "npu" in data:
            npu = _validate_bool(data["npu"], "npu")

        embedding_models: tuple[str, ...] = ()
        if "embedding_models" in data:
            embedding_models = _validate_label_collection(
                data["embedding_models"], "embedding_models"
            )

        stream_capacity = 0
        for key in ("stream_capacity", "streams"):
            if key in data:
                stream_capacity = _validate_int(data[key], key, minimum=0)
                break

        cpu_cores = 0.0
        for key in ("cpu_cores", "cpu"):
            if key in data:
                cpu_cores = _validate_finite_float(data[key], key, minimum=0.0)
                break

        memory_bytes = 0
        for key in ("memory_bytes", "memory"):
            if key in data:
                memory_bytes = _validate_int(data[key], key, minimum=0)
                break

        disk_bytes = 0
        for key in ("disk_bytes", "disk"):
            if key in data:
                disk_bytes = _validate_int(data[key], key, minimum=0)
                break

        network_mbps = 0.0
        for key in ("network_mbps", "network"):
            if key in data:
                network_mbps = _validate_finite_float(data[key], key, minimum=0.0)
                break

        return cls(
            gpu=gpu,
            npu=npu,
            embedding_models=embedding_models,
            stream_capacity=stream_capacity,
            cpu_cores=cpu_cores,
            memory_bytes=memory_bytes,
            disk_bytes=disk_bytes,
            network_mbps=network_mbps,
            features=frozenset(feature_set),
        )

    def labels(self) -> frozenset[str]:
        """Return scheduler-facing capability labels."""
        labels = set(self.features)
        if self.gpu:
            labels.add("gpu")
        if self.npu:
            labels.add("npu")
        return frozenset(labels)

    def to_dict(self) -> dict[str, Any]:
        return {
            "gpu": self.gpu,
            "npu": self.npu,
            "embedding_models": list(self.embedding_models),
            "stream_capacity": self.stream_capacity,
            "cpu_cores": self.cpu_cores,
            "memory_bytes": self.memory_bytes,
            "disk_bytes": self.disk_bytes,
            "network_mbps": self.network_mbps,
            "features": sorted(self.features),
        }


def parse_capabilities_payload(payload: Mapping[str, Any]) -> NodeCapabilities:
    """Parse capabilities from an API registration or update payload."""
    if not isinstance(payload, Mapping):
        raise InvalidNodeRegistrationError("payload must be a mapping")
    capability_data: dict[str, Any] = {}

    raw_capabilities = payload.get("capabilities")
    if raw_capabilities is not None:
        if isinstance(raw_capabilities, Mapping):
            capability_data.update(raw_capabilities)
        elif isinstance(raw_capabilities, (str, bytes)) or not isinstance(
            raw_capabilities, Iterable
        ):
            raise InvalidNodeRegistrationError(
                "capabilities must be a mapping or list of labels"
            )
        else:
            capability_data["features"] = raw_capabilities

    raw_capacity = payload.get("capacity")
    if raw_capacity is not None:
        if not isinstance(raw_capacity, Mapping):
            raise InvalidNodeRegistrationError("capacity must be a mapping")
        for key in _CAPACITY_KEYS:
            if key in raw_capacity:
                capability_data[key] = raw_capacity[key]

    for key in _PAYLOAD_CAPABILITY_FIELDS:
        if key in payload:
            capability_data[key] = payload[key]

    return NodeCapabilities.from_mapping(capability_data)


def _validate_identifier(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise InvalidNodeRegistrationError(f"{name} must be a string")
    if not value or value != value.strip():
        raise InvalidNodeRegistrationError(
            f"{name} must be non-empty without surrounding whitespace"
        )
    if len(value) > 128:
        raise InvalidNodeRegistrationError(f"{name} is too long")
    if any(character.isspace() or character in "/\\" for character in value):
        raise InvalidNodeRegistrationError(f"{name} contains invalid characters")
    return value


def _validate_version(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidNodeRegistrationError("version must be a string")
    normalized = value.strip()
    if not normalized:
        raise InvalidNodeRegistrationError("version must not be empty")
    if len(normalized) > 64:
        raise InvalidNodeRegistrationError("version is too long")
    return normalized


def _validate_nonnegative_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidNodeRegistrationError(f"{name} must be a non-negative integer")
    return value


def _normalize_runtime_status(value: object) -> dict[str, Any]:
    """Validate runtime backpressure, storage, and drop counter reports."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise InvalidNodeRegistrationError("runtime status must be a mapping")
    try:
        normalized = json.loads(
            json.dumps(
                dict(value), sort_keys=True, separators=(",", ":"), allow_nan=False
            )
        )
    except (TypeError, ValueError) as err:
        raise InvalidNodeRegistrationError(
            "runtime status must be JSON serializable"
        ) from err
    if not isinstance(normalized, dict):
        raise InvalidNodeRegistrationError("runtime status must be a JSON object")
    reasons = normalized.get("degraded_reasons", [])
    if isinstance(reasons, (str, bytes)) or not isinstance(reasons, list):
        raise InvalidNodeRegistrationError("degraded_reasons must be a list")
    clean_reasons: list[str] = []
    for reason in reasons:
        if not isinstance(reason, str) or not reason.strip():
            raise InvalidNodeRegistrationError(
                "degraded_reasons entries must be non-empty strings"
            )
        if reason not in clean_reasons:
            clean_reasons.append(reason)
    drop_counters = normalized.get("drop_counters", {})
    if not isinstance(drop_counters, Mapping):
        raise InvalidNodeRegistrationError("drop_counters must be a mapping")
    normalized["drop_counters"] = {
        str(name): _validate_nonnegative_int(count, f"drop_counters.{name}")
        for name, count in drop_counters.items()
    }
    backpressure = normalized.get("backpressure", {})
    if not isinstance(backpressure, Mapping):
        raise InvalidNodeRegistrationError("backpressure must be a mapping")
    disk_free = normalized.get("disk_free_bytes")
    if disk_free is not None:
        normalized["disk_free_bytes"] = _validate_nonnegative_int(
            disk_free, "disk_free_bytes"
        )
    headroom = normalized.get("storage_headroom_bytes")
    if headroom is not None:
        normalized["storage_headroom_bytes"] = _validate_nonnegative_int(
            headroom, "storage_headroom_bytes"
        )
    storage_pressure = normalized.get("storage_pressure", False)
    if not isinstance(storage_pressure, bool):
        raise InvalidNodeRegistrationError("storage_pressure must be a boolean")
    if (
        storage_pressure
        or (
            normalized.get("disk_free_bytes") is not None
            and normalized.get("storage_headroom_bytes") is not None
            and normalized["disk_free_bytes"] < normalized["storage_headroom_bytes"]
        )
    ) and "storage_pressure" not in clean_reasons:
        clean_reasons.append("storage_pressure")
    normalized["degraded_reasons"] = clean_reasons
    return normalized


@dataclass(frozen=True, slots=True)
class NodeRegistration:
    """Registration request for an edge node with a stable node_id identity."""

    node_id: str
    capabilities: NodeCapabilities = field(default_factory=NodeCapabilities)
    site_id: str | None = None
    version: str = "0.0.0"

    def __post_init__(self) -> None:
        node_id = _validate_identifier(self.node_id, "node_id")
        site_id = (
            None
            if self.site_id is None
            else _validate_identifier(self.site_id, "site_id")
        )
        version = _validate_version(self.version)
        capabilities = (
            self.capabilities
            if isinstance(self.capabilities, NodeCapabilities)
            else NodeCapabilities.from_mapping(self.capabilities)
        )
        object.__setattr__(self, "node_id", node_id)
        object.__setattr__(self, "site_id", site_id)
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "capabilities", capabilities)


@dataclass(frozen=True, slots=True)
class NodeRecord:
    """Persistent registered node state."""

    node_id: str
    site_id: str | None
    version: str
    capabilities: NodeCapabilities
    reported_healthy: bool
    cordoned: bool
    draining: bool
    registered_at: float
    last_heartbeat_at: float
    updated_at: float
    runtime_status: dict[str, Any] = field(default_factory=dict)

    @property
    def identity(self) -> str:
        return self.node_id


@dataclass(frozen=True, slots=True)
class NodeStatus:
    """Computed node health and capability record at a point in time."""

    node_id: str
    identity: str
    site_id: str | None
    version: str
    capabilities: NodeCapabilities
    healthy: bool
    reported_healthy: bool
    heartbeat_timed_out: bool
    heartbeat_age_seconds: float
    registered_at: float
    last_heartbeat_at: float
    updated_at: float
    cordoned: bool
    draining: bool
    state: NodeHealthState
    degraded: bool
    degraded_reasons: tuple[str, ...]
    backpressure: dict[str, Any]
    drop_counters: dict[str, int]
    disk_free_bytes: int | None
    storage_headroom_bytes: int | None
    runtime_status: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "identity": self.identity,
            "site_id": self.site_id,
            "version": self.version,
            "capabilities": self.capabilities.to_dict(),
            "healthy": self.healthy,
            "reported_healthy": self.reported_healthy,
            "heartbeat_timed_out": self.heartbeat_timed_out,
            "heartbeat_age_seconds": self.heartbeat_age_seconds,
            "registered_at": self.registered_at,
            "last_heartbeat_at": self.last_heartbeat_at,
            "updated_at": self.updated_at,
            "cordoned": self.cordoned,
            "draining": self.draining,
            "state": self.state.value,
            "degraded": self.degraded,
            "degraded_reasons": list(self.degraded_reasons),
            "backpressure": copy.deepcopy(self.backpressure),
            "drop_counters": dict(self.drop_counters),
            "disk_free_bytes": self.disk_free_bytes,
            "storage_headroom_bytes": self.storage_headroom_bytes,
            "runtime": copy.deepcopy(self.runtime_status),
        }


def _load_runtime_json(row: sqlite3.Row) -> dict[str, Any]:
    try:
        raw = row["runtime_status_json"]
    except (IndexError, KeyError):
        return {}
    if raw is None:
        return {}
    try:
        value = json.loads(str(raw))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


class NodeRegistry:
    """SQLite-backed node registry with heartbeat timeout and capability updates."""

    def __init__(
        self,
        path: str | os.PathLike[str] = ":memory:",
        *,
        clock: Callable[[], float] = time.time,
        heartbeat_timeout: float = 30.0,
    ) -> None:
        timeout = _validate_finite_float(
            heartbeat_timeout, "heartbeat_timeout", minimum=0.0
        )
        if timeout <= 0.0:
            raise InvalidNodeRegistrationError("heartbeat_timeout must be positive")
        if not callable(clock):
            raise NodeRegistryError("clock must be callable")
        resolved_path = os.fspath(path)
        if resolved_path != ":memory:" and not resolved_path.startswith("file:"):
            parent = os.path.dirname(os.path.abspath(resolved_path))
            os.makedirs(parent, exist_ok=True)
        self._path = resolved_path
        self._clock = clock
        self._heartbeat_timeout = timeout
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            resolved_path,
            check_same_thread=False,
            timeout=5.0,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            with self._lock:
                self._connection.execute("PRAGMA busy_timeout = 5000")
                self._connection.execute("PRAGMA journal_mode = WAL")
                self._connection.execute("PRAGMA synchronous = NORMAL")
                self._connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS scale_node_registry (
                        node_id TEXT PRIMARY KEY,
                        site_id TEXT,
                        version TEXT NOT NULL,
                        capabilities_json TEXT NOT NULL,
                        reported_healthy INTEGER NOT NULL,
                        cordoned INTEGER NOT NULL DEFAULT 0,
                        draining INTEGER NOT NULL DEFAULT 0,
                        registered_at REAL NOT NULL,
                        last_heartbeat_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        runtime_status_json TEXT NOT NULL DEFAULT '{}'
                    )
                    """
                )
                columns = {
                    str(row["name"])
                    for row in self._connection.execute(
                        "PRAGMA table_info(scale_node_registry)"
                    ).fetchall()
                }
                if "runtime_status_json" not in columns:
                    self._connection.execute(
                        "ALTER TABLE scale_node_registry "
                        "ADD COLUMN runtime_status_json TEXT NOT NULL DEFAULT '{}'"
                    )
                self._connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_scale_node_registry_site
                    ON scale_node_registry (site_id, node_id)
                    """
                )
                self._connection.commit()
        except BaseException:
            self._connection.close()
            raise

    @property
    def path(self) -> str:
        return self._path

    @property
    def heartbeat_timeout(self) -> float:
        return self._heartbeat_timeout

    @property
    def closed(self) -> bool:
        return self._closed

    def register(
        self,
        registration: NodeRegistration,
        *,
        now: float | None = None,
    ) -> NodeRecord:
        """Register or update a node while preserving its stable identity."""
        if not isinstance(registration, NodeRegistration):
            raise InvalidNodeRegistrationError(
                "registration must be a NodeRegistration"
            )
        timestamp = self._timestamp(now)
        with self._lock:
            self._ensure_open_locked()
            existing = self._select_locked(registration.node_id)
            if existing is None:
                registered_at = timestamp
                cordoned = False
                draining = False
            else:
                registered_at = existing.registered_at
                cordoned = existing.cordoned
                draining = existing.draining
            capabilities_json = json.dumps(
                registration.capabilities.to_dict(),
                sort_keys=True,
                separators=(",", ":"),
            )
            runtime_json = (
                "{}"
                if existing is None
                else json.dumps(
                    existing.runtime_status, sort_keys=True, separators=(",", ":")
                )
            )
            self._connection.execute(
                """
                INSERT INTO scale_node_registry (
                    node_id, site_id, version, capabilities_json,
                    reported_healthy, cordoned, draining,
                    registered_at, last_heartbeat_at, updated_at,
                    runtime_status_json
                ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    site_id = excluded.site_id,
                    version = excluded.version,
                    capabilities_json = excluded.capabilities_json,
                    reported_healthy = excluded.reported_healthy,
                    cordoned = excluded.cordoned,
                    draining = excluded.draining,
                    registered_at = excluded.registered_at,
                    last_heartbeat_at = excluded.last_heartbeat_at,
                    updated_at = excluded.updated_at,
                    runtime_status_json = excluded.runtime_status_json
                """,
                (
                    registration.node_id,
                    registration.site_id,
                    registration.version,
                    capabilities_json,
                    int(cordoned),
                    int(draining),
                    registered_at,
                    timestamp,
                    timestamp,
                    runtime_json,
                ),
            )
            self._connection.commit()
            record = self._select_locked(registration.node_id)
            if record is None:
                raise NodeRegistryError("failed to persist node registration")
            return record

    def register_node(
        self,
        node_id: str,
        *,
        site_id: str | None = None,
        version: str = "0.0.0",
        capabilities: NodeCapabilities
        | Mapping[str, Any]
        | Iterable[str]
        | None = None,
        now: float | None = None,
    ) -> NodeRecord:
        """Convenience wrapper accepting capability mappings or labels."""
        parsed_capabilities = (
            capabilities
            if isinstance(capabilities, NodeCapabilities)
            else NodeCapabilities.from_mapping(capabilities)
        )
        return self.register(
            NodeRegistration(
                node_id=node_id,
                site_id=site_id,
                version=version,
                capabilities=parsed_capabilities,
            ),
            now=now,
        )

    def heartbeat(
        self,
        node_id: str,
        *,
        reported_healthy: bool = True,
        runtime_status: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> NodeRecord:
        """Record a node health heartbeat and refresh its timeout window."""
        node_id = _validate_identifier(node_id, "node_id")
        reported_healthy = _validate_bool(reported_healthy, "reported_healthy")
        runtime = (
            None
            if runtime_status is None
            else _normalize_runtime_status(runtime_status)
        )
        timestamp = self._timestamp(now)
        with self._lock:
            self._ensure_open_locked()
            existing = self._select_locked(node_id)
            if existing is None:
                raise NodeNotFoundError(f"unknown edge node: {node_id}")
            runtime_json = json.dumps(
                existing.runtime_status if runtime is None else runtime,
                sort_keys=True,
                separators=(",", ":"),
            )
            self._connection.execute(
                """
                UPDATE scale_node_registry
                SET reported_healthy = ?, last_heartbeat_at = ?, updated_at = ?,
                    runtime_status_json = ?
                WHERE node_id = ?
                """,
                (
                    int(reported_healthy),
                    timestamp,
                    timestamp,
                    runtime_json,
                    node_id,
                ),
            )
            self._connection.commit()
            record = self._select_locked(node_id)
            if record is None:
                raise NodeRegistryError("failed to update node heartbeat")
            return record

    def report_runtime_status(
        self,
        node_id: str,
        runtime_status: Mapping[str, Any],
        *,
        now: float | None = None,
    ) -> NodeRecord:
        """Persist runtime backpressure and degraded state without heartbeat."""
        node_id = _validate_identifier(node_id, "node_id")
        runtime = _normalize_runtime_status(runtime_status)
        timestamp = self._timestamp(now)
        with self._lock:
            self._ensure_open_locked()
            existing = self._select_locked(node_id)
            if existing is None:
                raise NodeNotFoundError(f"unknown edge node: {node_id}")
            self._connection.execute(
                """
                UPDATE scale_node_registry
                SET runtime_status_json = ?, updated_at = ?
                WHERE node_id = ?
                """,
                (
                    json.dumps(runtime, sort_keys=True, separators=(",", ":")),
                    timestamp,
                    node_id,
                ),
            )
            self._connection.commit()
            record = self._select_locked(node_id)
            if record is None:
                raise NodeRegistryError("failed to update node runtime status")
            return record

    def update_capabilities(
        self,
        node_id: str,
        capabilities: NodeCapabilities | Mapping[str, Any] | Iterable[str],
        *,
        version: str | None = None,
        site_id: str | None = None,
        now: float | None = None,
    ) -> NodeRecord:
        """Replace a node's advertised capabilities and optional metadata."""
        node_id = _validate_identifier(node_id, "node_id")
        parsed_capabilities = (
            capabilities
            if isinstance(capabilities, NodeCapabilities)
            else NodeCapabilities.from_mapping(capabilities)
        )
        validated_version = None if version is None else _validate_version(version)
        validated_site = (
            None if site_id is None else _validate_identifier(site_id, "site_id")
        )
        timestamp = self._timestamp(now)
        with self._lock:
            self._ensure_open_locked()
            existing = self._select_locked(node_id)
            if existing is None:
                raise NodeNotFoundError(f"unknown edge node: {node_id}")
            capabilities_json = json.dumps(
                parsed_capabilities.to_dict(),
                sort_keys=True,
                separators=(",", ":"),
            )
            self._connection.execute(
                """
                UPDATE scale_node_registry
                SET site_id = ?, version = ?, capabilities_json = ?, updated_at = ?
                WHERE node_id = ?
                """,
                (
                    existing.site_id if validated_site is None else validated_site,
                    existing.version
                    if validated_version is None
                    else validated_version,
                    capabilities_json,
                    timestamp,
                    node_id,
                ),
            )
            self._connection.commit()
            record = self._select_locked(node_id)
            if record is None:
                raise NodeRegistryError("failed to update node capabilities")
            return record

    def set_cordoned(
        self,
        node_id: str,
        cordoned: bool = True,
        *,
        now: float | None = None,
    ) -> NodeRecord:
        """Mark a node as cordoned or restore it to accepting new cameras."""
        node_id = _validate_identifier(node_id, "node_id")
        cordoned = _validate_bool(cordoned, "cordoned")
        timestamp = self._timestamp(now)
        with self._lock:
            self._ensure_open_locked()
            existing = self._select_locked(node_id)
            if existing is None:
                raise NodeNotFoundError(f"unknown edge node: {node_id}")
            self._connection.execute(
                """
                UPDATE scale_node_registry
                SET cordoned = ?, updated_at = ?
                WHERE node_id = ?
                """,
                (int(cordoned), timestamp, node_id),
            )
            self._connection.commit()
            record = self._select_locked(node_id)
            if record is None:
                raise NodeRegistryError("failed to update node cordon state")
            return record

    def set_draining(
        self,
        node_id: str,
        draining: bool = True,
        *,
        now: float | None = None,
    ) -> NodeRecord:
        """Mark a node as draining or clear the draining state."""
        node_id = _validate_identifier(node_id, "node_id")
        draining = _validate_bool(draining, "draining")
        timestamp = self._timestamp(now)
        with self._lock:
            self._ensure_open_locked()
            existing = self._select_locked(node_id)
            if existing is None:
                raise NodeNotFoundError(f"unknown edge node: {node_id}")
            self._connection.execute(
                """
                UPDATE scale_node_registry
                SET draining = ?, updated_at = ?
                WHERE node_id = ?
                """,
                (int(draining), timestamp, node_id),
            )
            self._connection.commit()
            record = self._select_locked(node_id)
            if record is None:
                raise NodeRegistryError("failed to update node drain state")
            return record

    def cordon(self, node_id: str, *, now: float | None = None) -> NodeRecord:
        """Convenience alias for :meth:`set_cordoned`."""
        return self.set_cordoned(node_id, True, now=now)

    def uncordon(self, node_id: str, *, now: float | None = None) -> NodeRecord:
        """Convenience alias for clearing cordon state."""
        return self.set_cordoned(node_id, False, now=now)

    def start_drain(self, node_id: str, *, now: float | None = None) -> NodeRecord:
        """Convenience alias for enabling node drain."""
        return self.set_draining(node_id, True, now=now)

    def finish_drain(self, node_id: str, *, now: float | None = None) -> NodeRecord:
        """Convenience alias for clearing node drain state."""
        return self.set_draining(node_id, False, now=now)

    def unregister(self, node_id: str) -> NodeRecord:
        """Remove a runtime node registration without touching other state."""
        node_id = _validate_identifier(node_id, "node_id")
        with self._lock:
            self._ensure_open_locked()
            existing = self._select_locked(node_id)
            if existing is None:
                raise NodeNotFoundError(f"unknown edge node: {node_id}")
            try:
                self._connection.execute(
                    "DELETE FROM scale_node_registry WHERE node_id = ?",
                    (node_id,),
                )
                self._connection.commit()
            except sqlite3.Error as err:
                self._connection.rollback()
                raise NodeRegistryError("failed to unregister edge node") from err
            return existing

    def get(self, node_id: str) -> NodeRecord | None:
        node_id = _validate_identifier(node_id, "node_id")
        with self._lock:
            self._ensure_open_locked()
            return self._select_locked(node_id)

    def require(self, node_id: str) -> NodeRecord:
        record = self.get(node_id)
        if record is None:
            raise NodeNotFoundError(f"unknown edge node: {node_id}")
        return record

    def get_status(
        self,
        node_id: str,
        *,
        now: float | None = None,
    ) -> NodeStatus | None:
        node_id = _validate_identifier(node_id, "node_id")
        timestamp = self._timestamp(now)
        with self._lock:
            self._ensure_open_locked()
            record = self._select_locked(node_id)
            if record is None:
                return None
            return self._status_locked(record, timestamp)

    def require_status(
        self,
        node_id: str,
        *,
        now: float | None = None,
    ) -> NodeStatus:
        status = self.get_status(node_id, now=now)
        if status is None:
            raise NodeNotFoundError(f"unknown edge node: {node_id}")
        return status

    def list_records(self, *, site_id: str | None = None) -> list[NodeRecord]:
        if site_id is not None:
            site_id = _validate_identifier(site_id, "site_id")
        with self._lock:
            self._ensure_open_locked()
            if site_id is None:
                rows = self._connection.execute(
                    "SELECT * FROM scale_node_registry ORDER BY node_id"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    """
                    SELECT * FROM scale_node_registry
                    WHERE site_id = ?
                    ORDER BY node_id
                    """,
                    (site_id,),
                ).fetchall()
            return [self._record_from_row(row) for row in rows]

    def list_statuses(
        self,
        *,
        site_id: str | None = None,
        limit: int | None = None,
        now: float | None = None,
    ) -> list[NodeStatus]:
        if limit is not None and limit < 1:
            raise InvalidNodeRegistrationError("limit must be at least 1")
        timestamp = self._timestamp(now)
        with self._lock:
            records = self.list_records(site_id=site_id)
            statuses = [self._status_locked(record, timestamp) for record in records]
        if limit is not None:
            return statuses[:limit]
        return statuses

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()

    def __enter__(self) -> NodeRegistry:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _timestamp(self, now: float | None) -> float:
        value = self._clock() if now is None else now
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise NodeRegistryError("timestamp must be a number")
        timestamp = float(value)
        if not math.isfinite(timestamp) or timestamp < 0.0:
            raise NodeRegistryError("timestamp must be finite and non-negative")
        return timestamp

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise NodeRegistryClosedError("node registry is closed")

    def _select_locked(self, node_id: str) -> NodeRecord | None:
        row = self._connection.execute(
            "SELECT * FROM scale_node_registry WHERE node_id = ?", (node_id,)
        ).fetchone()
        if row is None:
            return None
        return self._record_from_row(row)

    def _record_from_row(self, row: sqlite3.Row) -> NodeRecord:
        capabilities_data = json.loads(str(row["capabilities_json"]))
        capabilities = NodeCapabilities.from_mapping(capabilities_data)
        return NodeRecord(
            node_id=str(row["node_id"]),
            site_id=None if row["site_id"] is None else str(row["site_id"]),
            version=str(row["version"]),
            capabilities=capabilities,
            reported_healthy=bool(row["reported_healthy"]),
            cordoned=bool(row["cordoned"]),
            draining=bool(row["draining"]),
            registered_at=float(row["registered_at"]),
            last_heartbeat_at=float(row["last_heartbeat_at"]),
            updated_at=float(row["updated_at"]),
            runtime_status=_load_runtime_json(row),
        )

    def _status_locked(self, record: NodeRecord, timestamp: float) -> NodeStatus:
        age = max(0.0, timestamp - record.last_heartbeat_at)
        heartbeat_timed_out = age > self._heartbeat_timeout
        healthy = record.reported_healthy and not heartbeat_timed_out
        runtime = _normalize_runtime_status(record.runtime_status)
        degraded_reasons = tuple(runtime.get("degraded_reasons", []))
        degraded = bool(degraded_reasons)
        if healthy:
            state = NodeHealthState.DEGRADED if degraded else NodeHealthState.HEALTHY
        elif heartbeat_timed_out:
            state = NodeHealthState.STALE
        else:
            state = NodeHealthState.UNHEALTHY
        return NodeStatus(
            node_id=record.node_id,
            identity=record.identity,
            site_id=record.site_id,
            version=record.version,
            capabilities=record.capabilities,
            healthy=healthy,
            reported_healthy=record.reported_healthy,
            heartbeat_timed_out=heartbeat_timed_out,
            heartbeat_age_seconds=age,
            registered_at=record.registered_at,
            last_heartbeat_at=record.last_heartbeat_at,
            updated_at=record.updated_at,
            cordoned=record.cordoned,
            draining=record.draining,
            state=state,
            degraded=degraded,
            degraded_reasons=degraded_reasons,
            backpressure=dict(runtime.get("backpressure", {})),
            drop_counters=dict(runtime.get("drop_counters", {})),
            disk_free_bytes=runtime.get("disk_free_bytes"),
            storage_headroom_bytes=runtime.get("storage_headroom_bytes"),
            runtime_status=runtime,
        )
