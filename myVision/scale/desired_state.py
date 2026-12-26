"""Versioned desired state generation, delivery, edge application, and status."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, cast

from myVision.scale.node_registry import NodeRegistry, NodeRegistryError

if TYPE_CHECKING:
    from myVision.scale.config_state import ConfigState


class DesiredStateError(RuntimeError):
    """Base error for desired state operations."""


class DesiredStateClosedError(DesiredStateError):
    """Raised when using a closed desired state manager or edge applier."""


class InvalidDesiredStateError(DesiredStateError, ValueError):
    """Raised when desired state input or a report is invalid."""


class DesiredStateNotFoundError(DesiredStateError, LookupError):
    """Raised when no desired state exists for a node."""


class StaleDesiredStateError(DesiredStateError):
    """Raised when a report or state refers to an old desired version."""

    def __init__(
        self,
        message: str,
        *,
        received_version: int,
        applied_version: int | None,
    ) -> None:
        super().__init__(message)
        self.received_version = received_version
        self.applied_version = applied_version


class ConvergenceState(str, Enum):
    PENDING = "pending"
    APPLYING = "applying"
    CONVERGED = "converged"
    APPLY_FAILED = "apply_failed"
    CONFIG_REJECTED = "config_rejected"
    DISCONNECTED = "disconnected"
    NODE_LOST = "node_lost"


class EdgeApplyOutcome(str, Enum):
    APPLIED = "applied"
    STALE_REJECTED = "stale_rejected"
    CONFIG_REJECTED = "config_rejected"
    APPLY_FAILED = "apply_failed"


_STATE_MESSAGES = {
    ConvergenceState.PENDING: "Waiting for edge node to fetch or report desired state",
    ConvergenceState.APPLYING: "Edge node is applying the desired state",
    ConvergenceState.CONVERGED: "Edge node applied the desired state",
    ConvergenceState.APPLY_FAILED: "Edge node failed to apply the desired state",
    ConvergenceState.CONFIG_REJECTED: "Edge node rejected the desired configuration",
    ConvergenceState.DISCONNECTED: "Edge node is disconnected",
    ConvergenceState.NODE_LOST: "Edge node heartbeat timed out",
}


def _validate_clock(clock: Callable[[], float]) -> None:
    if not callable(clock):
        raise InvalidDesiredStateError("clock must be callable")


def _timestamp_from(
    clock: Callable[[], float],
    now: float | None,
) -> float:
    value = clock() if now is None else now
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidDesiredStateError("timestamp must be a number")
    timestamp = float(value)
    if not math.isfinite(timestamp) or timestamp < 0.0:
        raise InvalidDesiredStateError("timestamp must be finite and non-negative")
    return timestamp


def _validate_node_id(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidDesiredStateError("node_id must be a string")
    if not value or value != value.strip():
        raise InvalidDesiredStateError(
            "node_id must be non-empty without surrounding whitespace"
        )
    if len(value) > 128:
        raise InvalidDesiredStateError("node_id is too long")
    if any(character.isspace() or character in "/\\" for character in value):
        raise InvalidDesiredStateError("node_id contains invalid characters")
    return value


def _validate_desired_version(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidDesiredStateError("desired version must be a positive integer")
    return value


def _validate_applied_version(value: object, *, allow_none: bool = False) -> int | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidDesiredStateError("applied version must be a non-negative integer")
    return value


def _validate_identifier(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise InvalidDesiredStateError(f"{name} must be a string")
    if not value or value != value.strip():
        raise InvalidDesiredStateError(f"{name} must be non-empty")
    if len(value) > 128:
        raise InvalidDesiredStateError(f"{name} is too long")
    return value


def _canonical_desired_content(base_payload: Mapping[str, Any]) -> dict[str, Any]:
    node_id = base_payload.get("node_id")
    _validate_identifier(node_id, "node_id")
    site_id = base_payload.get("site_id")
    if site_id is not None:
        _validate_identifier(site_id, "site_id")
    node = base_payload.get("node")
    if not isinstance(node, Mapping):
        raise InvalidDesiredStateError("desired state node must be a mapping")
    cameras = base_payload.get("cameras")
    if not isinstance(cameras, list):
        raise InvalidDesiredStateError("desired state cameras must be a list")
    normalized_cameras: list[dict[str, Any]] = []
    for camera in cameras:
        if not isinstance(camera, Mapping):
            raise InvalidDesiredStateError("camera allocation must be a mapping")
        camera_id = camera.get("camera_id")
        _validate_identifier(camera_id, "camera_id")
        camera_config = camera.get("config")
        if not isinstance(camera_config, Mapping):
            raise InvalidDesiredStateError("camera config must be a mapping")
        policies = camera.get("policies", {})
        if not isinstance(policies, Mapping):
            raise InvalidDesiredStateError("camera policies must be a mapping")
        normalized_cameras.append(
            {
                "camera_id": camera_id,
                "config": dict(camera_config),
                "policies": dict(policies),
            }
        )
    normalized_cameras.sort(key=lambda item: str(item["camera_id"]))
    return {
        "node_id": node_id,
        "site_id": site_id,
        "node": dict(node),
        "cameras": normalized_cameras,
    }


def _fingerprint(content: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        content,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _diff_paths(
    old: object,
    new: object,
    prefix: str = "",
) -> list[str]:
    paths: list[str] = []
    if isinstance(old, Mapping) and isinstance(new, Mapping):
        keys = sorted(set(old) | set(new), key=str)
        for key in keys:
            key_name = str(key)
            child_prefix = f"{prefix}.{key_name}" if prefix else key_name
            if key not in old or key not in new:
                paths.append(child_prefix)
                continue
            paths.extend(_diff_paths(old[key], new[key], child_prefix))
        return paths
    if (
        isinstance(old, Sequence)
        and not isinstance(old, (str, bytes))
        and isinstance(new, Sequence)
        and not isinstance(new, (str, bytes))
    ):
        if list(old) != list(new):
            paths.append(prefix or "$")
        return paths
    if old != new:
        paths.append(prefix or "$")
    return paths


def _camera_allocations(
    content: Mapping[str, Any],
) -> list[dict[str, Any]]:
    site_id = content.get("site_id")
    cameras = cast(list[dict[str, Any]], content["cameras"])
    return [
        {
            "camera_id": camera["camera_id"],
            "site_id": site_id,
            "policies": copy.deepcopy(camera.get("policies", {})),
        }
        for camera in cameras
    ]


def _build_desired_payload(
    base_payload: Mapping[str, Any],
    content: Mapping[str, Any],
    desired_version: int,
) -> dict[str, Any]:
    payload = copy.deepcopy(dict(base_payload))
    payload["desired_version"] = desired_version
    payload["node_id"] = content["node_id"]
    payload["site_id"] = content["site_id"]
    payload["node"] = copy.deepcopy(content["node"])
    payload["cameras"] = copy.deepcopy(content["cameras"])
    payload["camera_allocations"] = _camera_allocations(content)
    payload.setdefault("lease", None)
    if not isinstance(payload.get("config_version"), int):
        raise InvalidDesiredStateError("desired state config_version must be integer")
    etag = payload.get("etag")
    if not isinstance(etag, str) or not etag:
        raise InvalidDesiredStateError("desired state etag must be a string")
    return payload


def _validate_payload_structure(payload: Mapping[str, Any], node_id: str) -> None:
    payload_node_id = payload.get("node_id")
    if payload_node_id != node_id:
        raise InvalidDesiredStateError(
            f"desired state targets {payload_node_id!r}, not {node_id!r}"
        )
    config_version = payload.get("config_version")
    if (
        isinstance(config_version, bool)
        or not isinstance(config_version, int)
        or config_version < 1
    ):
        raise InvalidDesiredStateError("config_version must be a positive integer")
    node = payload.get("node")
    if not isinstance(node, Mapping):
        raise InvalidDesiredStateError("desired state node must be a mapping")
    cameras = payload.get("cameras")
    if not isinstance(cameras, list):
        raise InvalidDesiredStateError("desired state cameras must be a list")
    seen: set[str] = set()
    for entry in cameras:
        if not isinstance(entry, Mapping):
            raise InvalidDesiredStateError("camera allocation must be a mapping")
        camera_id = entry.get("camera_id")
        if not isinstance(camera_id, str) or not camera_id.strip():
            raise InvalidDesiredStateError("camera_id must be a non-empty string")
        if camera_id in seen:
            raise InvalidDesiredStateError(f"duplicate camera allocation: {camera_id}")
        seen.add(camera_id)
        if not isinstance(entry.get("config"), Mapping):
            raise InvalidDesiredStateError("camera config must be a mapping")
        policies = entry.get("policies", {})
        if not isinstance(policies, Mapping):
            raise InvalidDesiredStateError("camera policies must be a mapping")


@dataclass(frozen=True, slots=True)
class DesiredStateStatus:
    """Control-plane convergence status for one edge node."""

    node_id: str
    desired_version: int
    applied_version: int | None
    config_version: int
    etag: str
    convergence_state: ConvergenceState
    converged: bool
    pending_changes: tuple[str, ...]
    error: str | None
    conditions: tuple[dict[str, Any], ...]
    generated_at: float
    updated_at: float
    last_reported_at: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "desired_version": self.desired_version,
            "applied_version": self.applied_version,
            "config_version": self.config_version,
            "etag": self.etag,
            "convergence_state": self.convergence_state.value,
            "state": self.convergence_state.value,
            "converged": self.converged,
            "pending_changes": list(self.pending_changes),
            "error": self.error,
            "conditions": [dict(condition) for condition in self.conditions],
            "generated_at": self.generated_at,
            "updated_at": self.updated_at,
            "last_reported_at": self.last_reported_at,
        }


class DesiredStateManager:
    """Generates and persists monotonic per-node desired state and reports."""

    def __init__(
        self,
        path: str | os.PathLike[str] = ":memory:",
        *,
        clock: Callable[[], float] = time.time,
        node_registry: NodeRegistry | None = None,
    ) -> None:
        _validate_clock(clock)
        self._path = os.fspath(path)
        if self._path != ":memory:" and not self._path.startswith("file:"):
            parent = os.path.dirname(os.path.abspath(self._path))
            os.makedirs(parent, exist_ok=True)
        self._clock = clock
        self._node_registry = node_registry
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            self._path,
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
                    CREATE TABLE IF NOT EXISTS desired_state_nodes (
                        node_id TEXT PRIMARY KEY,
                        desired_version INTEGER NOT NULL,
                        config_version INTEGER NOT NULL,
                        etag TEXT NOT NULL,
                        fingerprint TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        pending_changes_json TEXT NOT NULL,
                        generated_at REAL NOT NULL
                    )
                    """
                )
                self._connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS desired_state_reports (
                        node_id TEXT PRIMARY KEY,
                        applied_version INTEGER,
                        convergence_state TEXT NOT NULL,
                        error TEXT,
                        reported_at REAL,
                        updated_at REAL NOT NULL
                    )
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
    def closed(self) -> bool:
        return self._closed

    def set_node_registry(self, node_registry: NodeRegistry | None) -> None:
        with self._lock:
            self._ensure_open_locked()
            self._node_registry = node_registry

    def get_or_generate(
        self,
        node_id: str,
        config_state: ConfigState,
        *,
        owned_cameras: Collection[str] | None = None,
    ) -> dict[str, Any]:
        """Return desired state, bumping desired_version when content changes.

        When ``owned_cameras`` is provided, camera allocations are filtered to
        that ownership set before fingerprinting, so ownership transitions
        bump the desired version even when the rendered site config is
        unchanged.
        """
        node_id = _validate_node_id(node_id)
        if not hasattr(config_state, "render_desired_state"):
            raise InvalidDesiredStateError("config_state cannot render desired state")
        if owned_cameras is not None and (
            isinstance(owned_cameras, (str, bytes))
            or not isinstance(owned_cameras, Collection)
        ):
            raise InvalidDesiredStateError("owned_cameras must be a collection")
        base_payload = config_state.render_desired_state(node_id)
        if not isinstance(base_payload, Mapping):
            raise InvalidDesiredStateError("rendered desired state must be a mapping")
        if owned_cameras is not None:
            allowed = {
                _validate_identifier(camera_id, "camera_id")
                for camera_id in owned_cameras
            }
            filtered_payload = dict(base_payload)
            cameras = filtered_payload.get("cameras")
            if not isinstance(cameras, list):
                raise InvalidDesiredStateError("desired state cameras must be a list")
            filtered_payload["cameras"] = [
                camera
                for camera in cameras
                if isinstance(camera, Mapping) and camera.get("camera_id") in allowed
            ]
            base_payload = filtered_payload
        content = _canonical_desired_content(base_payload)
        fingerprint = _fingerprint(content)
        timestamp = _timestamp_from(self._clock, None)
        with self._lock:
            self._ensure_open_locked()
            row = self._connection.execute(
                "SELECT * FROM desired_state_nodes WHERE node_id = ?",
                (node_id,),
            ).fetchone()
            if row is not None and str(row["fingerprint"]) == fingerprint:
                return cast(
                    dict[str, Any],
                    json.loads(str(row["payload_json"])),
                )
            desired_version = 1 if row is None else int(row["desired_version"]) + 1
            if row is None:
                pending_changes = _diff_paths({}, content)
            else:
                old_payload = cast(
                    dict[str, Any],
                    json.loads(str(row["payload_json"])),
                )
                old_content = _canonical_desired_content(old_payload)
                pending_changes = _diff_paths(old_content, content)
            payload = _build_desired_payload(base_payload, content, desired_version)
            self._validate_content(payload, node_id)
            payload_json = json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )
            self._connection.execute(
                """
                INSERT INTO desired_state_nodes (
                    node_id, desired_version, config_version, etag,
                    fingerprint, payload_json, pending_changes_json, generated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    desired_version = excluded.desired_version,
                    config_version = excluded.config_version,
                    etag = excluded.etag,
                    fingerprint = excluded.fingerprint,
                    payload_json = excluded.payload_json,
                    pending_changes_json = excluded.pending_changes_json,
                    generated_at = excluded.generated_at
                """,
                (
                    node_id,
                    desired_version,
                    payload["config_version"],
                    payload["etag"],
                    fingerprint,
                    payload_json,
                    json.dumps(pending_changes, separators=(",", ":")),
                    timestamp,
                ),
            )
            self._connection.execute(
                """
                INSERT INTO desired_state_reports (
                    node_id, applied_version, convergence_state, error,
                    reported_at, updated_at
                ) VALUES (?, NULL, ?, NULL, NULL, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    convergence_state = excluded.convergence_state,
                    error = NULL,
                    reported_at = NULL,
                    updated_at = excluded.updated_at
                """,
                (node_id, ConvergenceState.PENDING.value, timestamp),
            )
            self._connection.commit()
            return copy.deepcopy(payload)

    def get_desired_state(self, node_id: str) -> dict[str, Any] | None:
        node_id = _validate_node_id(node_id)
        with self._lock:
            self._ensure_open_locked()
            return self._select_payload_locked(node_id)

    def acknowledge(
        self,
        node_id: str,
        applied_version: int,
        *,
        now: float | None = None,
    ) -> DesiredStateStatus:
        """Record a successful edge application acknowledgement."""
        node_id = _validate_node_id(node_id)
        resolved_applied = _validate_desired_version(applied_version)
        timestamp = _timestamp_from(self._clock, now)
        with self._lock:
            self._ensure_open_locked()
            desired_row = self._require_desired_row_locked(node_id)
            desired_version = int(desired_row["desired_version"])
            if resolved_applied > desired_version:
                raise InvalidDesiredStateError(
                    "applied_version cannot exceed desired_version"
                )
            report = self._require_report_row_locked(node_id)
            existing_applied = report["applied_version"]
            stored_applied = None if existing_applied is None else int(existing_applied)
            if resolved_applied == desired_version:
                new_state = ConvergenceState.CONVERGED
                new_applied = desired_version
                new_error: str | None = None
            else:
                new_state = ConvergenceState.PENDING
                new_applied = max(
                    resolved_applied,
                    stored_applied if stored_applied is not None else 0,
                )
                new_error = None
            self._connection.execute(
                """
                UPDATE desired_state_reports
                SET applied_version = ?, convergence_state = ?, error = ?,
                    reported_at = ?, updated_at = ?
                WHERE node_id = ?
                """,
                (
                    new_applied,
                    new_state.value,
                    new_error,
                    timestamp,
                    timestamp,
                    node_id,
                ),
            )
            self._connection.commit()
            return self._build_status_locked(node_id, timestamp=timestamp)

    def report(
        self,
        node_id: str,
        *,
        version: int,
        state: ConvergenceState | str,
        applied_version: int | None = None,
        error: str | None = None,
        now: float | None = None,
    ) -> DesiredStateStatus:
        """Record an edge state report for the current desired version."""
        node_id = _validate_node_id(node_id)
        resolved_version = _validate_desired_version(version)
        try:
            resolved_state = (
                state
                if isinstance(state, ConvergenceState)
                else ConvergenceState(state)
            )
        except ValueError as err:
            raise InvalidDesiredStateError(
                f"invalid convergence state: {state}"
            ) from err
        if resolved_state not in (
            ConvergenceState.APPLYING,
            ConvergenceState.CONVERGED,
            ConvergenceState.APPLY_FAILED,
            ConvergenceState.CONFIG_REJECTED,
        ):
            raise InvalidDesiredStateError(
                f"unsupported incoming convergence state: {resolved_state.value}"
            )
        resolved_applied = _validate_applied_version(applied_version, allow_none=True)
        if error is not None and not isinstance(error, str):
            raise InvalidDesiredStateError("error must be a string or null")
        timestamp = _timestamp_from(self._clock, now)
        with self._lock:
            self._ensure_open_locked()
            desired_row = self._require_desired_row_locked(node_id)
            desired_version = int(desired_row["desired_version"])
            if resolved_version > desired_version:
                raise InvalidDesiredStateError(
                    "report version cannot exceed desired_version"
                )
            if resolved_version < desired_version:
                raise StaleDesiredStateError(
                    f"report version {resolved_version} is older than desired "
                    f"version {desired_version}",
                    received_version=resolved_version,
                    applied_version=desired_version,
                )
            report = self._require_report_row_locked(node_id)
            existing_applied = report["applied_version"]
            stored_applied = None if existing_applied is None else int(existing_applied)
            if resolved_applied is not None and resolved_applied > desired_version:
                raise InvalidDesiredStateError(
                    "applied_version cannot exceed desired_version"
                )
            new_applied: int | None
            new_error: str | None
            if resolved_state is ConvergenceState.CONVERGED:
                new_applied = desired_version
                new_error = None
            elif resolved_state is ConvergenceState.APPLYING:
                new_applied = (
                    resolved_applied if resolved_applied is not None else stored_applied
                )
                new_error = None
            else:
                if resolved_applied is not None:
                    new_applied = resolved_applied
                else:
                    new_applied = stored_applied
                if resolved_state is ConvergenceState.APPLY_FAILED:
                    new_error = error or "edge node failed to apply desired state"
                else:
                    new_error = error or "edge node rejected desired state"
            self._connection.execute(
                """
                UPDATE desired_state_reports
                SET applied_version = ?, convergence_state = ?, error = ?,
                    reported_at = ?, updated_at = ?
                WHERE node_id = ?
                """,
                (
                    new_applied,
                    resolved_state.value,
                    new_error,
                    timestamp,
                    timestamp,
                    node_id,
                ),
            )
            self._connection.commit()
            return self._build_status_locked(node_id, timestamp=timestamp)

    def status(
        self,
        node_id: str,
        *,
        now: float | None = None,
    ) -> DesiredStateStatus:
        node_id = _validate_node_id(node_id)
        with self._lock:
            self._ensure_open_locked()
            self._require_desired_row_locked(node_id)
            timestamp = _timestamp_from(self._clock, now)
            return self._build_status_locked(node_id, timestamp=timestamp)

    def require_status(
        self,
        node_id: str,
        *,
        now: float | None = None,
    ) -> DesiredStateStatus:
        return self.status(node_id, now=now)

    def list_statuses(self, *, now: float | None = None) -> list[DesiredStateStatus]:
        with self._lock:
            self._ensure_open_locked()
            timestamp = _timestamp_from(self._clock, now)
            rows = self._connection.execute(
                "SELECT node_id FROM desired_state_nodes ORDER BY node_id"
            ).fetchall()
            return [
                self._build_status_locked(str(row["node_id"]), timestamp=timestamp)
                for row in rows
            ]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()

    def __enter__(self) -> DesiredStateManager:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise DesiredStateClosedError("desired state manager is closed")

    def _validate_content(self, payload: Mapping[str, Any], node_id: str) -> None:
        try:
            _validate_payload_structure(payload, node_id)
        except InvalidDesiredStateError:
            raise
        desired_version = payload.get("desired_version")
        _validate_desired_version(desired_version)

    def _require_desired_row_locked(self, node_id: str) -> sqlite3.Row:
        row = self._connection.execute(
            "SELECT * FROM desired_state_nodes WHERE node_id = ?", (node_id,)
        ).fetchone()
        if row is None:
            raise DesiredStateNotFoundError(
                f"no desired state generated for node: {node_id}"
            )
        return cast(sqlite3.Row, row)

    def _require_report_row_locked(self, node_id: str) -> sqlite3.Row:
        row = self._connection.execute(
            "SELECT * FROM desired_state_reports WHERE node_id = ?", (node_id,)
        ).fetchone()
        if row is not None:
            return cast(sqlite3.Row, row)
        timestamp = _timestamp_from(self._clock, None)
        self._connection.execute(
            """
            INSERT INTO desired_state_reports (
                node_id, applied_version, convergence_state, error,
                reported_at, updated_at
            ) VALUES (?, NULL, ?, NULL, NULL, ?)
            """,
            (node_id, ConvergenceState.PENDING.value, timestamp),
        )
        self._connection.commit()
        inserted = self._connection.execute(
            "SELECT * FROM desired_state_reports WHERE node_id = ?", (node_id,)
        ).fetchone()
        if inserted is None:
            raise DesiredStateError("failed to create desired state report row")
        return cast(sqlite3.Row, inserted)

    def _select_payload_locked(self, node_id: str) -> dict[str, Any] | None:
        row = self._connection.execute(
            "SELECT payload_json FROM desired_state_nodes WHERE node_id = ?",
            (node_id,),
        ).fetchone()
        if row is None:
            return None
        return copy.deepcopy(cast(dict[str, Any], json.loads(str(row["payload_json"]))))

    def _build_status_locked(
        self,
        node_id: str,
        *,
        timestamp: float,
    ) -> DesiredStateStatus:
        desired_row = self._require_desired_row_locked(node_id)
        report_row = self._require_report_row_locked(node_id)
        desired_version = int(desired_row["desired_version"])
        config_version = int(desired_row["config_version"])
        etag = str(desired_row["etag"])
        generated_at = float(desired_row["generated_at"])
        updated_at = float(report_row["updated_at"])
        reported_at_raw = report_row["reported_at"]
        last_reported_at = None if reported_at_raw is None else float(reported_at_raw)
        try:
            state = ConvergenceState(str(report_row["convergence_state"]))
        except ValueError:
            state = ConvergenceState.PENDING
        applied_raw = report_row["applied_version"]
        applied_version = None if applied_raw is None else int(applied_raw)
        error_raw = report_row["error"]
        error = None if error_raw is None else str(error_raw)
        pending_changes = tuple(
            str(item)
            for item in cast(
                list[object],
                json.loads(str(desired_row["pending_changes_json"])),
            )
        )
        pending_changes = _normalize_pending_changes(pending_changes)

        connectivity_reason: str | None = None
        connected: bool | None = None
        registry = self._node_registry
        if registry is not None:
            try:
                node_status = registry.get_status(node_id)
            except NodeRegistryError:
                node_status = None
            if node_status is None:
                connected = False
                connectivity_reason = "NodeNotRegistered"
                state = ConvergenceState.DISCONNECTED
            elif node_status.heartbeat_timed_out:
                connected = False
                connectivity_reason = "HeartbeatTimeout"
                state = ConvergenceState.NODE_LOST
            elif not node_status.reported_healthy:
                connected = False
                connectivity_reason = "NodeReportedUnhealthy"
                state = ConvergenceState.DISCONNECTED
            else:
                connected = True
                connectivity_reason = "HeartbeatActive"

        if state is ConvergenceState.CONVERGED:
            pending_changes = ()
            converged = True
        else:
            converged = False

        message = _STATE_MESSAGES[state]
        if connected is False and state in (
            ConvergenceState.DISCONNECTED,
            ConvergenceState.NODE_LOST,
        ):
            message = f"{message}: {connectivity_reason}"
        connection_status = (
            "Unknown" if connected is None else ("True" if connected else "False")
        )
        conditions = (
            {
                "type": "Converged",
                "status": "True" if converged else "False",
                "reason": state.value,
                "message": message,
                "last_transition_time": updated_at,
            },
            {
                "type": "NodeConnected",
                "status": connection_status,
                "reason": connectivity_reason or "RegistryUnavailable",
                "message": (
                    "No node registry attached"
                    if connectivity_reason is None
                    else connectivity_reason
                ),
                "last_transition_time": timestamp,
            },
        )
        return DesiredStateStatus(
            node_id=node_id,
            desired_version=desired_version,
            applied_version=applied_version,
            config_version=config_version,
            etag=etag,
            convergence_state=state,
            converged=converged,
            pending_changes=pending_changes,
            error=error,
            conditions=conditions,
            generated_at=generated_at,
            updated_at=updated_at,
            last_reported_at=last_reported_at,
        )


def _normalize_pending_changes(changes: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(changes))


@dataclass(frozen=True, slots=True)
class EdgeApplyResult:
    """Result of applying one desired state payload on an edge node."""

    outcome: EdgeApplyOutcome
    applied_version: int
    desired_version: int
    error: str | None = None
    applied: bool = False
    stale: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome.value,
            "applied_version": self.applied_version,
            "desired_version": self.desired_version,
            "error": self.error,
            "applied": self.applied,
            "stale": self.stale,
        }


@dataclass(frozen=True, slots=True)
class EdgeDesiredStateStatus:
    """Local edge view of the applied desired state."""

    node_id: str
    applied_version: int
    convergence_state: ConvergenceState
    config_version: int | None
    etag: str | None
    error: str | None
    last_rejected_version: int | None
    last_rejected_reason: str | None
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "applied_version": self.applied_version,
            "desired_version": self.applied_version,
            "config_version": self.config_version,
            "etag": self.etag,
            "convergence_state": self.convergence_state.value,
            "state": self.convergence_state.value,
            "error": self.error,
            "last_rejected_version": self.last_rejected_version,
            "last_rejected_reason": self.last_rejected_reason,
            "updated_at": self.updated_at,
        }


class EdgeDesiredStateApplier:
    """Applies desired state in order and rejects stale or invalid versions."""

    def __init__(
        self,
        node_id: str,
        path: str | os.PathLike[str] = ":memory:",
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._node_id = _validate_node_id(node_id)
        _validate_clock(clock)
        self._path = os.fspath(path)
        if self._path != ":memory:" and not self._path.startswith("file:"):
            parent = os.path.dirname(os.path.abspath(self._path))
            os.makedirs(parent, exist_ok=True)
        self._clock = clock
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            self._path,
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
                    CREATE TABLE IF NOT EXISTS edge_applied_desired_state (
                        node_id TEXT PRIMARY KEY,
                        applied_version INTEGER NOT NULL,
                        config_version INTEGER,
                        etag TEXT,
                        payload_json TEXT NOT NULL,
                        convergence_state TEXT NOT NULL,
                        error TEXT,
                        last_rejected_version INTEGER,
                        last_rejected_reason TEXT,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                self._connection.commit()
        except BaseException:
            self._connection.close()
            raise

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def path(self) -> str:
        return self._path

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def applied_version(self) -> int:
        with self._lock:
            self._ensure_open_locked()
            return int(self._row_locked()["applied_version"])

    @property
    def applied_state(self) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open_locked()
            raw = str(self._row_locked()["payload_json"])
            parsed = cast(dict[str, Any] | None, json.loads(raw))
            return None if parsed is None else copy.deepcopy(parsed)

    def status(self) -> EdgeDesiredStateStatus:
        with self._lock:
            self._ensure_open_locked()
            row = self._row_locked()
            config_raw = row["config_version"]
            etag_raw = row["etag"]
            error_raw = row["error"]
            rejected_raw = row["last_rejected_version"]
            rejection_reason_raw = row["last_rejected_reason"]
            try:
                state = ConvergenceState(str(row["convergence_state"]))
            except ValueError:
                state = ConvergenceState.PENDING
            return EdgeDesiredStateStatus(
                node_id=self._node_id,
                applied_version=int(row["applied_version"]),
                convergence_state=state,
                config_version=None if config_raw is None else int(config_raw),
                etag=None if etag_raw is None else str(etag_raw),
                error=None if error_raw is None else str(error_raw),
                last_rejected_version=(
                    None if rejected_raw is None else int(rejected_raw)
                ),
                last_rejected_reason=(
                    None if rejection_reason_raw is None else str(rejection_reason_raw)
                ),
                updated_at=float(row["updated_at"]),
            )

    def apply(
        self,
        desired_state: Mapping[str, Any],
        *,
        apply_callback: Callable[[dict[str, Any]], None] | None = None,
        now: float | None = None,
    ) -> EdgeApplyResult:
        """Apply desired state if it is newer, valid, and the callback succeeds."""
        if not isinstance(desired_state, Mapping):
            raise InvalidDesiredStateError("desired state must be a mapping")
        payload = copy.deepcopy(dict(desired_state))
        payload_node_id = payload.get("node_id")
        if payload_node_id != self._node_id:
            raise InvalidDesiredStateError(
                f"desired state targets {payload_node_id!r}, not {self._node_id!r}"
            )
        desired_version = _validate_desired_version(payload.get("desired_version"))
        timestamp = _timestamp_from(self._clock, now)
        with self._lock:
            self._ensure_open_locked()
            row = self._row_locked()
            applied_version = int(row["applied_version"])
            if desired_version <= applied_version:
                reason = (
                    f"stale desired state version {desired_version} "
                    f"after applied version {applied_version}"
                )
                self._record_rejection_locked(
                    row,
                    desired_version=desired_version,
                    reason=reason,
                    state=ConvergenceState.PENDING
                    if str(row["convergence_state"]) == ConvergenceState.CONVERGED.value
                    else ConvergenceState(str(row["convergence_state"])),
                    timestamp=timestamp,
                )
                return EdgeApplyResult(
                    outcome=EdgeApplyOutcome.STALE_REJECTED,
                    applied_version=applied_version,
                    desired_version=desired_version,
                    error=reason,
                    applied=False,
                    stale=True,
                )
            try:
                _validate_payload_structure(payload, self._node_id)
            except InvalidDesiredStateError as err:
                reason = str(err)
                self._record_rejection_locked(
                    row,
                    desired_version=desired_version,
                    reason=reason,
                    state=ConvergenceState.CONFIG_REJECTED,
                    error=reason,
                    timestamp=timestamp,
                )
                return EdgeApplyResult(
                    outcome=EdgeApplyOutcome.CONFIG_REJECTED,
                    applied_version=applied_version,
                    desired_version=desired_version,
                    error=reason,
                    applied=False,
                    stale=False,
                )
            if apply_callback is not None:
                try:
                    apply_callback(copy.deepcopy(payload))
                except Exception as err:
                    reason = f"desired state apply failed: {err}"
                    self._record_rejection_locked(
                        row,
                        desired_version=desired_version,
                        reason=reason,
                        state=ConvergenceState.APPLY_FAILED,
                        error=reason,
                        timestamp=timestamp,
                    )
                    return EdgeApplyResult(
                        outcome=EdgeApplyOutcome.APPLY_FAILED,
                        applied_version=applied_version,
                        desired_version=desired_version,
                        error=reason,
                        applied=False,
                        stale=False,
                    )
            self._connection.execute(
                """
                UPDATE edge_applied_desired_state
                SET applied_version = ?, config_version = ?, etag = ?,
                    payload_json = ?, convergence_state = ?, error = NULL,
                    updated_at = ?
                WHERE node_id = ?
                """,
                (
                    desired_version,
                    int(payload["config_version"]),
                    str(payload.get("etag") or ""),
                    json.dumps(
                        payload,
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ),
                    ConvergenceState.CONVERGED.value,
                    timestamp,
                    self._node_id,
                ),
            )
            self._connection.commit()
            return EdgeApplyResult(
                outcome=EdgeApplyOutcome.APPLIED,
                applied_version=desired_version,
                desired_version=desired_version,
                error=None,
                applied=True,
                stale=False,
            )

    def report_payload(self, *, include_state: bool = False) -> dict[str, Any]:
        """Build an acknowledgement payload for the control plane."""
        status = self.status()
        payload: dict[str, Any] = {"applied_version": status.applied_version}
        if include_state:
            payload["state"] = status.convergence_state.value
        if status.error is not None:
            payload["error"] = status.error
        return payload

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()

    def __enter__(self) -> EdgeDesiredStateApplier:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise DesiredStateClosedError("edge desired state applier is closed")

    def _row_locked(self) -> sqlite3.Row:
        row = self._connection.execute(
            "SELECT * FROM edge_applied_desired_state WHERE node_id = ?",
            (self._node_id,),
        ).fetchone()
        if row is not None:
            return cast(sqlite3.Row, row)
        timestamp = _timestamp_from(self._clock, None)
        self._connection.execute(
            """
            INSERT INTO edge_applied_desired_state (
                node_id, applied_version, config_version, etag, payload_json,
                convergence_state, error, last_rejected_version,
                last_rejected_reason, updated_at
            ) VALUES (?, 0, NULL, NULL, 'null', ?, NULL, NULL, NULL, ?)
            """,
            (self._node_id, ConvergenceState.PENDING.value, timestamp),
        )
        self._connection.commit()
        inserted = self._connection.execute(
            "SELECT * FROM edge_applied_desired_state WHERE node_id = ?",
            (self._node_id,),
        ).fetchone()
        if inserted is None:
            raise DesiredStateError("failed to initialize edge desired state row")
        return cast(sqlite3.Row, inserted)

    def _record_rejection_locked(
        self,
        row: sqlite3.Row,
        *,
        desired_version: int,
        reason: str,
        state: ConvergenceState,
        timestamp: float,
        error: str | None = None,
    ) -> None:
        base_error = error if error is not None else row["error"]
        self._connection.execute(
            """
            UPDATE edge_applied_desired_state
            SET convergence_state = ?, error = ?,
                last_rejected_version = ?, last_rejected_reason = ?,
                updated_at = ?
            WHERE node_id = ?
            """,
            (
                state.value,
                None if base_error is None else str(base_error),
                desired_version,
                reason,
                timestamp,
                self._node_id,
            ),
        )
        self._connection.commit()
