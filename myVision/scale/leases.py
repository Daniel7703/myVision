"""Camera ownership leases, fencing epochs, and formal write validation."""

from __future__ import annotations

import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Any, cast


class LeaseError(RuntimeError):
    """Base error for camera lease operations."""


class LeaseClosedError(LeaseError):
    """Raised when using a closed lease manager."""


class InvalidLeaseError(LeaseError, ValueError):
    """Raised when lease identifiers, durations, or tokens are invalid."""


class LeaseNotFoundError(LeaseError, LookupError):
    """Raised when a camera has no lease record."""


class LeaseConflictError(LeaseError):
    """Raised when a lease request conflicts with the current owner or epoch."""


class FormalWriteRejectedError(LeaseError):
    """Base class for rejected formal recording or metadata writes."""


class StaleOwnerError(FormalWriteRejectedError):
    """Raised when a non-owner or stale epoch attempts a formal write."""

    def __init__(
        self,
        message: str,
        *,
        camera_id: str,
        node_id: str,
        provided_epoch: int,
        current_epoch: int | None,
        current_node_id: str | None,
        reason: str,
    ) -> None:
        super().__init__(message)
        self.camera_id = camera_id
        self.node_id = node_id
        self.epoch = provided_epoch
        self.provided_epoch = provided_epoch
        self.current_epoch = current_epoch
        self.current_node_id = current_node_id
        self.reason = reason


class LeaseExpiredError(FormalWriteRejectedError):
    """Raised when the current owner writes after lease expiration."""

    def __init__(
        self,
        message: str,
        *,
        camera_id: str,
        node_id: str,
        epoch: int,
        expires_at: float,
        grace_until: float,
        reason: str,
    ) -> None:
        super().__init__(message)
        self.camera_id = camera_id
        self.node_id = node_id
        self.epoch = epoch
        self.expires_at = expires_at
        self.grace_until = grace_until
        self.reason = reason


class LeaseState(str, Enum):
    ACTIVE = "active"
    EXPIRED = "expired"
    RELEASED = "released"
    REVOKED = "revoked"
    SUPERSEDED = "superseded"


@dataclass(frozen=True, slots=True)
class CameraLease:
    """Current ownership lease and fencing epoch for one camera."""

    camera_id: str
    site_id: str
    node_id: str
    epoch: int
    state: LeaseState
    granted_at: float
    expires_at: float
    grace_until: float
    updated_at: float

    @property
    def fencing_token(self) -> str:
        return f"{self.camera_id}:{self.epoch}"

    def is_active_at(self, now: float) -> bool:
        return self.state is LeaseState.ACTIVE and now < self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "site_id": self.site_id,
            "node_id": self.node_id,
            "epoch": self.epoch,
            "fencing_token": self.fencing_token,
            "state": self.state.value,
            "granted_at": self.granted_at,
            "expires_at": self.expires_at,
            "grace_until": self.grace_until,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True, slots=True)
class LeaseRejection:
    """Recorded rejected formal write from a stale or expired owner."""

    rejection_id: int
    camera_id: str
    node_id: str
    epoch: int | None
    reason: str
    current_node_id: str | None
    current_epoch: int | None
    write_kind: str
    recorded_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "rejection_id": self.rejection_id,
            "camera_id": self.camera_id,
            "node_id": self.node_id,
            "epoch": self.epoch,
            "reason": self.reason,
            "current_node_id": self.current_node_id,
            "current_epoch": self.current_epoch,
            "write_kind": self.write_kind,
            "recorded_at": self.recorded_at,
        }


def _validate_identifier(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise InvalidLeaseError(f"{name} must be a string")
    if not value or value != value.strip():
        raise InvalidLeaseError(
            f"{name} must be non-empty without surrounding whitespace"
        )
    if len(value) > 128:
        raise InvalidLeaseError(f"{name} is too long")
    if any(character.isspace() or character in "/\\" for character in value):
        raise InvalidLeaseError(f"{name} contains invalid characters")
    return value


def _validate_epoch(value: object, name: str = "epoch") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidLeaseError(f"{name} must be a positive integer")
    return value


def _validate_optional_epoch(value: object, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidLeaseError(f"{name} must be a non-negative integer")
    return value


def _validate_duration(value: object, name: str, *, allow_zero: bool) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidLeaseError(f"{name} must be a number")
    duration = float(value)
    if not math.isfinite(duration):
        raise InvalidLeaseError(f"{name} must be finite")
    if allow_zero:
        if duration < 0.0:
            raise InvalidLeaseError(f"{name} must not be negative")
    elif duration <= 0.0:
        raise InvalidLeaseError(f"{name} must be positive")
    return duration


def _resolve_timestamp(clock: Callable[[], float], now: float | None) -> float:
    value = clock() if now is None else now
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidLeaseError("timestamp must be a number")
    timestamp = float(value)
    if not math.isfinite(timestamp) or timestamp < 0.0:
        raise InvalidLeaseError("timestamp must be finite and non-negative")
    return timestamp


def _lease_from_row(row: sqlite3.Row) -> CameraLease:
    return CameraLease(
        camera_id=str(row["camera_id"]),
        site_id=str(row["site_id"]),
        node_id=str(row["node_id"]),
        epoch=int(row["epoch"]),
        state=LeaseState(str(row["state"])),
        granted_at=float(row["granted_at"]),
        expires_at=float(row["expires_at"]),
        grace_until=float(row["grace_until"]),
        updated_at=float(row["updated_at"]),
    )


def _token_mismatch_error(
    row: sqlite3.Row,
    *,
    camera_id: str,
    node_id: str,
    epoch: int,
) -> StaleOwnerError | None:
    current_node = str(row["node_id"])
    current_epoch = int(row["epoch"])
    if current_epoch == epoch and current_node == node_id:
        return None
    if epoch < current_epoch:
        reason = "stale_epoch"
        message = (
            f"camera {camera_id!r} lease epoch {epoch} from node {node_id!r} "
            f"is stale; current epoch is {current_epoch} held by "
            f"node {current_node!r}"
        )
    elif epoch > current_epoch:
        reason = "invalid_epoch"
        message = (
            f"camera {camera_id!r} lease epoch {epoch} from node {node_id!r} "
            f"is ahead of current epoch {current_epoch}"
        )
    else:
        reason = "stale_owner"
        message = (
            f"camera {camera_id!r} epoch {epoch} is owned by node "
            f"{current_node!r}, not node {node_id!r}"
        )
    return StaleOwnerError(
        message,
        camera_id=camera_id,
        node_id=node_id,
        provided_epoch=epoch,
        current_epoch=current_epoch,
        current_node_id=current_node,
        reason=reason,
    )


class CameraLeaseManager:
    """Persistent control-plane camera leases with fencing epoch validation."""

    def __init__(
        self,
        path: str | os.PathLike[str] = ":memory:",
        *,
        clock: Callable[[], float] = time.time,
        default_ttl: float = 30.0,
        default_grace: float = 30.0,
    ) -> None:
        if not callable(clock):
            raise InvalidLeaseError("clock must be callable")
        self._default_ttl = _validate_duration(
            default_ttl, "default_ttl", allow_zero=False
        )
        self._default_grace = _validate_duration(
            default_grace, "default_grace", allow_zero=True
        )
        resolved_path = os.fspath(path)
        if resolved_path != ":memory:" and not resolved_path.startswith("file:"):
            parent = os.path.dirname(os.path.abspath(resolved_path))
            os.makedirs(parent, exist_ok=True)
        self._path = resolved_path
        self._clock = clock
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            resolved_path,
            check_same_thread=False,
            timeout=5.0,
            isolation_level=None,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            with self._lock:
                self._connection.execute("PRAGMA busy_timeout = 5000")
                self._connection.execute("PRAGMA journal_mode = WAL")
                self._connection.execute("PRAGMA synchronous = NORMAL")
                self._connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS scale_camera_leases (
                        camera_id TEXT PRIMARY KEY,
                        site_id TEXT NOT NULL,
                        node_id TEXT NOT NULL,
                        epoch INTEGER NOT NULL,
                        state TEXT NOT NULL,
                        granted_at REAL NOT NULL,
                        expires_at REAL NOT NULL,
                        grace_until REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                self._connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS scale_camera_lease_history (
                        camera_id TEXT NOT NULL,
                        epoch INTEGER NOT NULL,
                        site_id TEXT NOT NULL,
                        node_id TEXT NOT NULL,
                        state TEXT NOT NULL,
                        granted_at REAL NOT NULL,
                        expires_at REAL NOT NULL,
                        grace_until REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        PRIMARY KEY (camera_id, epoch)
                    )
                    """
                )
                self._connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_scale_lease_history_owner
                    ON scale_camera_lease_history (node_id, camera_id, epoch)
                    """
                )
                self._connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS scale_lease_rejections (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        camera_id TEXT NOT NULL,
                        node_id TEXT NOT NULL,
                        epoch INTEGER,
                        reason TEXT NOT NULL,
                        current_node_id TEXT,
                        current_epoch INTEGER,
                        write_kind TEXT NOT NULL,
                        recorded_at REAL NOT NULL
                    )
                    """
                )
                self._connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_scale_lease_rejections_camera
                    ON scale_lease_rejections (camera_id, id)
                    """
                )
        except BaseException:
            self._connection.close()
            raise

    @property
    def path(self) -> str:
        return self._path

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def default_ttl(self) -> float:
        return self._default_ttl

    @property
    def default_grace(self) -> float:
        return self._default_grace

    def acquire_lease(
        self,
        camera_id: str,
        site_id: str,
        node_id: str,
        *,
        ttl_seconds: float | None = None,
        grace_seconds: float | None = None,
        now: float | None = None,
        expected_epoch: int | None = None,
    ) -> CameraLease:
        """Acquire or create a lease, preserving single active ownership.

        Same-owner acquisition while the lease is active is idempotent and
        returns the current epoch. After expiration, a different node must wait
        until the lease grace period has elapsed before reallocation.
        """
        camera_id = _validate_identifier(camera_id, "camera_id")
        site_id = _validate_identifier(site_id, "site_id")
        node_id = _validate_identifier(node_id, "node_id")
        ttl = self._resolve_ttl(ttl_seconds)
        grace = self._resolve_grace(grace_seconds)
        expected = _validate_optional_epoch(expected_epoch, "expected_epoch")

        with self._lock:
            self._ensure_open_locked()
            timestamp = _resolve_timestamp(self._clock, now)
            error: LeaseError | None = None
            lease: CameraLease | None = None
            with self._write_transaction():
                row = self._fetch_row_locked(camera_id)
                if row is not None:
                    row = self._refresh_row_locked(row, timestamp)
                if row is not None and str(row["site_id"]) != site_id:
                    error = LeaseConflictError(
                        f"camera {camera_id!r} already belongs to site "
                        f"{str(row['site_id'])!r}"
                    )
                elif (
                    row is not None
                    and str(row["state"]) == LeaseState.ACTIVE.value
                    and timestamp < float(row["expires_at"])
                ):
                    current_epoch = int(row["epoch"])
                    if expected is not None and expected != current_epoch:
                        error = LeaseConflictError(
                            f"camera {camera_id!r} expected epoch {expected}, "
                            f"current epoch is {current_epoch}"
                        )
                    elif str(row["node_id"]) != node_id:
                        error = LeaseConflictError(
                            f"camera {camera_id!r} has an active lease held by "
                            f"node {str(row['node_id'])!r}"
                        )
                    else:
                        lease = _lease_from_row(row)
                else:
                    if row is not None:
                        current_epoch = int(row["epoch"])
                        if expected is not None and expected != current_epoch:
                            error = LeaseConflictError(
                                f"camera {camera_id!r} expected epoch "
                                f"{expected}, current epoch is {current_epoch}"
                            )
                        elif (
                            str(row["state"]) == LeaseState.EXPIRED.value
                            and timestamp < float(row["grace_until"])
                            and str(row["node_id"]) != node_id
                        ):
                            error = LeaseConflictError(
                                f"camera {camera_id!r} lease is in grace period "
                                f"until {float(row['grace_until'])}"
                            )
                    elif expected not in (None, 0):
                        error = LeaseConflictError(
                            "expected_epoch requires an existing camera lease"
                        )
                    if error is None:
                        next_epoch = 1 if row is None else int(row["epoch"]) + 1
                        expires_at = timestamp + ttl
                        grace_until = expires_at + grace
                        lease = CameraLease(
                            camera_id=camera_id,
                            site_id=site_id,
                            node_id=node_id,
                            epoch=next_epoch,
                            state=LeaseState.ACTIVE,
                            granted_at=timestamp,
                            expires_at=expires_at,
                            grace_until=grace_until,
                            updated_at=timestamp,
                        )
                        if row is not None:
                            self._supersede_previous_locked(
                                camera_id, int(row["epoch"]), timestamp
                            )
                        self._upsert_lease_locked(lease)
            if error is not None:
                raise error
            if lease is None:
                raise LeaseError("failed to acquire camera lease")
            return lease

    def renew_lease(
        self,
        camera_id: str,
        node_id: str,
        epoch: int,
        *,
        ttl_seconds: float | None = None,
        grace_seconds: float | None = None,
        now: float | None = None,
    ) -> CameraLease:
        """Renew a currently active lease without changing its epoch."""
        camera_id = _validate_identifier(camera_id, "camera_id")
        node_id = _validate_identifier(node_id, "node_id")
        epoch = _validate_epoch(epoch)
        ttl = self._resolve_ttl(ttl_seconds)

        with self._lock:
            self._ensure_open_locked()
            timestamp = _resolve_timestamp(self._clock, now)
            error: LeaseError | None = None
            lease: CameraLease | None = None
            with self._write_transaction():
                row = self._fetch_row_locked(camera_id)
                if row is None:
                    error = LeaseNotFoundError(f"camera {camera_id!r} has no lease")
                else:
                    row = self._refresh_row_locked(row, timestamp)
                    mismatch = _token_mismatch_error(
                        row,
                        camera_id=camera_id,
                        node_id=node_id,
                        epoch=epoch,
                    )
                    if mismatch is not None:
                        error = mismatch
                    elif str(row["state"]) == LeaseState.ACTIVE.value:
                        if grace_seconds is None:
                            grace = max(
                                0.0,
                                float(row["grace_until"]) - float(row["expires_at"]),
                            )
                        else:
                            grace = self._resolve_grace(grace_seconds)
                        expires_at = timestamp + ttl
                        grace_until = expires_at + grace
                        self._connection.execute(
                            """
                            UPDATE scale_camera_leases
                            SET expires_at = ?, grace_until = ?, updated_at = ?
                            WHERE camera_id = ? AND epoch = ?
                            """,
                            (
                                expires_at,
                                grace_until,
                                timestamp,
                                camera_id,
                                epoch,
                            ),
                        )
                        self._connection.execute(
                            """
                            UPDATE scale_camera_lease_history
                            SET expires_at = ?, grace_until = ?, updated_at = ?
                            WHERE camera_id = ? AND epoch = ?
                            """,
                            (
                                expires_at,
                                grace_until,
                                timestamp,
                                camera_id,
                                epoch,
                            ),
                        )
                        updated = self._require_row_locked(camera_id)
                        lease = _lease_from_row(updated)
                    elif str(row["state"]) == LeaseState.EXPIRED.value:
                        error = LeaseExpiredError(
                            f"camera {camera_id!r} lease epoch {epoch} expired",
                            camera_id=camera_id,
                            node_id=node_id,
                            epoch=epoch,
                            expires_at=float(row["expires_at"]),
                            grace_until=float(row["grace_until"]),
                            reason="lease_expired",
                        )
                    else:
                        state = str(row["state"])
                        error = StaleOwnerError(
                            f"camera {camera_id!r} lease is {state}",
                            camera_id=camera_id,
                            node_id=node_id,
                            provided_epoch=epoch,
                            current_epoch=int(row["epoch"]),
                            current_node_id=str(row["node_id"]),
                            reason=f"lease_{state}",
                        )
            if error is not None:
                raise error
            if lease is None:
                raise LeaseError("failed to renew camera lease")
            return lease

    def transfer_lease(
        self,
        camera_id: str,
        new_node_id: str,
        *,
        expected_epoch: int | None = None,
        ttl_seconds: float | None = None,
        grace_seconds: float | None = None,
        now: float | None = None,
    ) -> CameraLease:
        """Atomically transfer ownership to a new epoch on another node."""
        camera_id = _validate_identifier(camera_id, "camera_id")
        new_node_id = _validate_identifier(new_node_id, "new_node_id")
        expected = _validate_optional_epoch(expected_epoch, "expected_epoch")
        ttl = self._resolve_ttl(ttl_seconds)
        grace = self._resolve_grace(grace_seconds)

        with self._lock:
            self._ensure_open_locked()
            timestamp = _resolve_timestamp(self._clock, now)
            error: LeaseError | None = None
            lease: CameraLease | None = None
            with self._write_transaction():
                row = self._fetch_row_locked(camera_id)
                if row is None:
                    error = LeaseNotFoundError(f"camera {camera_id!r} has no lease")
                else:
                    row = self._refresh_row_locked(row, timestamp)
                    current_epoch = int(row["epoch"])
                    if expected is not None and expected != current_epoch:
                        error = LeaseConflictError(
                            f"camera {camera_id!r} expected epoch {expected}, "
                            f"current epoch is {current_epoch}"
                        )
                    else:
                        expires_at = timestamp + ttl
                        grace_until = expires_at + grace
                        lease = CameraLease(
                            camera_id=camera_id,
                            site_id=str(row["site_id"]),
                            node_id=new_node_id,
                            epoch=current_epoch + 1,
                            state=LeaseState.ACTIVE,
                            granted_at=timestamp,
                            expires_at=expires_at,
                            grace_until=grace_until,
                            updated_at=timestamp,
                        )
                        self._supersede_previous_locked(
                            camera_id, current_epoch, timestamp
                        )
                        self._upsert_lease_locked(lease)
            if error is not None:
                raise error
            if lease is None:
                raise LeaseError("failed to transfer camera lease")
            return lease

    def release_lease(
        self,
        camera_id: str,
        node_id: str,
        epoch: int,
        *,
        now: float | None = None,
    ) -> CameraLease:
        """Release an active lease held by the current owner and epoch."""
        camera_id = _validate_identifier(camera_id, "camera_id")
        node_id = _validate_identifier(node_id, "node_id")
        epoch = _validate_epoch(epoch)

        with self._lock:
            self._ensure_open_locked()
            timestamp = _resolve_timestamp(self._clock, now)
            error: LeaseError | None = None
            lease: CameraLease | None = None
            with self._write_transaction():
                row = self._fetch_row_locked(camera_id)
                if row is None:
                    error = LeaseNotFoundError(f"camera {camera_id!r} has no lease")
                else:
                    row = self._refresh_row_locked(row, timestamp)
                    mismatch = _token_mismatch_error(
                        row,
                        camera_id=camera_id,
                        node_id=node_id,
                        epoch=epoch,
                    )
                    if mismatch is not None:
                        error = mismatch
                    elif str(row["state"]) == LeaseState.ACTIVE.value:
                        lease = self._set_state_locked(
                            row, LeaseState.RELEASED, timestamp
                        )
                    elif str(row["state"]) == LeaseState.RELEASED.value:
                        lease = _lease_from_row(row)
                    elif str(row["state"]) == LeaseState.EXPIRED.value:
                        error = LeaseExpiredError(
                            f"camera {camera_id!r} lease epoch {epoch} expired",
                            camera_id=camera_id,
                            node_id=node_id,
                            epoch=epoch,
                            expires_at=float(row["expires_at"]),
                            grace_until=float(row["grace_until"]),
                            reason="lease_expired",
                        )
                    else:
                        state = str(row["state"])
                        error = StaleOwnerError(
                            f"camera {camera_id!r} lease is {state}",
                            camera_id=camera_id,
                            node_id=node_id,
                            provided_epoch=epoch,
                            current_epoch=int(row["epoch"]),
                            current_node_id=str(row["node_id"]),
                            reason=f"lease_{state}",
                        )
            if error is not None:
                raise error
            if lease is None:
                raise LeaseError("failed to release camera lease")
            return lease

    def revoke_lease(
        self,
        camera_id: str,
        *,
        now: float | None = None,
    ) -> CameraLease:
        """Revoke the current camera lease and fence any in-flight writes."""
        camera_id = _validate_identifier(camera_id, "camera_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = _resolve_timestamp(self._clock, now)
            with self._write_transaction():
                row = self._fetch_row_locked(camera_id)
                if row is None:
                    raise LeaseNotFoundError(f"camera {camera_id!r} has no lease")
                row = self._refresh_row_locked(row, timestamp)
                if str(row["state"]) == LeaseState.REVOKED.value:
                    lease = _lease_from_row(row)
                else:
                    lease = self._set_state_locked(row, LeaseState.REVOKED, timestamp)
            return lease

    def get_lease(
        self,
        camera_id: str,
        *,
        now: float | None = None,
    ) -> CameraLease | None:
        camera_id = _validate_identifier(camera_id, "camera_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = _resolve_timestamp(self._clock, now)
            with self._write_transaction():
                row = self._fetch_row_locked(camera_id)
                if row is None:
                    return None
                row = self._refresh_row_locked(row, timestamp)
                return _lease_from_row(row)

    def list_leases(self, *, now: float | None = None) -> list[CameraLease]:
        with self._lock:
            self._ensure_open_locked()
            timestamp = _resolve_timestamp(self._clock, now)
            with self._write_transaction():
                self._expire_due_locked(timestamp)
                rows = cast(
                    list[sqlite3.Row],
                    self._connection.execute(
                        "SELECT * FROM scale_camera_leases ORDER BY camera_id"
                    ).fetchall(),
                )
                return [_lease_from_row(row) for row in rows]

    def expire_leases(self, *, now: float | None = None) -> list[CameraLease]:
        """Transition active leases whose TTL elapsed into the expired state."""
        with self._lock:
            self._ensure_open_locked()
            timestamp = _resolve_timestamp(self._clock, now)
            with self._write_transaction():
                return self._expire_due_locked(timestamp)

    def list_history(self, camera_id: str) -> list[CameraLease]:
        camera_id = _validate_identifier(camera_id, "camera_id")
        with self._lock:
            self._ensure_open_locked()
            rows = cast(
                list[sqlite3.Row],
                self._connection.execute(
                    """
                    SELECT * FROM scale_camera_lease_history
                    WHERE camera_id = ?
                    ORDER BY epoch
                    """,
                    (camera_id,),
                ).fetchall(),
            )
            return [_lease_from_row(row) for row in rows]

    def validate_formal_write(
        self,
        camera_id: str,
        node_id: str,
        epoch: int,
        *,
        write_kind: str = "formal_write",
        now: float | None = None,
    ) -> CameraLease:
        """Validate a formal segment or event metadata write by owner token."""
        camera_id = _validate_identifier(camera_id, "camera_id")
        node_id = _validate_identifier(node_id, "node_id")
        epoch = _validate_epoch(epoch)
        if (
            not isinstance(write_kind, str)
            or not write_kind.strip()
            or len(write_kind) > 128
        ):
            raise InvalidLeaseError("write_kind must be a non-empty string")

        with self._lock:
            self._ensure_open_locked()
            timestamp = _resolve_timestamp(self._clock, now)
            error: FormalWriteRejectedError | None = None
            lease: CameraLease | None = None
            with self._write_transaction():
                row = self._fetch_row_locked(camera_id)
                if row is None:
                    reason = "camera_not_found"
                    self._record_rejection_locked(
                        camera_id=camera_id,
                        node_id=node_id,
                        epoch=epoch,
                        reason=reason,
                        current_node_id=None,
                        current_epoch=None,
                        write_kind=write_kind,
                        recorded_at=timestamp,
                    )
                    error = StaleOwnerError(
                        f"camera {camera_id!r} has no active owner lease for "
                        f"node {node_id!r}",
                        camera_id=camera_id,
                        node_id=node_id,
                        provided_epoch=epoch,
                        current_epoch=None,
                        current_node_id=None,
                        reason=reason,
                    )
                else:
                    row = self._refresh_row_locked(row, timestamp)
                    mismatch = _token_mismatch_error(
                        row,
                        camera_id=camera_id,
                        node_id=node_id,
                        epoch=epoch,
                    )
                    if mismatch is not None:
                        self._record_rejection_locked(
                            camera_id=camera_id,
                            node_id=node_id,
                            epoch=epoch,
                            reason=mismatch.reason,
                            current_node_id=mismatch.current_node_id,
                            current_epoch=mismatch.current_epoch,
                            write_kind=write_kind,
                            recorded_at=timestamp,
                        )
                        error = mismatch
                    else:
                        state = str(row["state"])
                        if state == LeaseState.EXPIRED.value:
                            reason = "lease_expired"
                            self._record_rejection_locked(
                                camera_id=camera_id,
                                node_id=node_id,
                                epoch=epoch,
                                reason=reason,
                                current_node_id=str(row["node_id"]),
                                current_epoch=int(row["epoch"]),
                                write_kind=write_kind,
                                recorded_at=timestamp,
                            )
                            error = LeaseExpiredError(
                                f"camera {camera_id!r} lease epoch {epoch} "
                                "expired; formal write rejected",
                                camera_id=camera_id,
                                node_id=node_id,
                                epoch=epoch,
                                expires_at=float(row["expires_at"]),
                                grace_until=float(row["grace_until"]),
                                reason=reason,
                            )
                        elif state in (
                            LeaseState.RELEASED.value,
                            LeaseState.REVOKED.value,
                            LeaseState.SUPERSEDED.value,
                        ):
                            reason = f"lease_{state}"
                            self._record_rejection_locked(
                                camera_id=camera_id,
                                node_id=node_id,
                                epoch=epoch,
                                reason=reason,
                                current_node_id=str(row["node_id"]),
                                current_epoch=int(row["epoch"]),
                                write_kind=write_kind,
                                recorded_at=timestamp,
                            )
                            error = StaleOwnerError(
                                f"camera {camera_id!r} lease epoch {epoch} is "
                                f"{state}; formal write rejected",
                                camera_id=camera_id,
                                node_id=node_id,
                                provided_epoch=epoch,
                                current_epoch=int(row["epoch"]),
                                current_node_id=str(row["node_id"]),
                                reason=reason,
                            )
                        elif state == LeaseState.ACTIVE.value:
                            lease = _lease_from_row(row)
                        else:
                            raise LeaseError(f"unknown camera lease state: {state}")
            if error is not None:
                raise error
            if lease is None:
                raise LeaseError("failed to validate formal write")
            return lease

    def authorize_write(
        self,
        camera_id: str,
        node_id: str,
        epoch: int,
        *,
        write_kind: str = "formal_write",
        now: float | None = None,
    ) -> CameraLease:
        """Alias for :meth:`validate_formal_write`."""
        return self.validate_formal_write(
            camera_id,
            node_id,
            epoch,
            write_kind=write_kind,
            now=now,
        )

    def list_rejections(
        self,
        camera_id: str | None = None,
        *,
        limit: int | None = None,
    ) -> list[LeaseRejection]:
        if camera_id is not None:
            camera_id = _validate_identifier(camera_id, "camera_id")
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
        ):
            raise InvalidLeaseError("limit must be a positive integer")
        with self._lock:
            self._ensure_open_locked()
            query = "SELECT * FROM scale_lease_rejections"
            params: list[Any] = []
            if camera_id is not None:
                query += " WHERE camera_id = ?"
                params.append(camera_id)
            query += " ORDER BY id"
            if limit is not None:
                query += " LIMIT ?"
                params.append(limit)
            rows = cast(
                list[sqlite3.Row],
                self._connection.execute(query, params).fetchall(),
            )
            return [
                LeaseRejection(
                    rejection_id=int(row["id"]),
                    camera_id=str(row["camera_id"]),
                    node_id=str(row["node_id"]),
                    epoch=None if row["epoch"] is None else int(row["epoch"]),
                    reason=str(row["reason"]),
                    current_node_id=(
                        None
                        if row["current_node_id"] is None
                        else str(row["current_node_id"])
                    ),
                    current_epoch=(
                        None
                        if row["current_epoch"] is None
                        else int(row["current_epoch"])
                    ),
                    write_kind=str(row["write_kind"]),
                    recorded_at=float(row["recorded_at"]),
                )
                for row in rows
            ]

    def rejection_count(self, camera_id: str | None = None) -> int:
        if camera_id is not None:
            camera_id = _validate_identifier(camera_id, "camera_id")
        with self._lock:
            self._ensure_open_locked()
            if camera_id is None:
                row = self._connection.execute(
                    "SELECT COUNT(*) AS count FROM scale_lease_rejections"
                ).fetchone()
            else:
                row = self._connection.execute(
                    """
                    SELECT COUNT(*) AS count FROM scale_lease_rejections
                    WHERE camera_id = ?
                    """,
                    (camera_id,),
                ).fetchone()
            if row is None:
                return 0
            return int(row["count"])

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()

    def __enter__(self) -> CameraLeaseManager:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _resolve_ttl(self, value: float | None) -> float:
        if value is None:
            return self._default_ttl
        return _validate_duration(value, "ttl_seconds", allow_zero=False)

    def _resolve_grace(self, value: float | None) -> float:
        if value is None:
            return self._default_grace
        return _validate_duration(value, "grace_seconds", allow_zero=True)

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise LeaseClosedError("camera lease manager is closed")

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._connection.execute("ROLLBACK")
            raise
        else:
            self._connection.execute("COMMIT")

    def _fetch_row_locked(self, camera_id: str) -> sqlite3.Row | None:
        return cast(
            sqlite3.Row | None,
            self._connection.execute(
                "SELECT * FROM scale_camera_leases WHERE camera_id = ?",
                (camera_id,),
            ).fetchone(),
        )

    def _require_row_locked(self, camera_id: str) -> sqlite3.Row:
        row = self._fetch_row_locked(camera_id)
        if row is None:
            raise LeaseError(f"camera lease row for {camera_id!r} disappeared")
        return row

    def _refresh_row_locked(self, row: sqlite3.Row, timestamp: float) -> sqlite3.Row:
        if str(row["state"]) == LeaseState.ACTIVE.value and timestamp >= float(
            row["expires_at"]
        ):
            self._set_state_locked(row, LeaseState.EXPIRED, timestamp)
            return self._require_row_locked(str(row["camera_id"]))
        return row

    def _expire_due_locked(self, timestamp: float) -> list[CameraLease]:
        rows = cast(
            list[sqlite3.Row],
            self._connection.execute(
                """
                SELECT * FROM scale_camera_leases
                WHERE state = ? AND expires_at <= ?
                ORDER BY camera_id
                """,
                (LeaseState.ACTIVE.value, timestamp),
            ).fetchall(),
        )
        return [
            self._set_state_locked(row, LeaseState.EXPIRED, timestamp) for row in rows
        ]

    def _set_state_locked(
        self,
        row: sqlite3.Row,
        state: LeaseState,
        timestamp: float,
    ) -> CameraLease:
        camera_id = str(row["camera_id"])
        epoch = int(row["epoch"])
        self._connection.execute(
            """
            UPDATE scale_camera_leases
            SET state = ?, updated_at = ?
            WHERE camera_id = ? AND epoch = ?
            """,
            (state.value, timestamp, camera_id, epoch),
        )
        self._connection.execute(
            """
            UPDATE scale_camera_lease_history
            SET state = ?, updated_at = ?
            WHERE camera_id = ? AND epoch = ?
            """,
            (state.value, timestamp, camera_id, epoch),
        )
        return _lease_from_row(self._require_row_locked(camera_id))

    def _supersede_previous_locked(
        self,
        camera_id: str,
        epoch: int,
        timestamp: float,
    ) -> None:
        self._connection.execute(
            """
            UPDATE scale_camera_lease_history
            SET state = ?, updated_at = ?
            WHERE camera_id = ? AND epoch = ? AND state = ?
            """,
            (
                LeaseState.SUPERSEDED.value,
                timestamp,
                camera_id,
                epoch,
                LeaseState.ACTIVE.value,
            ),
        )

    def _upsert_lease_locked(self, lease: CameraLease) -> None:
        self._connection.execute(
            """
            INSERT INTO scale_camera_leases (
                camera_id, site_id, node_id, epoch, state,
                granted_at, expires_at, grace_until, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(camera_id) DO UPDATE SET
                site_id = excluded.site_id,
                node_id = excluded.node_id,
                epoch = excluded.epoch,
                state = excluded.state,
                granted_at = excluded.granted_at,
                expires_at = excluded.expires_at,
                grace_until = excluded.grace_until,
                updated_at = excluded.updated_at
            """,
            (
                lease.camera_id,
                lease.site_id,
                lease.node_id,
                lease.epoch,
                lease.state.value,
                lease.granted_at,
                lease.expires_at,
                lease.grace_until,
                lease.updated_at,
            ),
        )
        self._connection.execute(
            """
            INSERT INTO scale_camera_lease_history (
                camera_id, epoch, site_id, node_id, state,
                granted_at, expires_at, grace_until, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(camera_id, epoch) DO UPDATE SET
                site_id = excluded.site_id,
                node_id = excluded.node_id,
                state = excluded.state,
                granted_at = excluded.granted_at,
                expires_at = excluded.expires_at,
                grace_until = excluded.grace_until,
                updated_at = excluded.updated_at
            """,
            (
                lease.camera_id,
                lease.epoch,
                lease.site_id,
                lease.node_id,
                lease.state.value,
                lease.granted_at,
                lease.expires_at,
                lease.grace_until,
                lease.updated_at,
            ),
        )

    def _record_rejection_locked(
        self,
        *,
        camera_id: str,
        node_id: str,
        epoch: int | None,
        reason: str,
        current_node_id: str | None,
        current_epoch: int | None,
        write_kind: str,
        recorded_at: float,
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO scale_lease_rejections (
                camera_id, node_id, epoch, reason,
                current_node_id, current_epoch, write_kind, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                camera_id,
                node_id,
                epoch,
                reason,
                current_node_id,
                current_epoch,
                write_kind,
                recorded_at,
            ),
        )


LeaseManager = CameraLeaseManager
