"""Project edge ingest payloads into control-plane event, review, and media tables."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from myVision.config import FrigateConfig
from myVision.const import RECORD_DIR
from myVision.models import Event
from myVision.review.severity import get_review_severity
from myVision.scale.ingest import (
    IdempotentBatchIngestor,
    IngestItemKind,
)
from myVision.scale.media import MediaLocation
from myVision.scale.media_index import SqliteMediaLocator

logger = logging.getLogger(__name__)

_SESSION_GAP_SECONDS = 15.0
_MAX_SESSION_DURATION_SECONDS = 300.0
_DEFAULT_MIN_SCORE = 0.5

_ALIAS_SCHEMA = """
CREATE TABLE IF NOT EXISTS scale_edge_event_aliases (
    raw_event_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scale_edge_event_aliases_event
    ON scale_edge_event_aliases(event_id);
"""


def _finite_float(value: object, default: float | None = None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    resolved = float(value)
    if not math.isfinite(resolved):
        return default
    return resolved


def _nonempty_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    resolved = value.strip()
    return resolved or None


def _object_score(entry: Mapping[str, Any]) -> float:
    score = _finite_float(entry.get("score"))
    if score is None:
        score = _finite_float(entry.get("confidence"))
    return score if score is not None else 0.0


def _load_json(value: object) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if not isinstance(value, str):
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _dump_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _normalized_box(
    box: object, detect_width: int | None, detect_height: int | None
) -> list[float] | None:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    values = [_finite_float(value) for value in box]
    if any(value is None for value in values):
        return None
    x1, y1, x2, y2 = (float(value) for value in values if value is not None)
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    if detect_width and detect_height:
        width = float(detect_width)
        height = float(detect_height)
        if width > 0 and height > 0:
            # Payload boxes are absolute pixels; event boxes are relative x/y/w/h.
            if max(abs(x1), abs(x2)) <= 1.0 and max(abs(y1), abs(y2)) <= 1.0:
                x = max(0.0, min(1.0, x1))
                y = max(0.0, min(1.0, y1))
                return [
                    x,
                    y,
                    max(0.0, min(1.0 - x, x2 - x1)),
                    max(0.0, min(1.0 - y, y2 - y1)),
                ]
            x = max(0.0, min(1.0, x1 / width))
            y = max(0.0, min(1.0, y1 / height))
            return [
                x,
                y,
                max(0.0, min(1.0 - x, (x2 - x1) / width)),
                max(0.0, min(1.0 - y, (y2 - y1) / height)),
            ]
    return [x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1)]


def _session_event_id(raw_event_id: str, start_time: float) -> str:
    digest = hashlib.sha256(raw_event_id.encode("utf-8")).hexdigest()[:6]
    return f"{start_time:.6f}-{digest}"


def _session_review_id(event_id: str) -> str:
    prefix = event_id.split("-", 1)[0]
    try:
        float(prefix)
    except ValueError:
        prefix = ""
    digest = hashlib.sha256(event_id.encode("utf-8")).hexdigest()
    if prefix and len(prefix) <= 17:
        return f"{prefix}-r{digest[:6]}"
    return f"edge-r-{digest[:20]}"


class EdgeIngestProjector:
    """Idempotently map edge ingest payloads onto the control-plane schema."""

    def __init__(
        self,
        config: FrigateConfig,
        media_locator: SqliteMediaLocator | None = None,
        *,
        database_path: str | os.PathLike[str] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._media_locator = media_locator
        self._clock = clock
        self._database_path = self._resolve_database_path(database_path)
        self._lock = threading.RLock()
        self._connection: sqlite3.Connection | None = None

    def _resolve_database_path(
        self, database_path: str | os.PathLike[str] | None
    ) -> str:
        if database_path is not None:
            resolved = os.fspath(database_path)
            if resolved and resolved != ":memory:":
                return resolved
        if self._media_locator is not None:
            locator_path = getattr(self._media_locator, "path", None)
            if (
                isinstance(locator_path, str)
                and locator_path
                and locator_path != ":memory:"
            ):
                return locator_path
        database = Event._meta.database
        database_name = getattr(database, "database", None)
        if isinstance(database_name, str) and database_name not in ("", ":memory:"):
            return database_name
        raise ValueError("edge projection requires a persistent SQLite database path")

    @property
    def media_locator(self) -> SqliteMediaLocator | None:
        return self._media_locator

    @property
    def database_path(self) -> str:
        return self._database_path

    def appliers(self) -> dict[IngestItemKind, Callable[[dict[str, Any]], Any]]:
        return {
            IngestItemKind.EVENT: self.apply_event,
            IngestItemKind.SNAPSHOT_INDEX: self.apply_snapshot,
            IngestItemKind.RECORDING_INDEX: self.apply_recording,
        }

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                try:
                    self._connection.close()
                finally:
                    self._connection = None

    def _ensure_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            connection = sqlite3.connect(
                self._database_path,
                check_same_thread=False,
                timeout=60.0,
                isolation_level=None,
            )
            connection.row_factory = sqlite3.Row
            try:
                connection.execute("PRAGMA busy_timeout = 60000")
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA synchronous = NORMAL")
                connection.executescript(_ALIAS_SCHEMA)
            except BaseException:
                connection.close()
                raise
            self._connection = connection
        return self._connection

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            connection = self._ensure_connection()
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                try:
                    connection.execute("ROLLBACK")
                except sqlite3.Error:
                    logger.debug("Failed to roll back edge projection transaction")
                raise
            else:
                connection.execute("COMMIT")

    def _camera_config(self, camera_id: str) -> Any | None:
        cameras = getattr(self._config, "cameras", {})
        if not isinstance(cameras, Mapping):
            return None
        camera_config = cameras.get(camera_id)
        if camera_config is None:
            return None
        if getattr(camera_config, "enabled", True) is False:
            return None
        return camera_config

    def _tracked_labels(self, camera_config: Any) -> list[str]:
        labels = getattr(getattr(camera_config, "objects", None), "track", None)
        if labels is None:
            labels = getattr(getattr(self._config, "objects", None), "track", None)
        if not isinstance(labels, (list, tuple, set)):
            return []
        return [label for label in labels if isinstance(label, str) and label.strip()]

    def _min_score(self, camera_config: Any, label: str) -> float:
        for owner in (camera_config, self._config):
            objects = getattr(owner, "objects", None)
            filters = getattr(objects, "filters", None)
            if not isinstance(filters, Mapping):
                continue
            filter_config = filters.get(label)
            if filter_config is None:
                continue
            if isinstance(filter_config, Mapping):
                value = _finite_float(filter_config.get("min_score"))
            else:
                value = _finite_float(getattr(filter_config, "min_score", None))
            if value is not None:
                return max(0.0, value)
        return _DEFAULT_MIN_SCORE

    def _select_tracked_object(
        self,
        payload: Mapping[str, Any],
        payload_label: str | None,
        objects: list[dict[str, Any]],
        tracked_labels: list[str],
        camera_config: Any,
    ) -> tuple[str, Mapping[str, Any], float, list[dict[str, Any]]] | None:
        if not tracked_labels:
            return None
        tracked = set(tracked_labels)
        filtered: list[dict[str, Any]] = []
        candidates: list[tuple[str, Mapping[str, Any], float]] = []
        for entry in objects:
            label = _nonempty_str(entry.get("label")) or _nonempty_str(
                entry.get("class")
            )
            if label is None or label not in tracked:
                continue
            score = _object_score(entry)
            if score < self._min_score(camera_config, label):
                continue
            normalized_entry: dict[str, Any] = {
                "label": label,
                "score": score,
                "confidence": _finite_float(entry.get("confidence"), score) or score,
            }
            box = entry.get("box")
            if isinstance(box, (list, tuple)) and len(box) == 4:
                normalized_entry["box"] = list(box)
            filtered.append(normalized_entry)
            candidates.append((label, entry, score))

        if payload_label in tracked:
            matching = [item for item in candidates if item[0] == payload_label]
            if matching:
                label, entry, score = max(matching, key=lambda item: item[2])
                return label, entry, score, filtered
        if candidates:
            label, entry, score = max(candidates, key=lambda item: item[2])
            return label, entry, score, filtered

        if payload_label in tracked:
            payload_score = _finite_float(payload.get("score"))
            if payload_score is None:
                payload_score = _finite_float(payload.get("top_score"))
            if payload_score is not None and payload_score >= self._min_score(
                camera_config, payload_label
            ):
                return payload_label, {}, payload_score, filtered
        return None

    def _lookup_alias(
        self, connection: sqlite3.Connection, raw_event_id: str
    ) -> str | None:
        row = connection.execute(
            "SELECT event_id FROM scale_edge_event_aliases WHERE raw_event_id = ?",
            (raw_event_id,),
        ).fetchone()
        return None if row is None else str(row["event_id"])

    def _lookup_alias_read(self, raw_event_id: str) -> str | None:
        if not raw_event_id:
            return None
        with self._lock:
            connection = self._ensure_connection()
            return self._lookup_alias(connection, raw_event_id)

    def _snapshot_location_metadata(self, snapshot_id: str | None) -> dict[str, Any]:
        if snapshot_id is None or self._media_locator is None:
            return {}
        try:
            location = self._media_locator.get(f"snapshot:{snapshot_id}")
        except Exception:
            logger.debug("Unable to read edge snapshot location metadata")
            return {}
        if location is None:
            return {}
        return {
            "snapshot_uri": location.uri,
            "snapshot_available": location.available,
        }

    def _session_candidate(
        self,
        connection: sqlite3.Connection,
        camera_id: str,
        label: str,
        start_time: float,
        end_time: float,
    ) -> sqlite3.Row | None:
        rows = connection.execute(
            """
            SELECT id, start_time, end_time, top_score, score, has_clip,
                   has_snapshot, data
            FROM event
            WHERE camera = ? AND label = ? AND detector_type = 'edge'
              AND end_time >= ? AND start_time <= ?
            ORDER BY end_time DESC, start_time DESC
            LIMIT 20
            """,
            (
                camera_id,
                label,
                start_time - _SESSION_GAP_SECONDS,
                end_time + _SESSION_GAP_SECONDS,
            ),
        ).fetchall()
        for row in rows:
            existing_start = _finite_float(row["start_time"])
            existing_end = _finite_float(row["end_time"])
            if existing_start is None or existing_end is None:
                continue
            merged_start = min(existing_start, start_time)
            merged_end = max(existing_end, end_time)
            if merged_end - merged_start > _MAX_SESSION_DURATION_SECONDS:
                continue
            return row
        return None

    def _has_recording_overlap(
        self,
        connection: sqlite3.Connection,
        camera_id: str,
        start_time: float,
        end_time: float,
    ) -> bool:
        row = connection.execute(
            """
            SELECT 1 FROM recordings
            WHERE camera = ? AND start_time <= ? AND end_time >= ?
            LIMIT 1
            """,
            (camera_id, end_time, start_time),
        ).fetchone()
        return row is not None

    def _review_severity(
        self, camera_config: Any, camera_id: str, label: str
    ) -> str | None:
        try:
            severity = get_review_severity(
                camera_config,
                label=label,
                current_zones=[],
                false_positive=False,
                detected=True,
                position_changes=1,
                motionless_count=0,
                pending_loitering=False,
            )
        except Exception:
            logger.debug(
                "Unable to resolve review severity for camera %s label %s",
                camera_id,
                label,
                exc_info=True,
            )
            return None
        if severity is None:
            return None
        return str(getattr(severity, "value", severity))

    def apply_event(self, payload: Mapping[str, Any]) -> bool:
        """Project one edge event payload into an aggregated Event and ReviewSegment."""
        if not isinstance(payload, Mapping):
            return False
        raw_event_id = _nonempty_str(payload.get("event_id")) or _nonempty_str(
            payload.get("id")
        )
        camera_id = _nonempty_str(payload.get("camera_id")) or _nonempty_str(
            payload.get("camera")
        )
        if raw_event_id is None or camera_id is None:
            return False
        camera_config = self._camera_config(camera_id)
        if camera_config is None:
            return False
        tracked_labels = self._tracked_labels(camera_config)
        payload_label = _nonempty_str(payload.get("label"))
        raw_objects = payload.get("objects")
        objects = (
            [dict(item) for item in raw_objects if isinstance(item, Mapping)]
            if isinstance(raw_objects, (list, tuple))
            else []
        )
        selected = self._select_tracked_object(
            payload,
            payload_label,
            objects,
            tracked_labels,
            camera_config,
        )
        if selected is None:
            return False
        label, selected_object, selected_score, filtered_objects = selected

        created_at = _finite_float(payload.get("created_at"), self._clock())
        assert created_at is not None
        start_time = _finite_float(payload.get("start_time"), created_at)
        assert start_time is not None
        duration = _finite_float(payload.get("duration"), 0.0) or 0.0
        end_time = _finite_float(payload.get("end_time"), start_time + duration)
        assert end_time is not None
        if end_time < start_time:
            end_time = start_time
        if end_time == start_time and duration > 0:
            end_time = start_time + duration

        score = selected_score
        payload_top_score = _finite_float(payload.get("top_score"))
        frame_top_score = max(score, payload_top_score or 0.0)
        detect = getattr(camera_config, "detect", None)
        detect_width = getattr(detect, "width", None)
        detect_height = getattr(detect, "height", None)
        box = _normalized_box(
            selected_object.get("box"),
            detect_width,
            detect_height,
        )
        snapshot_id = _nonempty_str(payload.get("snapshot_id"))
        node_id = _nonempty_str(payload.get("node_id"))
        site_id = _nonempty_str(payload.get("site_id"))
        recording_segment_id = _nonempty_str(payload.get("recording_segment_id"))
        frame_id = payload.get("frame_id")
        severity_value = self._review_severity(camera_config, camera_id, label)

        with self._transaction() as connection:
            alias = self._lookup_alias(connection, raw_event_id)
            if alias is not None:
                exists = connection.execute(
                    "SELECT 1 FROM event WHERE id = ?", (alias,)
                ).fetchone()
                if exists is not None:
                    return True
                connection.execute(
                    "DELETE FROM scale_edge_event_aliases WHERE raw_event_id = ?",
                    (raw_event_id,),
                )

            existing = self._session_candidate(
                connection, camera_id, label, start_time, end_time
            )
            if existing is None:
                session_id = _session_event_id(raw_event_id, start_time)
                existing_data: dict[str, Any] = {}
                session_start = start_time
                session_end = end_time
                top_score = frame_top_score
                has_clip = recording_segment_id is not None
                existing_has_snapshot = False
                frame_count = 0
                representative = None
            else:
                session_id = str(existing["id"])
                existing_data = _load_json(existing["data"])
                existing_start = _finite_float(existing["start_time"], start_time)
                existing_end = _finite_float(existing["end_time"], end_time)
                assert existing_start is not None and existing_end is not None
                session_start = min(existing_start, start_time)
                session_end = max(existing_end, end_time)
                existing_top_score = _finite_float(existing["top_score"], 0.0) or 0.0
                top_score = max(existing_top_score, frame_top_score)
                has_clip = bool(existing["has_clip"]) or (
                    recording_segment_id is not None
                )
                existing_has_snapshot = bool(existing["has_snapshot"])
                frame_count = int(
                    _finite_float(existing_data.get("frame_count"), 0.0) or 0.0
                )
                raw_rep = existing_data.get("representative")
                representative = dict(raw_rep) if isinstance(raw_rep, Mapping) else None
                if representative is None:
                    representative = {
                        "event_id": existing_data.get("representative_event_id")
                        or existing_data.get("event_id"),
                        "snapshot_id": existing_data.get("snapshot_id"),
                        "start_time": existing_data.get("snapshot_frame_time")
                        or existing_start,
                        "score": existing_data.get("score") or existing["score"],
                        "box": existing_data.get("box"),
                        "frame_id": existing_data.get("frame_id"),
                        "recording_segment_id": existing_data.get(
                            "recording_segment_id"
                        ),
                        "node_id": existing_data.get("node_id"),
                        "site_id": existing_data.get("site_id"),
                        "created_at": existing_data.get("created_at"),
                        "edge_objects": existing_data.get("edge_objects") or [],
                    }

            rep_score = (
                _finite_float(representative.get("score"), 0.0)
                if representative is not None
                else 0.0
            ) or 0.0
            rep_snapshot = (
                _nonempty_str(representative.get("snapshot_id"))
                if representative is not None
                else None
            )
            should_promote = (
                representative is None
                or score > rep_score + 1e-9
                or (
                    abs(score - rep_score) <= 1e-9
                    and rep_snapshot is None
                    and snapshot_id is not None
                )
            )
            if should_promote:
                representative = {
                    "event_id": raw_event_id,
                    "snapshot_id": snapshot_id,
                    "start_time": start_time,
                    "score": score,
                    "box": box,
                    "frame_id": frame_id,
                    "recording_segment_id": recording_segment_id,
                    "node_id": node_id,
                    "site_id": site_id,
                    "created_at": created_at,
                    "edge_objects": filtered_objects,
                }
                rep_score = score
                rep_snapshot = snapshot_id
            assert representative is not None

            rep_start = _finite_float(representative.get("start_time"), start_time)
            assert rep_start is not None
            rep_box = representative.get("box")
            if not (
                isinstance(rep_box, list)
                and len(rep_box) == 4
                and all(_finite_float(item) is not None for item in rep_box)
            ):
                rep_box = None
            rep_objects = representative.get("edge_objects")
            if not isinstance(rep_objects, list):
                rep_objects = []
            merged_recording_segment_id = recording_segment_id or _nonempty_str(
                existing_data.get("recording_segment_id")
            )
            merged_node_id = node_id or _nonempty_str(existing_data.get("node_id"))
            merged_site_id = site_id or _nonempty_str(existing_data.get("site_id"))
            merged_created_at = (
                _finite_float(existing_data.get("created_at"))
                or _finite_float(representative.get("created_at"))
                or created_at
            )
            frame_count += 1
            if self._has_recording_overlap(
                connection, camera_id, session_start, session_end
            ):
                has_clip = True
            has_snapshot = rep_snapshot is not None or existing_has_snapshot
            area = 0
            ratio = 1.0
            if rep_box is not None:
                box_width = float(rep_box[2])
                box_height = float(rep_box[3])
                if box_height > 0:
                    ratio = box_width / box_height
                if detect_width and detect_height:
                    area = int(
                        round(
                            max(0.0, box_width)
                            * float(detect_width)
                            * max(0.0, box_height)
                            * float(detect_height)
                        )
                    )

            data: dict[str, Any] = {
                "type": "object",
                "source": "edge",
                "score": rep_score,
                "top_score": top_score,
                "average_estimated_speed": 0.0,
                "snapshot_estimated_speed": 0.0,
                "snapshot_frame_time": rep_start,
                "event_id": session_id,
                "representative_event_id": representative.get("event_id"),
                "objects": [label],
                "edge_objects": rep_objects,
                "box": rep_box if rep_box is not None else [],
                "frame_count": frame_count,
                "created_at": merged_created_at,
                "max_severity": severity_value,
                "representative": representative,
            }
            if rep_box is not None:
                data["region"] = rep_box
            if rep_snapshot is not None:
                data["snapshot_id"] = rep_snapshot
            if merged_node_id is not None:
                data["node_id"] = merged_node_id
            if merged_site_id is not None:
                data["site_id"] = merged_site_id
            if merged_recording_segment_id is not None:
                data["recording_segment_id"] = merged_recording_segment_id
            if representative.get("frame_id") is not None:
                data["frame_id"] = representative.get("frame_id")
            if should_promote:
                snapshot_meta = self._snapshot_location_metadata(rep_snapshot)
                if snapshot_meta:
                    data.update(snapshot_meta)
            elif isinstance(existing_data.get("snapshot_uri"), str):
                data["snapshot_uri"] = existing_data["snapshot_uri"]
                for key in (
                    "snapshot_size_bytes",
                    "snapshot_width",
                    "snapshot_height",
                    "snapshot_content_type",
                    "snapshot_path",
                    "snapshot_available",
                ):
                    if key in existing_data:
                        data[key] = existing_data[key]
            if rep_snapshot is not None and "snapshot_uri" not in data:
                snapshot_meta = self._snapshot_location_metadata(rep_snapshot)
                if snapshot_meta:
                    data.update(snapshot_meta)

            connection.execute(
                """
                INSERT INTO event (
                    id, label, camera, start_time, end_time, top_score,
                    false_positive, zones, thumbnail, has_clip, has_snapshot,
                    region, box, area, sub_label, ratio, plus_id, score,
                    model_hash, detector_type, model_type, data
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    label = excluded.label,
                    camera = excluded.camera,
                    start_time = excluded.start_time,
                    end_time = excluded.end_time,
                    top_score = excluded.top_score,
                    false_positive = excluded.false_positive,
                    zones = excluded.zones,
                    thumbnail = excluded.thumbnail,
                    has_clip = excluded.has_clip,
                    has_snapshot = excluded.has_snapshot,
                    region = excluded.region,
                    box = excluded.box,
                    area = excluded.area,
                    sub_label = excluded.sub_label,
                    ratio = excluded.ratio,
                    plus_id = excluded.plus_id,
                    score = excluded.score,
                    model_hash = excluded.model_hash,
                    detector_type = excluded.detector_type,
                    model_type = excluded.model_type,
                    data = excluded.data
                """,
                (
                    session_id,
                    label,
                    camera_id,
                    session_start,
                    session_end,
                    top_score,
                    0,
                    "[]",
                    "",
                    int(has_clip),
                    int(has_snapshot),
                    _dump_json(rep_box if rep_box is not None else []),
                    _dump_json(rep_box if rep_box is not None else []),
                    area,
                    None,
                    ratio,
                    "",
                    rep_score,
                    "",
                    "edge",
                    "edge",
                    _dump_json(data),
                ),
            )

            if severity_value is not None:
                review_id = _session_review_id(session_id)
                existing_review_row = connection.execute(
                    "SELECT data FROM reviewsegment WHERE id = ?",
                    (review_id,),
                ).fetchone()
                existing_review_data = (
                    _load_json(existing_review_row[0])
                    if existing_review_row is not None
                    else {}
                )
                review_data: dict[str, Any] = {
                    "detections": [session_id],
                    "objects": [label],
                    "verified_objects": [],
                    "sub_labels": [],
                    "zones": [],
                    "person_count": 1 if label == "person" else 0,
                    "person_zones": [],
                    "audio": [],
                    "classification_state_changes": [],
                    "thumb_time": rep_start,
                    "metadata": None,
                    "watchlist_targets": [],
                    "source": "edge",
                    "event_id": session_id,
                }
                if rep_snapshot is not None:
                    review_data["snapshot_id"] = rep_snapshot
                elif isinstance(existing_review_data.get("snapshot_id"), str):
                    review_data["snapshot_id"] = existing_review_data["snapshot_id"]
                if existing_review_data.get("metadata") is not None:
                    review_data["metadata"] = existing_review_data["metadata"]
                connection.execute(
                    """
                    INSERT INTO reviewsegment (
                        id, camera, start_time, end_time, severity,
                        thumb_path, data
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        camera = excluded.camera,
                        start_time = excluded.start_time,
                        end_time = excluded.end_time,
                        severity = excluded.severity,
                        thumb_path = excluded.thumb_path,
                        data = excluded.data
                    """,
                    (
                        review_id,
                        camera_id,
                        session_start,
                        session_end,
                        severity_value,
                        f"api/events/{session_id}/thumbnail.webp",
                        _dump_json(review_data),
                    ),
                )

            connection.execute(
                """
                INSERT OR IGNORE INTO scale_edge_event_aliases (
                    raw_event_id, event_id, created_at
                ) VALUES (?, ?, ?)
                """,
                (raw_event_id, session_id, created_at),
            )
        self._backfill_snapshot_event_ids(raw_event_id, session_id)
        return True

    def _backfill_snapshot_event_ids(self, raw_event_id: str, session_id: str) -> None:
        if (
            self._media_locator is None
            or not raw_event_id
            or raw_event_id == session_id
        ):
            return
        try:
            locations = self._media_locator.list_locations(
                event_id=raw_event_id, kind="snapshot"
            )
        except Exception:
            logger.debug("Unable to list edge snapshot locations for backfill")
            return
        for location in locations:
            if location.event_id == session_id:
                continue
            try:
                self._media_locator.put(
                    MediaLocation(
                        media_id=location.media_id,
                        event_id=session_id,
                        camera_id=location.camera_id,
                        kind=location.kind,
                        node_id=location.node_id,
                        uri=location.uri,
                        available=location.available,
                        unavailable_reason=location.unavailable_reason,
                        expires_at=location.expires_at,
                    )
                )
            except Exception:
                logger.debug(
                    "Unable to backfill edge snapshot location %s",
                    location.media_id,
                )

    def apply_snapshot(self, payload: Mapping[str, Any]) -> bool:
        """Index an edge snapshot and update its aggregated event snapshot state."""
        if not isinstance(payload, Mapping):
            return False
        snapshot_id = _nonempty_str(payload.get("snapshot_id"))
        media_id = _nonempty_str(payload.get("media_id"))
        if media_id is None and snapshot_id is not None:
            media_id = f"snapshot:{snapshot_id}"
        camera_id = _nonempty_str(payload.get("camera_id"))
        if media_id is None or camera_id is None:
            return False
        raw_event_id = _nonempty_str(payload.get("event_id")) or ""
        session_id = self._lookup_alias_read(raw_event_id) if raw_event_id else None
        uri_value = payload.get("uri")
        uri = uri_value if isinstance(uri_value, str) else ""
        available = payload.get("available", True) is not False
        reason_value = payload.get("unavailable_reason")
        reason = reason_value if isinstance(reason_value, str) else None
        expires_at = _finite_float(payload.get("expires_at"))
        node_id = _nonempty_str(payload.get("node_id"))
        if self._media_locator is not None:
            self._media_locator.put(
                MediaLocation(
                    media_id=media_id,
                    event_id=session_id or raw_event_id,
                    camera_id=camera_id,
                    kind="snapshot",
                    node_id=node_id,
                    uri=uri,
                    available=available,
                    unavailable_reason=None if available else reason,
                    expires_at=expires_at,
                )
            )
        target_event_id = session_id or raw_event_id
        if not target_event_id:
            return True
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT id, data, has_snapshot FROM event WHERE id = ?",
                (target_event_id,),
            ).fetchone()
            if row is None:
                return True
            data = _load_json(row["data"])
            representative = data.get("representative")
            if not isinstance(representative, Mapping):
                representative = {}
            rep_snapshot = _nonempty_str(data.get("snapshot_id")) or _nonempty_str(
                representative.get("snapshot_id")
            )
            if snapshot_id is not None and (
                rep_snapshot is None or snapshot_id == rep_snapshot
            ):
                if snapshot_id != rep_snapshot:
                    data["snapshot_id"] = snapshot_id
                    if representative:
                        rep_copy = dict(representative)
                        rep_copy["snapshot_id"] = snapshot_id
                        data["representative"] = rep_copy
                data["snapshot_uri"] = uri
                data["snapshot_available"] = available
                for key in (
                    "size_bytes",
                    "width",
                    "height",
                    "content_type",
                    "path",
                ):
                    value = payload.get(key)
                    if value is not None:
                        data[f"snapshot_{key}"] = value
                connection.execute(
                    "UPDATE event SET has_snapshot = ?, data = ? WHERE id = ?",
                    (
                        int(bool(row["has_snapshot"]) or available),
                        _dump_json(data),
                        target_event_id,
                    ),
                )
                review_id = _session_review_id(target_event_id)
                review_row = connection.execute(
                    "SELECT data FROM reviewsegment WHERE id = ?", (review_id,)
                ).fetchone()
                if review_row is not None:
                    review_data = _load_json(review_row["data"])
                    review_data["snapshot_id"] = snapshot_id
                    connection.execute(
                        "UPDATE reviewsegment SET data = ? WHERE id = ?",
                        (_dump_json(review_data), review_id),
                    )
        return True

    def _resolve_recording_path(
        self, connection: sqlite3.Connection, raw_path: str, segment_id: str
    ) -> str:
        path = (
            raw_path
            if os.path.isabs(raw_path)
            else os.path.join(RECORD_DIR, raw_path.lstrip("/"))
        )
        existing = connection.execute(
            "SELECT id FROM recordings WHERE path = ?", (path,)
        ).fetchone()
        if existing is None or existing["id"] == segment_id:
            return path
        root, extension = os.path.splitext(path)
        suffix = hashlib.sha256(segment_id.encode("utf-8")).hexdigest()[:8]
        candidate = f"{root}-{suffix}{extension}"
        conflict = connection.execute(
            "SELECT id FROM recordings WHERE path = ?", (candidate,)
        ).fetchone()
        if conflict is None or conflict["id"] == segment_id:
            return candidate
        return f"{root}-{suffix}-{abs(hash(segment_id)) % 10000}{extension}"

    def apply_recording(self, payload: Mapping[str, Any]) -> bool:
        """Project an edge recording index payload into Recordings and media."""
        if not isinstance(payload, Mapping):
            return False
        segment_id = _nonempty_str(payload.get("segment_id")) or _nonempty_str(
            payload.get("id")
        )
        camera_id = _nonempty_str(payload.get("camera_id")) or _nonempty_str(
            payload.get("camera")
        )
        if segment_id is None or camera_id is None:
            return False
        start_time = _finite_float(payload.get("start_time"))
        if start_time is None:
            return False
        duration = _finite_float(payload.get("duration"), 0.0) or 0.0
        end_time = _finite_float(payload.get("end_time"), start_time + duration)
        if end_time is None:
            end_time = start_time + duration
        if end_time < start_time:
            end_time = start_time
        if end_time == start_time and duration > 0:
            end_time = start_time + duration
        resolved_duration = (
            duration if duration > 0 else max(0.0, end_time - start_time)
        )
        raw_path = _nonempty_str(payload.get("path"))
        if raw_path is None:
            raw_path = os.path.join(camera_id, f"{segment_id}.mp4")
        size_bytes = _finite_float(payload.get("size_bytes"), 0.0) or 0.0
        stream_type = _nonempty_str(payload.get("stream_type")) or "main"
        media_id = _nonempty_str(payload.get("media_id")) or f"recording:{segment_id}"
        uri_value = payload.get("uri")
        uri = uri_value if isinstance(uri_value, str) else ""
        available = payload.get("available", True) is not False
        reason_value = payload.get("unavailable_reason")
        reason = reason_value if isinstance(reason_value, str) else None
        expires_at = _finite_float(payload.get("expires_at"))
        node_id = _nonempty_str(payload.get("node_id")) or _nonempty_str(
            payload.get("owner_node_id")
        )
        raw_event_id = _nonempty_str(payload.get("event_id")) or ""

        with self._transaction() as connection:
            mapped_event_id = (
                self._lookup_alias(connection, raw_event_id) or raw_event_id
                if raw_event_id
                else ""
            )
            path = self._resolve_recording_path(connection, raw_path, segment_id)
            connection.execute(
                """
                INSERT INTO recordings (
                    id, camera, path, start_time, end_time, duration,
                    objects, motion, segment_size, "dBFS", regions,
                    motion_heatmap, stream_type, has_audio, audio_rate,
                    audio_codec, video_codec, keyframes, audio_duration
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    camera = excluded.camera,
                    path = excluded.path,
                    start_time = excluded.start_time,
                    end_time = excluded.end_time,
                    duration = excluded.duration,
                    objects = excluded.objects,
                    motion = excluded.motion,
                    segment_size = excluded.segment_size,
                    "dBFS" = excluded."dBFS",
                    regions = excluded.regions,
                    motion_heatmap = excluded.motion_heatmap,
                    stream_type = excluded.stream_type,
                    has_audio = excluded.has_audio,
                    audio_rate = excluded.audio_rate,
                    audio_codec = excluded.audio_codec,
                    video_codec = excluded.video_codec,
                    keyframes = excluded.keyframes,
                    audio_duration = excluded.audio_duration
                """,
                (
                    segment_id,
                    camera_id,
                    path,
                    start_time,
                    end_time,
                    resolved_duration,
                    0,
                    0,
                    size_bytes / (1024.0 * 1024.0),
                    None,
                    0,
                    None,
                    stream_type,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                ),
            )
            event_rows = connection.execute(
                """
                SELECT id, data FROM event
                WHERE camera = ? AND detector_type = 'edge'
                  AND start_time <= ? AND end_time >= ?
                """,
                (camera_id, end_time, start_time),
            ).fetchall()
            for event_row in event_rows:
                event_data = _load_json(event_row["data"])
                if not _nonempty_str(event_data.get("recording_segment_id")):
                    event_data["recording_segment_id"] = segment_id
                    representative = event_data.get("representative")
                    if isinstance(representative, Mapping):
                        rep_copy = dict(representative)
                        rep_copy["recording_segment_id"] = segment_id
                        event_data["representative"] = rep_copy
                connection.execute(
                    "UPDATE event SET has_clip = 1, data = ? WHERE id = ?",
                    (_dump_json(event_data), event_row["id"]),
                )

        if self._media_locator is not None:
            self._media_locator.put(
                MediaLocation(
                    media_id=media_id,
                    event_id=mapped_event_id,
                    camera_id=camera_id,
                    kind="recording",
                    node_id=node_id,
                    uri=uri,
                    available=available,
                    unavailable_reason=None if available else reason,
                    expires_at=expires_at,
                )
            )
        return True


def build_edge_projection_appliers(
    config: FrigateConfig,
    media_locator: SqliteMediaLocator | None = None,
    *,
    database_path: str | os.PathLike[str] | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[IngestItemKind, Callable[[dict[str, Any]], Any]]:
    """Build the control-plane ingest applier mapping for edge payloads."""
    return EdgeIngestProjector(
        config,
        media_locator,
        database_path=database_path,
        clock=clock,
    ).appliers()


def project_stored_ingest_items(
    ingestor: IdempotentBatchIngestor,
    projector: EdgeIngestProjector,
) -> dict[str, int]:
    """Replay stored ingest items through the projection appliers."""
    counts: dict[str, int] = {}
    handlers: dict[IngestItemKind, Callable[[Mapping[str, Any]], bool]] = {
        IngestItemKind.EVENT: projector.apply_event,
        IngestItemKind.SNAPSHOT_INDEX: projector.apply_snapshot,
        IngestItemKind.RECORDING_INDEX: projector.apply_recording,
    }
    for item in ingestor.list_items():
        handler = handlers.get(item.kind)
        if handler is None:
            continue
        if handler(item.payload):
            counts[item.kind.value] = counts.get(item.kind.value, 0) + 1
    return counts


def _load_config_read_only(config_path: str) -> FrigateConfig:
    import myVision.config.config as config_module
    import myVision.detectors.detector_config as detector_config

    original_load_labels = detector_config.load_labels
    fallback_labelmap = Path(__file__).resolve().parents[2] / "labelmap.txt"

    def _load_labels_with_fallback(
        path: str | None,
        encoding: str = "utf-8",
        prefill: int = 0,
        indexed: bool | None = None,
    ):
        try:
            return original_load_labels(path, encoding, prefill, indexed)
        except FileNotFoundError:
            if fallback_labelmap.exists():
                return original_load_labels(
                    str(fallback_labelmap), encoding, prefill, indexed
                )
            return {}

    original_model_cache_dir = config_module.MODEL_CACHE_DIR
    local_model_cache = Path(config_path).resolve().parent / "model_cache"
    if (
        not Path(original_model_cache_dir, "imported").is_dir()
        and local_model_cache.is_dir()
    ):
        # Host-side backfill runs outside the container mount for /config.
        config_module.MODEL_CACHE_DIR = str(local_model_cache)
    detector_config.load_labels = _load_labels_with_fallback
    try:
        with open(config_path) as config_file:
            return FrigateConfig.parse(config_file, is_json=False, install=True)
    finally:
        detector_config.load_labels = original_load_labels
        config_module.MODEL_CACHE_DIR = original_model_cache_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Replay stored edge ingest items into control-plane tables"
    )
    parser.add_argument(
        "--database",
        default="config/myVision.db",
        help="Path to the control-plane SQLite database",
    )
    parser.add_argument(
        "--config",
        default="config/config.yml",
        help="Path to the configuration file",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    database_path = os.path.abspath(args.database)
    config = _load_config_read_only(args.config)
    media_locator = SqliteMediaLocator(database_path)
    ingestor = IdempotentBatchIngestor(database_path)
    projector = EdgeIngestProjector(config, media_locator, database_path=database_path)
    try:
        counts = project_stored_ingest_items(ingestor, projector)
        logger.info("Projected stored ingest items: %s", counts)
    finally:
        projector.close()
        ingestor.close()
        media_locator.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
