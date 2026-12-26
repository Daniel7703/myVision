"""Edge-side local media maintenance for control plane media sync commands."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from myVision.scale.local_media import LocalSnapshotStore
from myVision.scale.local_state import LocalStateStore
from myVision.scale.outbox import EventOutbox
from myVision.scale.recording import RecordingWriter

logger = logging.getLogger(__name__)

EDGE_MEDIA_SYNC_COMMAND = "media_sync"
EDGE_MEDIA_TYPES: tuple[str, ...] = (
    "event_snapshots",
    "event_thumbnails",
    "review_thumbnails",
    "previews",
    "exports",
    "recordings",
    "events",
    "face_attempts",
)
SUPPORTED_EDGE_MEDIA_TYPES: tuple[str, ...] = (
    "recordings",
    "event_snapshots",
    "events",
)
UNSUPPORTED_EDGE_MEDIA_TYPES: tuple[str, ...] = tuple(
    media_type
    for media_type in EDGE_MEDIA_TYPES
    if media_type not in SUPPORTED_EDGE_MEDIA_TYPES
)
SAFETY_THRESHOLD = 0.5
_MAINTENANCE_NAMESPACE = "media_maintenance_commands"
_MAX_STORED_COMMANDS = 32
_PATH_PATTERN = re.compile(r"(?:[A-Za-z]:)?(?:/[^\s;,:]+)+")
_URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)


class EdgeMediaMaintenanceError(RuntimeError):
    """Base error for edge media maintenance operations."""


class InvalidEdgeMediaMaintenanceError(EdgeMediaMaintenanceError, ValueError):
    """Raised when a media maintenance request is invalid."""


class EdgeMediaMaintenanceBusyError(EdgeMediaMaintenanceError):
    """Raised when another media maintenance command is already running."""


@dataclass(frozen=True, slots=True)
class EdgeCommandResult:
    """Result returned to the control plane for one maintenance command."""

    command_id: str
    status: str
    result: dict[str, Any]
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "status": self.status,
            "result": dict(self.result),
            "error": self.error,
        }


def _sanitize_error(message: object) -> str | None:
    text = " ".join(str(message).split())
    if not text:
        return None
    text = _URL_PATTERN.sub("<url>", text)
    text = _PATH_PATTERN.sub("<path>", text)
    text = "".join(ch for ch in text if ch.isprintable())
    text = text[:512].strip()
    return text or None


def _empty_type_result(media_type: str, *, supported: bool = True) -> dict[str, Any]:
    return {
        "media_type": media_type,
        "files_checked": 0,
        "orphans_found": 0,
        "orphans_deleted": 0,
        "files_deleted": 0,
        "records_deleted": 0,
        "skipped": 0,
        "bytes_reclaimed": 0,
        "aborted": False,
        "error": None,
        "supported": supported,
    }


def _normalize_type_result(
    media_type: str,
    raw: Mapping[str, Any] | None,
    *,
    supported: bool = True,
) -> dict[str, Any]:
    normalized = _empty_type_result(media_type, supported=supported)
    if raw is None:
        return normalized
    for field in (
        "files_checked",
        "orphans_found",
        "orphans_deleted",
        "files_deleted",
        "records_deleted",
        "skipped",
        "bytes_reclaimed",
    ):
        value = raw.get(field, 0)
        if isinstance(value, bool) or not isinstance(value, int):
            value = 0
        normalized[field] = max(0, value)
    normalized["aborted"] = bool(raw.get("aborted", False))
    error = raw.get("error")
    normalized["error"] = None if error is None else _sanitize_error(error)
    return normalized


def _normalize_payload(
    *,
    reset: object,
    media_types: object,
    dry_run: object,
    force: object,
    verbose: object,
) -> tuple[bool, tuple[str, ...], bool, bool, bool]:
    for name, value in (
        ("reset", reset),
        ("dry_run", dry_run),
        ("force", force),
        ("verbose", verbose),
    ):
        if not isinstance(value, bool):
            raise InvalidEdgeMediaMaintenanceError(f"{name} must be a boolean")
    if media_types is None:
        requested = ["all"]
    elif isinstance(media_types, (str, bytes)) or not isinstance(media_types, Iterable):
        raise InvalidEdgeMediaMaintenanceError(
            "media_types must be an iterable of strings"
        )
    else:
        requested = list(media_types)
    if not requested:
        raise InvalidEdgeMediaMaintenanceError("media_types must not be empty")
    expanded: set[str] = set()
    for item in requested:
        if not isinstance(item, str) or not item.strip():
            raise InvalidEdgeMediaMaintenanceError(
                "media_types must contain non-empty strings"
            )
        if item == "all":
            expanded.update(EDGE_MEDIA_TYPES)
            continue
        if item not in EDGE_MEDIA_TYPES:
            raise InvalidEdgeMediaMaintenanceError(f"unsupported media type: {item}")
        expanded.add(item)
    ordered = tuple(
        media_type for media_type in EDGE_MEDIA_TYPES if media_type in expanded
    )
    return bool(reset), ordered, bool(dry_run), bool(force), bool(verbose)


class EdgeMediaMaintenance:
    """Executes local media reset and orphan sync for an edge node."""

    def __init__(
        self,
        *,
        node_id: str,
        recordings: RecordingWriter,
        snapshots: LocalSnapshotStore,
        state_store: LocalStateStore,
        outbox: EventOutbox,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not isinstance(node_id, str) or not node_id.strip():
            raise InvalidEdgeMediaMaintenanceError("node_id must not be empty")
        if not callable(clock):
            raise InvalidEdgeMediaMaintenanceError("clock must be callable")
        self._node_id = node_id
        self._recordings = recordings
        self._snapshots = snapshots
        self._state_store = state_store
        self._outbox = outbox
        self._clock = clock
        self._lock = threading.Lock()

    @property
    def node_id(self) -> str:
        return self._node_id

    def run(
        self,
        *,
        reset: bool = False,
        media_types: Sequence[str] | None = None,
        dry_run: bool = False,
        force: bool = False,
        verbose: bool = False,
    ) -> dict[str, Any]:
        """Run media maintenance and return a normalized report."""
        (
            resolved_reset,
            ordered_types,
            resolved_dry_run,
            resolved_force,
            _resolved_verbose,
        ) = _normalize_payload(
            reset=reset,
            media_types=media_types,
            dry_run=dry_run,
            force=force,
            verbose=verbose,
        )
        results: dict[str, dict[str, Any]] = {}
        for media_type in ordered_types:
            if media_type not in SUPPORTED_EDGE_MEDIA_TYPES:
                results[media_type] = _empty_type_result(media_type, supported=False)
                continue
            try:
                if resolved_reset:
                    raw = self._reset_type(media_type)
                else:
                    raw = self._sync_type(
                        media_type,
                        dry_run=resolved_dry_run,
                        force=resolved_force,
                    )
            except Exception as err:
                logger.exception(
                    "Edge media maintenance failed for %s on %s",
                    media_type,
                    self._node_id,
                )
                raw = {
                    "error": _sanitize_error(err) or "media maintenance failed",
                    "skipped": 1,
                }
            results[media_type] = _normalize_type_result(media_type, raw)
        totals = {
            "files_checked": 0,
            "orphans_found": 0,
            "orphans_deleted": 0,
            "files_deleted": 0,
            "records_deleted": 0,
            "skipped": 0,
            "bytes_reclaimed": 0,
        }
        for item in results.values():
            for field in totals:
                totals[field] += int(item[field])
        return {
            "reset": resolved_reset,
            "results": results,
            "totals": totals,
        }

    def handle_command(self, command: Any) -> dict[str, Any]:
        """Handle a control plane media_sync command payload."""
        payload = getattr(command, "payload", None)
        if not isinstance(payload, Mapping):
            raise InvalidEdgeMediaMaintenanceError("command payload must be a mapping")
        command_id = getattr(command, "command_id", None)
        if not isinstance(command_id, str) or not command_id.strip():
            raise InvalidEdgeMediaMaintenanceError("command_id must not be empty")
        cached = self._cached_result(command_id)
        if cached is not None:
            return cached
        if not self._lock.acquire(blocking=False):
            raise EdgeMediaMaintenanceBusyError("media maintenance is already running")
        try:
            cached = self._cached_result(command_id)
            if cached is not None:
                return cached
            report = self.run(
                reset=payload.get("reset", False),
                media_types=payload.get("media_types", ["all"]),
                dry_run=payload.get("dry_run", False),
                force=payload.get("force", False),
                verbose=payload.get("verbose", False),
            )
            report["command_id"] = command_id
            self._store_result(command_id, report)
            return report
        finally:
            self._lock.release()

    def _cached_result(self, command_id: str) -> dict[str, Any] | None:
        try:
            value = self._state_store.get_state(_MAINTENANCE_NAMESPACE, command_id)
        except Exception:
            return None
        if isinstance(value, dict) and isinstance(value.get("result"), dict):
            return dict(value["result"])
        return None

    def _store_result(self, command_id: str, report: dict[str, Any]) -> None:
        try:
            self._state_store.put_state(
                _MAINTENANCE_NAMESPACE,
                command_id,
                {"stored_at": self._clock(), "result": report},
            )
            entries = self._state_store.list_state(_MAINTENANCE_NAMESPACE)
            if len(entries) > _MAX_STORED_COMMANDS:
                for entry in entries[: len(entries) - _MAX_STORED_COMMANDS]:
                    self._state_store.delete_state(_MAINTENANCE_NAMESPACE, entry.key)
        except Exception:
            logger.warning(
                "Failed to persist edge media maintenance result for %s",
                command_id,
                exc_info=True,
            )

    def _reset_type(self, media_type: str) -> dict[str, Any]:
        if media_type == "recordings":
            return self._reset_recordings()
        if media_type == "event_snapshots":
            return self._reset_event_snapshots()
        if media_type == "events":
            return self._reset_events()
        raise InvalidEdgeMediaMaintenanceError(
            f"unsupported edge media type: {media_type}"
        )

    def _sync_type(
        self, media_type: str, *, dry_run: bool, force: bool
    ) -> dict[str, Any]:
        if media_type == "recordings":
            segments = self._recordings.index.list_segments()
            root = self._recordings.root_dir
            referenced = {(root / segment.path).resolve() for segment in segments}
            protected = self._protected_paths(self._recordings.index.path)
            return self._sync_directory(
                root,
                referenced=referenced,
                protected=protected,
                dry_run=dry_run,
                force=force,
            )
        if media_type == "event_snapshots":
            snapshots = self._snapshots.list_snapshots()
            root = self._snapshots.root_dir
            referenced = {
                self._snapshots.resolve_path(snapshot) for snapshot in snapshots
            }
            protected = self._protected_paths(self._snapshots.index_path)
            return self._sync_directory(
                root,
                referenced=referenced,
                protected=protected,
                dry_run=dry_run,
                force=force,
            )
        if media_type == "events":
            return _empty_type_result("events")
        raise InvalidEdgeMediaMaintenanceError(
            f"unsupported edge media type: {media_type}"
        )

    def _reset_recordings(self) -> dict[str, Any]:
        reset = self._recordings.reset_all_segments()
        errors: list[str] = []
        if reset.error:
            errors.append(reset.error)
        outbox_deleted = 0
        try:
            outbox_deleted = self._outbox.delete_by_kinds(("recording_index",))
        except Exception as err:
            errors.append(f"failed to clear recording outbox: {err}")
        try:
            self._state_store.delete_state_prefix("outbox_enqueued", "recording_index:")
        except Exception as err:
            errors.append(f"failed to clear recording markers: {err}")
        return {
            "files_deleted": reset.files_deleted,
            "records_deleted": reset.records_deleted + outbox_deleted,
            "skipped": reset.skipped,
            "bytes_reclaimed": reset.bytes_reclaimed,
            "error": _join_errors(errors),
        }

    def _reset_event_snapshots(self) -> dict[str, Any]:
        reset = self._snapshots.reset_all_snapshots()
        errors: list[str] = []
        if reset.error:
            errors.append(reset.error)
        outbox_deleted = 0
        try:
            outbox_deleted = self._outbox.delete_by_kinds(("snapshot_index",))
        except Exception as err:
            errors.append(f"failed to clear snapshot outbox: {err}")
        try:
            self._state_store.delete_state_prefix("outbox_enqueued", "snapshot_index:")
        except Exception as err:
            errors.append(f"failed to clear snapshot markers: {err}")
        return {
            "files_deleted": reset.files_deleted,
            "records_deleted": reset.records_deleted + outbox_deleted,
            "skipped": reset.skipped,
            "bytes_reclaimed": reset.bytes_reclaimed,
            "error": _join_errors(errors),
        }

    def _reset_events(self) -> dict[str, Any]:
        errors: list[str] = []
        event_entries = self._state_store.list_state("events")
        event_ids = [entry.key for entry in event_entries]
        snapshot_reset = self._snapshots.reset_snapshots_for_events(event_ids)
        if snapshot_reset.error:
            errors.append(snapshot_reset.error)
        events_deleted = self._state_store.delete_namespace("events")
        outbox_deleted = 0
        try:
            outbox_deleted = self._outbox.delete_by_kinds(
                ("event", "snapshot_index", "vector")
            )
        except Exception as err:
            errors.append(f"failed to clear event outbox: {err}")
        for prefix in ("event:", "snapshot_index:", "vector:"):
            try:
                self._state_store.delete_state_prefix("outbox_enqueued", prefix)
            except Exception as err:
                errors.append(f"failed to clear event markers: {err}")
        return {
            "files_deleted": snapshot_reset.files_deleted,
            "records_deleted": (
                events_deleted + snapshot_reset.records_deleted + outbox_deleted
            ),
            "skipped": snapshot_reset.skipped,
            "bytes_reclaimed": snapshot_reset.bytes_reclaimed,
            "error": _join_errors(errors),
        }

    def _sync_directory(
        self,
        root: Path,
        *,
        referenced: set[Path],
        protected: set[Path],
        dry_run: bool,
        force: bool,
    ) -> dict[str, Any]:
        files: list[Path] = []
        if root.is_dir():
            for current, _dirs, names in os.walk(root):
                for name in names:
                    if name.endswith(".part"):
                        continue
                    candidate = (Path(current) / name).resolve()
                    if not candidate.is_relative_to(root):
                        continue
                    if candidate in protected:
                        continue
                    files.append(candidate)
        files_checked = len(files)
        orphans = [path for path in files if path not in referenced]
        result = _empty_type_result("")
        result["files_checked"] = files_checked
        result["orphans_found"] = len(orphans)
        if files_checked and len(orphans) / files_checked > SAFETY_THRESHOLD:
            if not force:
                result["aborted"] = True
                return result
        if dry_run:
            return result
        errors: list[str] = []
        for path in orphans:
            try:
                size = path.stat().st_size
                path.unlink()
            except FileNotFoundError:
                continue
            except OSError:
                result["skipped"] += 1
                errors.append(f"Failed to delete orphan {path.name}")
                continue
            result["orphans_deleted"] += 1
            result["files_deleted"] += 1
            result["bytes_reclaimed"] += size
        result["error"] = _join_errors(errors)
        return result

    @staticmethod
    def _protected_paths(index_path: Path) -> set[Path]:
        return {
            index_path.resolve(),
            Path(f"{index_path}-wal").resolve(),
            Path(f"{index_path}-shm").resolve(),
            Path(f"{index_path}-journal").resolve(),
        }


def _join_errors(errors: Iterable[str]) -> str | None:
    cleaned: list[str] = []
    for error in errors:
        sanitized = _sanitize_error(error)
        if sanitized and sanitized not in cleaned:
            cleaned.append(sanitized)
    if not cleaned:
        return None
    return "; ".join(cleaned)[:512]


__all__ = [
    "EDGE_MEDIA_SYNC_COMMAND",
    "EDGE_MEDIA_TYPES",
    "SUPPORTED_EDGE_MEDIA_TYPES",
    "UNSUPPORTED_EDGE_MEDIA_TYPES",
    "EdgeCommandResult",
    "EdgeMediaMaintenance",
    "EdgeMediaMaintenanceBusyError",
    "EdgeMediaMaintenanceError",
    "InvalidEdgeMediaMaintenanceError",
]
