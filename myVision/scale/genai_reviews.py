"""Control-plane GenAI review description service."""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import sqlite3
import threading
import time
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from peewee import DoesNotExist
from playhouse.shortcuts import model_to_dict

from myVision.comms.embeddings_updater import EmbeddingsRequestEnum
from myVision.config import FrigateConfig
from myVision.config.camera.review import ImageSourceEnum, ReviewFrameModeEnum
from myVision.const import STREAM_TYPE_MAIN, UPDATE_REVIEW_DESCRIPTION
from myVision.data_processing.post.review_descriptions import (
    DESCRIPTION_MAX_IMAGE_HEIGHT,
    ReviewDescriptionProcessor,
    get_named_objects,
)
from myVision.data_processing.post.task_executor import BoundedDescriptionExecutor
from myVision.data_processing.types import PostProcessDataEnum
from myVision.genai.manager import GenAIClientManager
from myVision.models import Recordings, ReviewSegment
from myVision.scale.edge_media import (
    materialize_edge_event_snapshot,
    materialize_edge_recording,
)
from myVision.scale.media_index import SqliteMediaLocator
from myVision.util.recording_coverage import recording_overlap

logger = logging.getLogger(__name__)

_LIST_DATA_FIELDS = (
    "zones",
    "objects",
    "verified_objects",
    "sub_labels",
    "classification_state_changes",
    "audio",
    "detections",
    "person_zones",
    "watchlist_targets",
)


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result):
        return None
    return result


def _load_json(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if not isinstance(value, str) or not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _dump_json(value: Any) -> str:
    return json.dumps(
        value,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _normalize_review_data(value: Any) -> dict[str, Any]:
    data = _load_json(value)
    for field in _LIST_DATA_FIELDS:
        if not isinstance(data.get(field), list):
            data[field] = []
    return data


class _MetricValue:
    def __init__(self, value: float = 0.0) -> None:
        self.value = value


class _ControlPlaneMetrics:
    """Minimal metrics object expected by ReviewDescriptionProcessor."""

    def __init__(self) -> None:
        self.review_desc_speed = _MetricValue()
        self.review_desc_dps = _MetricValue()
        self.fast_triage_speed = _MetricValue()
        self.fast_triage_dps = _MetricValue()


class _DirectReviewRequestor:
    """Persist review description updates without ZMQ."""

    def __init__(self, database_path: str | os.PathLike[str]) -> None:
        self._database_path = str(database_path)

    def send_data(self, topic: str, payload: Any) -> None:
        if topic != UPDATE_REVIEW_DESCRIPTION or not isinstance(payload, Mapping):
            return
        after = payload.get("after")
        if not isinstance(after, Mapping):
            return
        review_id = after.get("id")
        if not isinstance(review_id, str) or not review_id:
            return
        after_data = after.get("data")
        if not isinstance(after_data, Mapping):
            return
        metadata = after_data.get("metadata")
        if not metadata:
            return
        self._merge_metadata(review_id, metadata)

    def _merge_metadata(self, review_id: str, metadata: Any) -> None:
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(
                self._database_path,
                timeout=60.0,
                isolation_level=None,
            )
            connection.execute("PRAGMA busy_timeout = 60000")
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT data FROM reviewsegment WHERE id = ?",
                (review_id,),
            ).fetchone()
            if row is None:
                connection.execute("ROLLBACK")
                return
            data = _load_json(row[0])
            data["metadata"] = metadata
            connection.execute(
                "UPDATE reviewsegment SET data = ? WHERE id = ?",
                (_dump_json(data), review_id),
            )
            connection.execute("COMMIT")
        except Exception:
            if connection is not None:
                try:
                    connection.execute("ROLLBACK")
                except Exception:
                    pass
            logger.debug(
                "Unable to persist GenAI metadata for review %s",
                review_id,
                exc_info=True,
            )
        finally:
            if connection is not None:
                connection.close()

    def stop(self) -> None:
        return None


class ControlPlaneReviewDescriptionProcessor(ReviewDescriptionProcessor):
    """Review description processor that materializes edge media locally."""

    _MAX_EDGE_DESCRIPTION_FRAMES = 6

    def __init__(
        self,
        config: FrigateConfig,
        requestor: Any,
        metrics: Any,
        genai_manager: GenAIClientManager,
        media_locator: SqliteMediaLocator | None,
    ) -> None:
        super().__init__(config, requestor, metrics, genai_manager)
        self._media_locator = media_locator
        previous_executor = self._description_executor
        previous_executor.shutdown(wait=False)
        self._description_executor = BoundedDescriptionExecutor(
            "review_description",
            max_workers=2,
            max_pending=6,
        )

    def calculate_frame_count(
        self,
        camera: str,
        duration: float,
        image_source: ImageSourceEnum = ImageSourceEnum.preview,
        height: int = DESCRIPTION_MAX_IMAGE_HEIGHT,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> int:
        frame_count = super().calculate_frame_count(
            camera,
            duration,
            image_source,
            height,
            frame_mode,
        )
        return min(frame_count, self._MAX_EDGE_DESCRIPTION_FRAMES)

    def get_cache_frames(
        self,
        camera: str,
        start_time: float,
        end_time: float,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> list[tuple[str, float]]:
        try:
            return super().get_cache_frames(
                camera,
                start_time,
                end_time,
                frame_mode,
            )
        except OSError:
            return []

    def _materialize_recording_at(self, camera: str, timestamp: float) -> None:
        if self._media_locator is None:
            return
        try:
            recording = (
                Recordings.select(
                    Recordings.id,
                    Recordings.path,
                    Recordings.camera,
                    Recordings.start_time,
                )
                .where(recording_overlap(timestamp, timestamp))
                .where(Recordings.camera == camera)
                .where(Recordings.stream_type == STREAM_TYPE_MAIN)
                .order_by(Recordings.start_time.desc())
                .limit(1)
                .get()
            )
        except DoesNotExist:
            return
        except Exception:
            logger.debug(
                "Unable to query edge recording for %s at %s",
                camera,
                timestamp,
                exc_info=True,
            )
            return
        try:
            materialize_edge_recording(self._media_locator, recording)
        except Exception:
            logger.debug(
                "Unable to materialize edge recording for %s",
                camera,
                exc_info=True,
            )

    def get_recording_frames(
        self,
        camera: str,
        start_time: float,
        end_time: float,
        height: int = DESCRIPTION_MAX_IMAGE_HEIGHT,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> list[tuple[bytes, float]]:
        if self._media_locator is not None:
            duration = end_time - start_time
            desired_frame_count = self.calculate_frame_count(
                camera,
                duration,
                ImageSourceEnum.recordings,
                height,
                frame_mode,
            )
            if desired_frame_count == 1:
                timestamps = [start_time + duration / 2]
            else:
                step = duration / (desired_frame_count - 1)
                timestamps = [
                    start_time + (i * step) for i in range(desired_frame_count)
                ]
            for timestamp in timestamps:
                self._materialize_recording_at(camera, timestamp)
                rounded_timestamp = math.ceil(timestamp)
                if rounded_timestamp != timestamp:
                    self._materialize_recording_at(camera, rounded_timestamp)
        return super().get_recording_frames(
            camera,
            start_time,
            end_time,
            height,
            frame_mode,
        )

    def _edge_event_id(self, thumb_path: str) -> str | None:
        parts = thumb_path.split("/")
        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "events":
            return parts[2] or None
        return None

    def get_preview_frames_as_bytes(
        self,
        camera: str,
        start_time: float,
        end_time: float,
        thumb_path_fallback: str,
        review_id: str,
        save_debug: bool,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> list[tuple[bytes, float]]:
        fallback = thumb_path_fallback
        if isinstance(fallback, str) and fallback.startswith("api/events/"):
            event_id = self._edge_event_id(fallback) or review_id
            event = SimpleNamespace(id=event_id, camera=camera, data={})
            snapshot = materialize_edge_event_snapshot(self._media_locator, event)
            if snapshot is not None:
                fallback = str(snapshot)
        return super().get_preview_frames_as_bytes(
            camera,
            start_time,
            end_time,
            fallback,
            review_id,
            save_debug,
            frame_mode,
        )

    def _normalized_final_data(self, final_data: dict[str, Any]) -> dict[str, Any]:
        normalized = copy.deepcopy(final_data)
        for field in ("start_time", "end_time"):
            value = normalized.get(field)
            if value is not None:
                parsed = _finite_float(value)
                if parsed is not None:
                    normalized[field] = parsed
        normalized["data"] = _normalize_review_data(normalized.get("data"))
        return normalized

    def _describe_finished_review(
        self,
        camera_config: Any,
        final_data: dict[str, Any],
        image_source: ImageSourceEnum,
        preview_fallback: bool = True,
        named_objects: list[tuple[str, str]] | None = None,
    ) -> None:
        super()._describe_finished_review(
            camera_config,
            self._normalized_final_data(final_data),
            image_source,
            preview_fallback=preview_fallback,
            named_objects=named_objects,
        )

    def regenerate_description(self, review_id: str) -> None:
        """Regenerate an edge review description with snapshot fallback."""
        client = self.genai_manager.description_client

        if client is None:
            logger.error("No GenAI provider is assigned the descriptions role")
            return

        try:
            review: ReviewSegment = ReviewSegment.get(ReviewSegment.id == review_id)
        except DoesNotExist:
            logger.error(
                "Review item %s not found for description generation", review_id
            )
            return

        camera_config = self.config.cameras.get(str(review.camera))

        if camera_config is None:
            logger.error("Camera %s no longer exists", review.camera)
            return

        if not camera_config.review.genai.enabled:
            logger.error(
                "GenAI review descriptions are not enabled for %s", review.camera
            )
            return

        final_data = model_to_dict(review)

        if final_data["end_time"] is None:
            logger.error("Review item %s has not ended yet", review_id)
            return

        self._describe_finished_review(
            camera_config,
            final_data,
            ImageSourceEnum.recordings,
            preview_fallback=True,
            named_objects=get_named_objects(
                final_data["data"].get("detections") or [],
                self.config.all_attributes,
            ),
        )


class ControlPlaneGenAIReviewService:
    """Generate review descriptions for recent edge reviews in control-plane mode."""

    def __init__(
        self,
        config: FrigateConfig,
        database_path: str | os.PathLike[str],
        genai_manager: GenAIClientManager,
        media_locator: SqliteMediaLocator | None,
        *,
        poll_interval: float = 2.0,
        quiet_seconds: float = 30.0,
        lookback_seconds: float = 1800.0,
        retry_seconds: float = 120.0,
        max_attempts: int = 3,
        clock: Any = time.time,
    ) -> None:
        self.config = config
        self._database_path = str(database_path)
        self.genai_manager = genai_manager
        self.media_locator = media_locator
        self.poll_interval = max(0.1, float(poll_interval))
        self.quiet_seconds = max(0.0, float(quiet_seconds))
        self.lookback_seconds = max(1.0, float(lookback_seconds))
        self.retry_seconds = max(1.0, float(retry_seconds))
        self.max_attempts = max(1, int(max_attempts))
        self._clock = clock
        self.requestor = _DirectReviewRequestor(self._database_path)
        self.metrics = _ControlPlaneMetrics()
        self.processor = ControlPlaneReviewDescriptionProcessor(
            config,
            self.requestor,
            self.metrics,
            genai_manager,
            media_locator,
        )
        self._lock = threading.RLock()
        self._attempts: dict[str, tuple[float, int]] = {}
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False
        self._closed = False

    def start(self) -> None:
        with self._lock:
            if self._closed or self._started:
                return
            self._started = True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="control_plane_genai_reviews",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._started = False
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(5.0, self.poll_interval + 2.0))
        self._thread = None
        try:
            self.processor.shutdown()
        finally:
            publisher = getattr(self.processor, "fast_triage_publisher", None)
            if publisher is not None:
                try:
                    publisher.stop()
                except Exception:
                    logger.debug(
                        "Ignoring fast triage publisher stop error",
                        exc_info=True,
                    )
            try:
                self.requestor.stop()
            except Exception:
                logger.debug("Ignoring review requestor stop error", exc_info=True)

    def update_config(self, config: FrigateConfig) -> None:
        with self._lock:
            self.config = config
            self.processor.config = config

    def regenerate_review_description(self, review_id: str) -> None:
        with self._lock:
            self.processor.handle_request(
                EmbeddingsRequestEnum.regenerate_review_description.value,
                {"review_id": review_id},
            )

    def summarize_review(self, start_ts: float, end_ts: float) -> str | None:
        with self._lock:
            result = self.processor.handle_request(
                EmbeddingsRequestEnum.summarize_review.value,
                {"start_ts": start_ts, "end_ts": end_ts},
            )
        return result if isinstance(result, str) else None

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._poll_once()
            except Exception:
                logger.exception("Control-plane GenAI review poll failed")
            self._stop_event.wait(self.poll_interval)

    def _prune_attempts_locked(self, now: float) -> None:
        expiry = now - max(
            self.lookback_seconds + self.retry_seconds * self.max_attempts,
            60.0,
        )
        stale = [
            review_id
            for review_id, (attempted_at, _) in self._attempts.items()
            if attempted_at < expiry
        ]
        for review_id in stale:
            self._attempts.pop(review_id, None)

    def _load_recent_reviews(self, now: float) -> list[dict[str, Any]]:
        latest = now - self.quiet_seconds
        earliest = now - self.lookback_seconds
        if latest < earliest:
            return []
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(self._database_path, timeout=60.0)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 60000")
            rows = connection.execute(
                """
                SELECT id, camera, start_time, end_time, severity, thumb_path, data
                FROM reviewsegment
                WHERE end_time IS NOT NULL
                  AND end_time <= ?
                  AND end_time >= ?
                ORDER BY end_time DESC
                """,
                (latest, earliest),
            ).fetchall()
            return [dict(row) for row in rows]
        except sqlite3.Error:
            logger.debug(
                "Unable to load recent reviews for control-plane GenAI",
                exc_info=True,
            )
            return []
        finally:
            if connection is not None:
                connection.close()

    def _executor_has_capacity(self) -> bool:
        executor = getattr(self.processor, "_description_executor", None)
        if executor is None:
            return True
        stats = executor.stats()
        capacity = int(stats.get("capacity", 0) or 0)
        if capacity <= 0:
            return True
        pending = int(stats.get("pending", 0) or 0)
        active = int(stats.get("active", 0) or 0)
        return pending + active < capacity

    def _should_describe(self, review: Mapping[str, Any]) -> bool:
        camera = review.get("camera")
        if not isinstance(camera, str) or not camera:
            return False
        camera_config = self.processor.config.cameras.get(camera)
        if camera_config is None:
            return False
        genai = camera_config.review.genai
        if not genai.enabled:
            return False
        severity = review.get("severity")
        if severity == "alert" and not genai.alerts:
            return False
        if severity == "detection" and not genai.detections:
            return False
        return self.processor.genai_manager.description_client is not None

    def _review_after(self, review: Mapping[str, Any]) -> dict[str, Any] | None:
        review_id = review.get("id")
        camera = review.get("camera")
        if not isinstance(review_id, str) or not review_id:
            return None
        if not isinstance(camera, str) or not camera:
            return None
        start_time = _finite_float(review.get("start_time"))
        end_time = _finite_float(review.get("end_time"))
        if start_time is None or end_time is None:
            return None
        data = _normalize_review_data(review.get("data"))
        data["metadata"] = None
        return {
            "id": review_id,
            "camera": camera,
            "start_time": start_time,
            "end_time": end_time,
            "severity": review.get("severity") or "detection",
            "thumb_path": review.get("thumb_path") or "",
            "data": data,
        }

    def _poll_once(self) -> None:
        if self._closed:
            return
        if self.processor.genai_manager.description_client is None:
            return
        now = float(self._clock())
        reviews = self._load_recent_reviews(now)
        if not reviews:
            return
        with self._lock:
            if self._closed:
                return
            self._prune_attempts_locked(now)
            for review in reviews:
                if self._closed or self._stop_event.is_set():
                    return
                review_id = review.get("id")
                if not isinstance(review_id, str) or not review_id:
                    continue
                previous_attempt = self._attempts.get(review_id)
                if previous_attempt is not None:
                    last_attempt_at, attempt_count = previous_attempt
                    if attempt_count >= self.max_attempts:
                        continue
                    if now - last_attempt_at < self.retry_seconds:
                        continue
                data = _load_json(review.get("data"))
                if data.get("source") != "edge":
                    continue
                if data.get("metadata"):
                    continue
                if not self._should_describe(review):
                    continue
                if not self._executor_has_capacity():
                    return
                after = self._review_after(review)
                if after is None:
                    continue
                attempt_count = (
                    1 if previous_attempt is None else previous_attempt[1] + 1
                )
                self._attempts[review_id] = (now, attempt_count)
                try:
                    self.processor.process_data(
                        {"type": "end", "after": after},
                        PostProcessDataEnum.review,
                    )
                except Exception:
                    if previous_attempt is None:
                        self._attempts.pop(review_id, None)
                    else:
                        self._attempts[review_id] = previous_attempt
                    logger.exception(
                        "Failed to submit GenAI description for review %s",
                        review_id,
                    )
