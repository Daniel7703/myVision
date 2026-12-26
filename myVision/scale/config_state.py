"""Versioned configuration state, scoped reads, and node desired state."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from myVision.config import FrigateConfig
from myVision.scale.config_policy import resolve_camera_policies
from myVision.scale.config_query import ConfigQueryError, ConfigScope
from myVision.util.builtin import clean_camera_user_pass

logger = logging.getLogger(__name__)

DEFAULT_HISTORY_LIMIT = 50
SCOPED_SECTIONS = frozenset({"sites", "edge_nodes", "cameras"})

_CONFIG_STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS scale_config_state (
    state_key TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    input_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS scale_config_history (
    version INTEGER PRIMARY KEY,
    snapshot_json TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""


def _snapshot(config: FrigateConfig) -> dict[str, Any]:
    dumped = config.model_dump(mode="json", warnings="none", exclude_none=True)
    return copy.deepcopy(dumped)


def _config_input(config: FrigateConfig) -> dict[str, Any]:
    dumped = config.model_dump(
        mode="json", warnings="none", exclude_none=True, exclude_unset=True
    )
    return copy.deepcopy(dumped)


def _mapping_section(data: Mapping[str, Any], key: str) -> dict[str, Any]:
    section = data.get(key)
    if not isinstance(section, dict):
        return {}
    return dict(section)


def _iter_leaf_paths(value: Any, prefix: str) -> list[str]:
    if isinstance(value, dict):
        if not value:
            return [prefix]
        paths: list[str] = []
        for key in sorted(value):
            paths.extend(_iter_leaf_paths(value[key], f"{prefix}.{key}"))
        return paths
    if isinstance(value, list):
        if not value:
            return [prefix]
        paths = []
        for index, item in enumerate(value):
            paths.extend(_iter_leaf_paths(item, f"{prefix}.{index}"))
        return paths
    return [prefix]


def _diff_paths(
    old_value: Any, new_value: Any, prefix: str = ""
) -> list[dict[str, str]]:
    changes: list[dict[str, str]] = []

    def add(path: str, action: str) -> None:
        changes.append({"path": path, "action": action})

    def walk(left: Any, right: Any, path: str) -> None:
        if isinstance(left, dict) and isinstance(right, dict):
            for key in sorted(set(left) | set(right)):
                child_path = f"{path}.{key}" if path else key
                if key not in left:
                    for leaf in _iter_leaf_paths(right[key], child_path):
                        add(leaf, "added")
                elif key not in right:
                    for leaf in _iter_leaf_paths(left[key], child_path):
                        add(leaf, "removed")
                else:
                    walk(left[key], right[key], child_path)
            return

        if isinstance(left, list) and isinstance(right, list):
            length = max(len(left), len(right))
            for index in range(length):
                child_path = f"{path}.{index}" if path else str(index)
                if index >= len(left):
                    for leaf in _iter_leaf_paths(right[index], child_path):
                        add(leaf, "added")
                elif index >= len(right):
                    for leaf in _iter_leaf_paths(left[index], child_path):
                        add(leaf, "removed")
                else:
                    walk(left[index], right[index], child_path)
            return

        if left != right:
            if path:
                add(path, "updated")

    walk(old_value, new_value, prefix)
    changes.sort(key=lambda change: (change["path"], change["action"]))
    return changes


def _camera_site(snapshot: Mapping[str, Any], camera_id: str) -> str | None:
    cameras = snapshot.get("cameras")
    if not isinstance(cameras, Mapping):
        return None
    camera = cameras.get(camera_id)
    if not isinstance(camera, Mapping):
        return None
    site = camera.get("site")
    return site if isinstance(site, str) else None


def _node_site(snapshot: Mapping[str, Any], node_id: str) -> str | None:
    nodes = snapshot.get("edge_nodes")
    if not isinstance(nodes, Mapping):
        return None
    node = nodes.get(node_id)
    if not isinstance(node, Mapping):
        return None
    site = node.get("site")
    return site if isinstance(site, str) else None


def _target_site_for_scope(
    scope: ConfigScope,
    old_snapshot: Mapping[str, Any],
    new_snapshot: Mapping[str, Any],
) -> str | None:
    if scope.site_id is not None:
        return scope.site_id
    if scope.camera_id is not None:
        return _camera_site(new_snapshot, scope.camera_id) or _camera_site(
            old_snapshot, scope.camera_id
        )
    return None


def _path_visible(
    path: str,
    scope: ConfigScope,
    old_snapshot: Mapping[str, Any],
    new_snapshot: Mapping[str, Any],
) -> bool:
    if scope.site_id is None and scope.camera_id is None:
        return True

    parts = path.split(".")
    if not parts or parts[0] not in SCOPED_SECTIONS:
        return True
    if len(parts) < 2:
        return False

    section = parts[0]
    resource_id = parts[1]
    target_site = _target_site_for_scope(scope, old_snapshot, new_snapshot)

    if section == "cameras":
        if scope.camera_id is not None and resource_id == scope.camera_id:
            return True
        camera_site = _camera_site(new_snapshot, resource_id) or _camera_site(
            old_snapshot, resource_id
        )
        return target_site is not None and camera_site == target_site

    if section == "sites":
        return target_site is not None and resource_id == target_site

    node_site = _node_site(new_snapshot, resource_id) or _node_site(
        old_snapshot, resource_id
    )
    return target_site is not None and node_site == target_site


def matches_if_none_match(header: str | None, etag: str) -> bool:
    """Return whether an ``If-None-Match`` header matches ``etag``."""
    if not header:
        return False
    normalized_etag = etag.strip().removeprefix("W/").strip('"')
    for part in header.split(","):
        token = part.strip()
        if not token:
            continue
        if token == "*":
            return True
        normalized_token = token.removeprefix("W/").strip('"')
        if normalized_token == normalized_etag:
            return True
    return False


class ConfigState:
    """Tracks configuration versions, history, scoped views, and node state.

    When ``store_path`` is provided, the current version and bounded history
    are stored in SQLite so control-plane replicas share one configuration
    timeline. Without a store path the state remains process-local.
    """

    def __init__(
        self,
        config: FrigateConfig,
        *,
        history_limit: int = DEFAULT_HISTORY_LIMIT,
        store_path: str | os.PathLike[str] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if history_limit < 1:
            raise ValueError("history_limit must be at least 1")
        if not callable(clock):
            raise ValueError("clock must be callable")
        self._config = config
        self._history_limit = history_limit
        self._version = 1
        self._clock = clock
        snapshot = _snapshot(config)
        self._current_snapshot = snapshot
        self._current_input = _config_input(config)
        self._history: dict[int, dict[str, Any]] = {1: snapshot}
        self._store_lock = threading.RLock()
        self._store_connection: sqlite3.Connection | None = None
        self._store_path: str | None = None
        self._closed = False
        resolved_store = None if store_path is None else os.fspath(store_path)
        if (
            resolved_store is not None
            and resolved_store not in ("", ":memory:")
            and not resolved_store.startswith("file:")
        ):
            Path(resolved_store).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
            self._open_store(resolved_store)

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def store_path(self) -> str | None:
        return self._store_path

    def _open_store(self, path: str) -> None:
        connection = sqlite3.connect(
            path, check_same_thread=False, timeout=5.0, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        with self._store_lock:
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.executescript(_CONFIG_STATE_SCHEMA)
            columns = {
                str(row["name"])
                for row in connection.execute(
                    "PRAGMA table_info(scale_config_state)"
                ).fetchall()
            }
            if "input_json" not in columns:
                connection.execute(
                    "ALTER TABLE scale_config_state "
                    "ADD COLUMN input_json TEXT NOT NULL DEFAULT '{}'"
                )
            self._store_connection = connection
            self._store_path = path
            self._initialize_store_locked()

    @staticmethod
    def _sanitize_snapshot_for_validation(
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        payload = copy.deepcopy(snapshot)
        auth = payload.get("auth")
        if isinstance(auth, dict):
            roles = auth.get("roles")
            if isinstance(roles, dict):
                for reserved_role in ("admin", "viewer"):
                    roles.pop(reserved_role, None)
        live = payload.get("live")
        if isinstance(live, dict) and live.get("streams") == []:
            live["streams"] = {}
        cameras = payload.get("cameras")
        if isinstance(cameras, dict):
            for camera in cameras.values():
                if not isinstance(camera, dict):
                    continue
                camera_live = camera.get("live")
                if isinstance(camera_live, dict) and camera_live.get("streams") == []:
                    camera_live["streams"] = {}
                onvif = camera.get("onvif")
                if isinstance(onvif, dict):
                    autotracking = onvif.get("autotracking")
                    if (
                        isinstance(autotracking, dict)
                        and autotracking.get("movement_weights") == []
                    ):
                        autotracking.pop("movement_weights", None)
        return payload

    @classmethod
    def _config_from_snapshot(
        cls,
        snapshot: dict[str, Any],
        input_snapshot: dict[str, Any] | None = None,
    ) -> FrigateConfig:
        from myVision.config import FrigateConfig

        try:
            sanitized = cls._sanitize_snapshot_for_validation(snapshot)
            return FrigateConfig.model_validate(sanitized)
        except Exception:
            if input_snapshot:
                return FrigateConfig.model_validate(copy.deepcopy(input_snapshot))
            raise

    def _load_store_rows_locked(
        self, connection: sqlite3.Connection
    ) -> tuple[int, dict[str, Any], dict[str, Any], dict[int, dict[str, Any]]]:
        current = connection.execute(
            "SELECT version, snapshot_json, input_json FROM scale_config_state WHERE state_key = 'current'"
        ).fetchone()
        if current is None:
            raise ValueError("config state store is not initialized")
        version = int(current["version"])
        current_snapshot = json.loads(str(current["snapshot_json"]))
        if not isinstance(current_snapshot, dict):
            raise ValueError("persisted config snapshot must be an object")
        current_input = json.loads(str(current["input_json"]))
        if not isinstance(current_input, dict):
            current_input = {}
        history_rows = cast(
            list[sqlite3.Row],
            connection.execute(
                "SELECT version, snapshot_json FROM scale_config_history ORDER BY version"
            ).fetchall(),
        )
        history: dict[int, dict[str, Any]] = {}
        for row in history_rows:
            parsed = json.loads(str(row["snapshot_json"]))
            if isinstance(parsed, dict):
                history[int(row["version"])] = parsed
        history[version] = current_snapshot
        return version, current_snapshot, current_input, history

    def _initialize_store_locked(self) -> None:
        connection = self._store_connection
        if connection is None:
            return
        timestamp = float(self._clock())
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                "SELECT version, snapshot_json, input_json FROM scale_config_state WHERE state_key = 'current'"
            ).fetchone()
            if row is None:
                snapshot_json = json.dumps(
                    self._current_snapshot,
                    separators=(",", ":"),
                    sort_keys=True,
                )
                input_json = json.dumps(
                    self._current_input,
                    separators=(",", ":"),
                    sort_keys=True,
                )
                connection.execute(
                    """
                    INSERT INTO scale_config_state (
                        state_key, version, snapshot_json, input_json, updated_at
                    ) VALUES ('current', 1, ?, ?, ?)
                    """,
                    (snapshot_json, input_json, timestamp),
                )
                connection.execute(
                    """
                    INSERT OR REPLACE INTO scale_config_history (
                        version, snapshot_json, created_at
                    ) VALUES (1, ?, ?)
                    """,
                    (snapshot_json, timestamp),
                )
                connection.execute("COMMIT")
                return
            (
                version,
                snapshot,
                input_snapshot,
                history,
            ) = self._load_store_rows_locked(connection)
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        self._version = version
        self._current_snapshot = snapshot
        self._current_input = input_snapshot
        self._history = history
        self._config = self._config_from_snapshot(snapshot, input_snapshot)

    def _sync_locked(self) -> None:
        connection = self._store_connection
        if connection is None:
            return
        if self._closed:
            raise ValueError("config state store is closed")
        row = connection.execute(
            "SELECT version, snapshot_json, input_json FROM scale_config_state WHERE state_key = 'current'"
        ).fetchone()
        if row is None:
            return
        version = int(row["version"])
        snapshot = json.loads(str(row["snapshot_json"]))
        if not isinstance(snapshot, dict):
            raise ValueError("persisted config snapshot must be an object")
        input_snapshot = json.loads(str(row["input_json"]))
        if not isinstance(input_snapshot, dict):
            input_snapshot = {}
        if version == self._version and snapshot == self._current_snapshot:
            return
        self._version = version
        self._current_snapshot = snapshot
        self._current_input = input_snapshot
        self._history = self._load_history_locked(connection, version, snapshot)
        self._config = self._config_from_snapshot(snapshot, input_snapshot)

    def _load_history_locked(
        self,
        connection: sqlite3.Connection,
        version: int,
        current_snapshot: dict[str, Any],
    ) -> dict[int, dict[str, Any]]:
        rows = cast(
            list[sqlite3.Row],
            connection.execute(
                "SELECT version, snapshot_json FROM scale_config_history ORDER BY version"
            ).fetchall(),
        )
        history: dict[int, dict[str, Any]] = {}
        for row in rows:
            parsed = json.loads(str(row["snapshot_json"]))
            if isinstance(parsed, dict):
                history[int(row["version"])] = parsed
        history[version] = current_snapshot
        return history

    def sync(self) -> None:
        """Refresh in-memory state from the shared config store, if any."""
        with self._store_lock:
            self._sync_locked()

    def close(self) -> None:
        with self._store_lock:
            if self._closed:
                return
            self._closed = True
            if self._store_connection is not None:
                self._store_connection.close()
                self._store_connection = None

    @property
    def config(self) -> FrigateConfig:
        with self._store_lock:
            self._sync_locked()
            return self._config

    @property
    def version(self) -> int:
        with self._store_lock:
            self._sync_locked()
            return self._version

    @property
    def snapshot(self) -> dict[str, Any]:
        with self._store_lock:
            self._sync_locked()
            return copy.deepcopy(self._current_snapshot)

    def _trim_history(self) -> None:
        minimum = self._version - self._history_limit + 1
        for old_version in list(self._history):
            if old_version < minimum:
                del self._history[old_version]

    def update(self, config: FrigateConfig) -> bool:
        """Install ``config`` and bump the version when its content changed."""
        snapshot = _snapshot(config)
        input_snapshot = _config_input(config)
        with self._store_lock:
            connection = self._store_connection
            if connection is None:
                self._config = config
                if snapshot == self._current_snapshot:
                    return False
                self._version += 1
                self._current_snapshot = snapshot
                self._current_input = input_snapshot
                self._history[self._version] = snapshot
                self._trim_history()
                return True

            if self._closed:
                raise ValueError("config state store is closed")
            timestamp = float(self._clock())
            serialized = json.dumps(snapshot, separators=(",", ":"), sort_keys=True)
            serialized_input = json.dumps(
                input_snapshot, separators=(",", ":"), sort_keys=True
            )
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT version, snapshot_json FROM scale_config_state WHERE state_key = 'current'"
                ).fetchone()
                if row is None:
                    current_version = 1
                    current_snapshot: dict[str, Any] = {}
                else:
                    current_version = int(row["version"])
                    parsed = json.loads(str(row["snapshot_json"]))
                    current_snapshot = parsed if isinstance(parsed, dict) else {}
                if row is not None and current_snapshot == snapshot:
                    connection.execute("COMMIT")
                    self._config = config
                    self._sync_locked()
                    return False
                new_version = current_version + 1 if row is not None else 1
                connection.execute(
                    """
                    INSERT INTO scale_config_state (
                        state_key, version, snapshot_json, input_json, updated_at
                    ) VALUES ('current', ?, ?, ?, ?)
                    ON CONFLICT(state_key) DO UPDATE SET
                        version = excluded.version,
                        snapshot_json = excluded.snapshot_json,
                        input_json = excluded.input_json,
                        updated_at = excluded.updated_at
                    """,
                    (new_version, serialized, serialized_input, timestamp),
                )
                connection.execute(
                    """
                    INSERT OR REPLACE INTO scale_config_history (
                        version, snapshot_json, created_at
                    ) VALUES (?, ?, ?)
                    """,
                    (new_version, serialized, timestamp),
                )
                minimum = new_version - self._history_limit + 1
                connection.execute(
                    "DELETE FROM scale_config_history WHERE version < ?",
                    (minimum,),
                )
                history = self._load_history_locked(connection, new_version, snapshot)
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            self._config = config
            self._version = new_version
            self._current_snapshot = snapshot
            self._current_input = input_snapshot
            self._history = history
            return True

    def etag(
        self,
        scope: ConfigScope | None = None,
        *,
        role: str = "admin",
        node_id: str | None = None,
    ) -> str:
        effective_scope = scope or ConfigScope()
        with self._store_lock:
            self._sync_locked()
            version = self._version
        token = json.dumps(
            [
                version,
                role,
                effective_scope.site_id,
                effective_scope.camera_id,
                node_id,
            ],
            separators=(",", ":"),
            sort_keys=True,
        )
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
        return f'"cfg-{version}-{digest}"'

    def changes_since(
        self,
        since_version: int | None,
        scope: ConfigScope | None = None,
    ) -> dict[str, Any]:
        effective_scope = scope or ConfigScope()
        with self._store_lock:
            self._sync_locked()
            version = self._version
            history = dict(self._history)
            current_snapshot = self._current_snapshot
        result: dict[str, Any] = {
            "version": version,
            "etag": self.etag(effective_scope),
            "full_reload": False,
            "changes": [],
        }

        if (
            since_version is None
            or since_version < 1
            or since_version > version
            or since_version not in history
        ):
            result["full_reload"] = True
            return result

        if since_version == version:
            return result

        old_snapshot = history[since_version]
        changes = _diff_paths(old_snapshot, current_snapshot)
        result["changes"] = [
            change
            for change in changes
            if _path_visible(
                change["path"], effective_scope, old_snapshot, current_snapshot
            )
        ]
        return result

    def filter_config_for_scope(
        self, data: Mapping[str, Any], scope: ConfigScope | None
    ) -> dict[str, Any]:
        """Return a copy of an API config payload trimmed to ``scope``."""
        result = copy.deepcopy(dict(data))
        if scope is None or (scope.site_id is None and scope.camera_id is None):
            return result

        sites = _mapping_section(result, "sites")
        nodes = _mapping_section(result, "edge_nodes")
        cameras = _mapping_section(result, "cameras")

        selected_sites = dict(sites)
        selected_nodes = dict(nodes)
        selected_cameras = dict(cameras)

        if scope.camera_id is not None:
            camera = cameras.get(scope.camera_id)
            if not isinstance(camera, dict):
                raise ConfigQueryError(f"unknown camera '{scope.camera_id}'")
            camera_site = camera.get("site")
            if scope.site_id is not None and camera_site != scope.site_id:
                raise ConfigQueryError(
                    f"camera '{scope.camera_id}' does not belong to site "
                    f"'{scope.site_id}'"
                )
            selected_cameras = {scope.camera_id: camera}
            if isinstance(camera_site, str) and camera_site in sites:
                selected_sites = {camera_site: sites[camera_site]}
                selected_nodes = {
                    node_id: node
                    for node_id, node in nodes.items()
                    if isinstance(node, dict) and node.get("site") == camera_site
                }
            else:
                selected_sites = {}
                selected_nodes = {}

        if scope.site_id is not None:
            site = sites.get(scope.site_id)
            if not isinstance(site, dict):
                raise ConfigQueryError(f"unknown site '{scope.site_id}'")
            if scope.camera_id is None:
                selected_sites = {scope.site_id: site}
                selected_nodes = {
                    node_id: node
                    for node_id, node in nodes.items()
                    if isinstance(node, dict) and node.get("site") == scope.site_id
                }
                selected_cameras = {
                    camera_id: camera
                    for camera_id, camera in cameras.items()
                    if isinstance(camera, dict) and camera.get("site") == scope.site_id
                }

        result["sites"] = selected_sites
        result["edge_nodes"] = selected_nodes
        result["cameras"] = selected_cameras
        return result

    def _clean_camera_payload(self, camera_payload: dict[str, Any]) -> None:
        ffmpeg = camera_payload.get("ffmpeg")
        if not isinstance(ffmpeg, dict):
            return
        inputs = ffmpeg.get("inputs")
        if not isinstance(inputs, list):
            return
        for input_config in inputs:
            if isinstance(input_config, dict) and isinstance(
                input_config.get("path"), str
            ):
                input_config["path"] = clean_camera_user_pass(input_config["path"])

    def render_desired_state(self, node_id: str) -> dict[str, Any]:
        """Render the desired state for a registered edge node."""
        with self._store_lock:
            self._sync_locked()
        node_config = self._config.edge_nodes.get(node_id)
        if node_config is None:
            raise ConfigQueryError(f"unknown edge node '{node_id}'")

        node_payload = node_config.model_dump(
            mode="json", warnings="none", exclude_none=True
        )
        site_id = node_config.site
        cameras: list[dict[str, Any]] = []
        if site_id is not None:
            for camera_name, camera in self._config.cameras.items():
                if camera.site != site_id:
                    continue
                camera_payload = camera.model_dump(
                    mode="json", warnings="none", exclude_none=True
                )
                self._clean_camera_payload(camera_payload)
                resolved = resolve_camera_policies(self._config, camera_name)
                policies = {
                    name: {"value": policy.value, "source": policy.source}
                    for name, policy in resolved.items()
                }
                cameras.append(
                    {
                        "camera_id": camera_name,
                        "config": camera_payload,
                        "policies": policies,
                    }
                )
        cameras.sort(key=lambda item: item["camera_id"])
        return {
            "node_id": node_id,
            "config_version": self._version,
            "etag": self.etag(node_id=node_id),
            "site_id": site_id,
            "node": node_payload,
            "cameras": cameras,
        }
