"""SQLite-backed local state store for edge configuration and checkpoints."""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

logger = logging.getLogger(__name__)


class LocalStateError(RuntimeError):
    """Base error for local state store operations."""


class LocalStateClosedError(LocalStateError):
    """Raised when operating on a closed local state store."""


class InvalidLocalStateError(LocalStateError, ValueError):
    """Raised when local state input is invalid."""


@dataclass(frozen=True, slots=True)
class StateEntry:
    """One versioned generic state value."""

    namespace: str
    key: str
    value: Any
    version: int
    updated_at: float


@dataclass(frozen=True, slots=True)
class PersistedConfig:
    """Persisted last valid configuration snapshot."""

    version: int
    etag: str
    node_id: str | None
    snapshot: dict[str, Any]
    saved_at: float


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """Persisted resumable checkpoint payload."""

    name: str
    payload: Any
    sequence: int
    updated_at: float


@dataclass(frozen=True, slots=True)
class LocalStartupState:
    """State recovered locally when an edge node starts without the center."""

    config: PersistedConfig | None
    checkpoints: tuple[Checkpoint, ...]
    state_entries: tuple[StateEntry, ...]


_SCHEMA = """
CREATE TABLE IF NOT EXISTS state_values (
    namespace TEXT NOT NULL,
    key TEXT NOT NULL,
    value_json TEXT NOT NULL,
    version INTEGER NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (namespace, key)
);
CREATE TABLE IF NOT EXISTS config_snapshots (
    node_key TEXT NOT NULL,
    version INTEGER NOT NULL,
    etag TEXT NOT NULL,
    node_id TEXT,
    snapshot_json TEXT NOT NULL,
    saved_at REAL NOT NULL,
    PRIMARY KEY (node_key, version)
);
CREATE TABLE IF NOT EXISTS checkpoints (
    name TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
"""


class LocalStateStore:
    """Persists edge configuration, checkpoints, and local state in SQLite.

    The store has no network dependency, so an edge node can reopen it and
    recover the last valid configuration, checkpoints, and generic state
    during an offline start.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not callable(clock):
            raise InvalidLocalStateError("clock must be callable")
        raw_path = os.fspath(path)
        if raw_path == ":memory:":
            self._path = Path(":memory:")
            sqlite_path = ":memory:"
        else:
            self._path = Path(raw_path).expanduser().resolve()
            self._path.parent.mkdir(parents=True, exist_ok=True)
            sqlite_path = str(self._path)
        self._lock = threading.RLock()
        self._clock = clock
        self._closed = False
        self._connection = sqlite3.connect(
            sqlite_path,
            timeout=10.0,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=NORMAL")
            self._connection.executescript(_SCHEMA)
        except Exception:
            self._connection.close()
            self._closed = True
            raise

    @property
    def path(self) -> Path:
        return self._path

    @property
    def closed(self) -> bool:
        return self._closed

    def save_config(
        self,
        snapshot: Mapping[str, Any],
        *,
        version: int,
        etag: str,
        node_id: str | None = None,
    ) -> PersistedConfig:
        """Persist a configuration snapshot for a node or node-neutral config."""
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise InvalidLocalStateError("config version must be a positive integer")
        if not isinstance(etag, str) or not etag.strip():
            raise InvalidLocalStateError("config etag must not be empty")
        if node_id is not None and (
            not isinstance(node_id, str) or not node_id.strip()
        ):
            raise InvalidLocalStateError("node_id must not be empty")
        try:
            payload = dict(snapshot)
        except (TypeError, ValueError) as exc:
            raise InvalidLocalStateError("config snapshot must be a mapping") from exc
        snapshot_json = self._serialize(payload, "config snapshot")
        saved_at = self._now()
        node_key = "" if node_id is None else node_id

        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    self._connection.execute(
                        """
                        INSERT INTO config_snapshots (
                            node_key, version, etag, node_id, snapshot_json,
                            saved_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(node_key, version) DO UPDATE SET
                            etag = excluded.etag,
                            node_id = excluded.node_id,
                            snapshot_json = excluded.snapshot_json,
                            saved_at = excluded.saved_at
                        """,
                        (
                            node_key,
                            version,
                            etag,
                            node_id,
                            snapshot_json,
                            saved_at,
                        ),
                    )
            except sqlite3.Error as exc:
                raise LocalStateError("failed to save config snapshot") from exc

        return PersistedConfig(
            version=version,
            etag=etag,
            node_id=node_id,
            snapshot=cast(dict[str, Any], self._deserialize(snapshot_json, "config")),
            saved_at=saved_at,
        )

    def load_config(self, *, node_id: str | None = None) -> PersistedConfig | None:
        """Load the highest-version persisted config snapshot."""
        if node_id is not None and (
            not isinstance(node_id, str) or not node_id.strip()
        ):
            raise InvalidLocalStateError("node_id must not be empty")
        node_key = "" if node_id is None else node_id
        with self._lock:
            self._ensure_open_locked()
            try:
                row = self._connection.execute(
                    """
                    SELECT * FROM config_snapshots
                    WHERE node_key = ?
                    ORDER BY version DESC
                    LIMIT 1
                    """,
                    (node_key,),
                ).fetchone()
            except sqlite3.Error as exc:
                raise LocalStateError("failed to load config snapshot") from exc
        if row is None:
            return None
        return self._row_to_config(row)

    def list_config_versions(
        self,
        *,
        node_id: str | None = None,
        limit: int | None = None,
    ) -> tuple[PersistedConfig, ...]:
        """List persisted config versions for a node in ascending version order."""
        if node_id is not None and (
            not isinstance(node_id, str) or not node_id.strip()
        ):
            raise InvalidLocalStateError("node_id must not be empty")
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
        ):
            raise InvalidLocalStateError("limit must be at least 1")
        node_key = "" if node_id is None else node_id
        query = "SELECT * FROM config_snapshots WHERE node_key = ? ORDER BY version ASC"
        parameters: list[object] = [node_key]
        if limit is not None:
            query += " LIMIT ?"
            parameters.append(limit)
        with self._lock:
            self._ensure_open_locked()
            try:
                rows = cast(
                    list[sqlite3.Row],
                    self._connection.execute(query, parameters).fetchall(),
                )
            except sqlite3.Error as exc:
                raise LocalStateError("failed to list config snapshots") from exc
        return tuple(self._row_to_config(row) for row in rows)

    def save_checkpoint(
        self,
        name: str,
        payload: Any,
        *,
        sequence: int | None = None,
    ) -> Checkpoint:
        """Persist a named checkpoint with a monotonic sequence number."""
        if not isinstance(name, str) or not name.strip():
            raise InvalidLocalStateError("checkpoint name must not be empty")
        if sequence is not None and (
            isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0
        ):
            raise InvalidLocalStateError("checkpoint sequence must not be negative")
        payload_json = self._serialize(payload, "checkpoint payload")
        updated_at = self._now()

        with self._lock:
            self._ensure_open_locked()
            try:
                row = self._connection.execute(
                    "SELECT sequence FROM checkpoints WHERE name = ?",
                    (name,),
                ).fetchone()
            except sqlite3.Error as exc:
                raise LocalStateError("failed to read checkpoint") from exc
            previous_sequence = 0 if row is None else int(row["sequence"])
            if sequence is None:
                resolved_sequence = previous_sequence + 1
            elif row is not None and sequence < previous_sequence:
                raise InvalidLocalStateError("checkpoint sequence must not decrease")
            else:
                resolved_sequence = sequence
            try:
                with self._connection:
                    self._connection.execute(
                        """
                        INSERT INTO checkpoints (
                            name, payload_json, sequence, updated_at
                        ) VALUES (?, ?, ?, ?)
                        ON CONFLICT(name) DO UPDATE SET
                            payload_json = excluded.payload_json,
                            sequence = excluded.sequence,
                            updated_at = excluded.updated_at
                        """,
                        (
                            name,
                            payload_json,
                            resolved_sequence,
                            updated_at,
                        ),
                    )
            except sqlite3.Error as exc:
                raise LocalStateError("failed to save checkpoint") from exc

        return Checkpoint(
            name=name,
            payload=self._deserialize(payload_json, "checkpoint"),
            sequence=resolved_sequence,
            updated_at=updated_at,
        )

    def load_checkpoint(self, name: str) -> Checkpoint | None:
        """Load a checkpoint by name."""
        if not isinstance(name, str) or not name.strip():
            raise InvalidLocalStateError("checkpoint name must not be empty")
        with self._lock:
            self._ensure_open_locked()
            try:
                row = self._connection.execute(
                    "SELECT * FROM checkpoints WHERE name = ?",
                    (name,),
                ).fetchone()
            except sqlite3.Error as exc:
                raise LocalStateError("failed to load checkpoint") from exc
        if row is None:
            return None
        return self._row_to_checkpoint(row)

    def delete_checkpoint(self, name: str) -> bool:
        if not isinstance(name, str) or not name.strip():
            raise InvalidLocalStateError("checkpoint name must not be empty")
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute(
                        "DELETE FROM checkpoints WHERE name = ?",
                        (name,),
                    )
            except sqlite3.Error as exc:
                raise LocalStateError("failed to delete checkpoint") from exc
            return cursor.rowcount > 0

    def list_checkpoints(self) -> tuple[Checkpoint, ...]:
        with self._lock:
            self._ensure_open_locked()
            try:
                rows = cast(
                    list[sqlite3.Row],
                    self._connection.execute(
                        "SELECT * FROM checkpoints ORDER BY name ASC"
                    ).fetchall(),
                )
            except sqlite3.Error as exc:
                raise LocalStateError("failed to list checkpoints") from exc
        return tuple(self._row_to_checkpoint(row) for row in rows)

    def put_state(self, namespace: str, key: str, value: Any) -> StateEntry:
        """Persist a generic JSON state value with an incremented version."""
        self._validate_state_key(namespace, key)
        value_json = self._serialize(value, "state value")
        updated_at = self._now()
        with self._lock:
            self._ensure_open_locked()
            try:
                row = self._connection.execute(
                    """
                    SELECT version FROM state_values
                    WHERE namespace = ? AND key = ?
                    """,
                    (namespace, key),
                ).fetchone()
                version = 1 if row is None else int(row["version"]) + 1
                with self._connection:
                    self._connection.execute(
                        """
                        INSERT INTO state_values (
                            namespace, key, value_json, version, updated_at
                        ) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(namespace, key) DO UPDATE SET
                            value_json = excluded.value_json,
                            version = excluded.version,
                            updated_at = excluded.updated_at
                        """,
                        (
                            namespace,
                            key,
                            value_json,
                            version,
                            updated_at,
                        ),
                    )
            except sqlite3.Error as exc:
                raise LocalStateError("failed to save state value") from exc
        return StateEntry(
            namespace=namespace,
            key=key,
            value=self._deserialize(value_json, "state value"),
            version=version,
            updated_at=updated_at,
        )

    def get_state_entry(self, namespace: str, key: str) -> StateEntry | None:
        self._validate_state_key(namespace, key)
        with self._lock:
            self._ensure_open_locked()
            try:
                row = self._connection.execute(
                    """
                    SELECT * FROM state_values
                    WHERE namespace = ? AND key = ?
                    """,
                    (namespace, key),
                ).fetchone()
            except sqlite3.Error as exc:
                raise LocalStateError("failed to read state value") from exc
        if row is None:
            return None
        return self._row_to_state_entry(row)

    def get_state(self, namespace: str, key: str, default: Any = None) -> Any:
        entry = self.get_state_entry(namespace, key)
        if entry is None:
            return default
        return entry.value

    def delete_state(self, namespace: str, key: str) -> bool:
        self._validate_state_key(namespace, key)
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute(
                        "DELETE FROM state_values WHERE namespace = ? AND key = ?",
                        (namespace, key),
                    )
            except sqlite3.Error as exc:
                raise LocalStateError("failed to delete state value") from exc
            return cursor.rowcount > 0

    def delete_namespace(self, namespace: str) -> int:
        """Delete all state values in a namespace and return the row count."""
        if not isinstance(namespace, str) or not namespace.strip():
            raise InvalidLocalStateError("namespace must not be empty")
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute(
                        "DELETE FROM state_values WHERE namespace = ?",
                        (namespace,),
                    )
            except sqlite3.Error as exc:
                raise LocalStateError("failed to delete state namespace") from exc
            return max(0, cursor.rowcount)

    def delete_state_prefix(self, namespace: str, prefix: str) -> int:
        """Delete state values in a namespace whose keys start with prefix."""
        if not isinstance(namespace, str) or not namespace.strip():
            raise InvalidLocalStateError("namespace must not be empty")
        if not isinstance(prefix, str) or not prefix:
            raise InvalidLocalStateError("state key prefix must not be empty")
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute(
                        """
                        DELETE FROM state_values
                        WHERE namespace = ? AND substr(key, 1, ?) = ?
                        """,
                        (namespace, len(prefix), prefix),
                    )
            except sqlite3.Error as exc:
                raise LocalStateError(
                    "failed to delete state values by prefix"
                ) from exc
            return max(0, cursor.rowcount)

    def list_state(self, namespace: str | None = None) -> tuple[StateEntry, ...]:
        if namespace is not None and (
            not isinstance(namespace, str) or not namespace.strip()
        ):
            raise InvalidLocalStateError("namespace must not be empty")
        query = "SELECT * FROM state_values"
        parameters: list[object] = []
        if namespace is not None:
            query += " WHERE namespace = ?"
            parameters.append(namespace)
        query += " ORDER BY namespace ASC, key ASC"
        with self._lock:
            self._ensure_open_locked()
            try:
                rows = cast(
                    list[sqlite3.Row],
                    self._connection.execute(query, parameters).fetchall(),
                )
            except sqlite3.Error as exc:
                raise LocalStateError("failed to list state values") from exc
        return tuple(self._row_to_state_entry(row) for row in rows)

    def startup_state(self, *, node_id: str | None = None) -> LocalStartupState:
        """Return local state required for an offline edge node start."""
        with self._lock:
            self._ensure_open_locked()
            return LocalStartupState(
                config=self.load_config(node_id=node_id),
                checkpoints=self.list_checkpoints(),
                state_entries=self.list_state(),
            )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()

    def __enter__(self) -> LocalStateStore:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise LocalStateClosedError("local state store is closed")

    def _now(self) -> float:
        now = self._clock()
        if not math.isfinite(now):
            raise InvalidLocalStateError("clock must return a finite timestamp")
        return float(now)

    @staticmethod
    def _validate_state_key(namespace: str, key: str) -> None:
        if not isinstance(namespace, str) or not namespace.strip():
            raise InvalidLocalStateError("namespace must not be empty")
        if not isinstance(key, str) or not key.strip():
            raise InvalidLocalStateError("state key must not be empty")

    @staticmethod
    def _serialize(value: Any, label: str) -> str:
        try:
            return json.dumps(value, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise InvalidLocalStateError(f"{label} must be JSON serializable") from exc

    @staticmethod
    def _deserialize(raw: str, label: str) -> Any:
        try:
            return json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise LocalStateError(f"failed to decode {label}") from exc

    @classmethod
    def _row_to_config(cls, row: sqlite3.Row) -> PersistedConfig:
        node_id_raw = row["node_id"]
        snapshot = cls._deserialize(str(row["snapshot_json"]), "config snapshot")
        if not isinstance(snapshot, dict):
            raise LocalStateError("persisted config snapshot is not an object")
        return PersistedConfig(
            version=int(row["version"]),
            etag=str(row["etag"]),
            node_id=None if node_id_raw is None else str(node_id_raw),
            snapshot=cast(dict[str, Any], snapshot),
            saved_at=float(row["saved_at"]),
        )

    @classmethod
    def _row_to_checkpoint(cls, row: sqlite3.Row) -> Checkpoint:
        return Checkpoint(
            name=str(row["name"]),
            payload=cls._deserialize(str(row["payload_json"]), "checkpoint payload"),
            sequence=int(row["sequence"]),
            updated_at=float(row["updated_at"]),
        )

    @classmethod
    def _row_to_state_entry(cls, row: sqlite3.Row) -> StateEntry:
        return StateEntry(
            namespace=str(row["namespace"]),
            key=str(row["key"]),
            value=cls._deserialize(str(row["value_json"]), "state value"),
            version=int(row["version"]),
            updated_at=float(row["updated_at"]),
        )
