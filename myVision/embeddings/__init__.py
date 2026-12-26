"""SQLite-vec embeddings database."""

import base64
import logging
import os
import sys
import threading
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

import cv2
import regex
from pathvalidate import ValidationError, sanitize_filename

from myVision.comms.embeddings_updater import EmbeddingsRequestEnum, EmbeddingsRequestor
from myVision.config import FrigateConfig
from myVision.const import FACE_DIR, PROCESS_PRIORITY_HIGH
from myVision.data_processing.common.target_candidates import (
    TARGET_CANDIDATE_TIMEOUT_MS,
)
from myVision.data_processing.types import DataProcessorMetrics
from myVision.db.sqlitevecq import SqliteVecQueueDatabase
from myVision.frame_privacy.status import install_stats_channel
from myVision.models import Event
from myVision.scale.config_policy import (
    DEFAULT_SEMANTIC_SEARCH_CANDIDATE_LIMIT,
    MAX_SEMANTIC_SEARCH_CANDIDATE_LIMIT,
)
from myVision.scale.semantic_scoring import (
    DESCRIPTION_MODALITY,
    VISUAL_MODALITY,
    FusionWeights,
    InMemorySemanticScoringStore,
    SemanticScoringStore,
    SemanticSearchScoring,
    SharedNormalizationStats,
    SqliteSemanticScoringStore,
    semantic_search_model_version,
)
from myVision.scale.vector import ModelVersion
from myVision.util.builtin import serialize
from myVision.util.classification import kickoff_model_training
from myVision.util.path import safe_join
from myVision.util.process import FrigateProcess

logger = logging.getLogger(__name__)


class EmbeddingProcess(FrigateProcess):
    def __init__(
        self,
        config: FrigateConfig,
        metrics: DataProcessorMetrics,
        stop_event: MpEvent,
        camera_metrics: Any | None = None,
    ) -> None:
        super().__init__(
            stop_event,
            PROCESS_PRIORITY_HIGH,
            name="myVision.embeddings_manager",
            daemon=True,
        )
        self.config = config
        self.metrics = metrics
        self.camera_metrics = camera_metrics

    def run(self) -> None:
        # imported here so that importing this package does not pull in the
        # processors, which import back into it and form a cycle
        from .maintainer import EmbeddingMaintainer

        self.pre_run_setup(self.config.logger)

        if self.camera_metrics is not None:
            # the images this process hands to a vision model report what the
            # frame privacy transform actually applied through the shared
            # camera metrics the main process aggregates
            install_stats_channel(self.camera_metrics)

        # frame conversions and crops here are one-off calls, and OpenCV's
        # per-core thread pool burns ~8x the CPU of running them inline
        cv2.setNumThreads(1)

        maintainer = EmbeddingMaintainer(
            self.config,
            self.metrics,
            self.stop_event,
        )
        maintainer.start()
        maintainer.join()

        # If the maintainer thread exited but no shutdown was requested, it
        # crashed. Surface as a non-zero exit so the watchdog restarts us
        # instead of treating the silent thread death as a clean shutdown.
        if not self.stop_event.is_set():
            logger.error("Embeddings maintainer thread exited unexpectedly")
            sys.exit(1)


class EmbeddingsContext:
    def __init__(
        self,
        db: SqliteVecQueueDatabase,
        candidate_limit: int = DEFAULT_SEMANTIC_SEARCH_CANDIDATE_LIMIT,
        *,
        semantic_model: ModelVersion | None = None,
        fusion_weights: FusionWeights | None = None,
        scoring_store: SemanticScoringStore | None = None,
    ):
        self.db = db
        self.candidate_limit = candidate_limit
        self.requestor = EmbeddingsRequestor()
        self._owns_scoring_store = False

        store = scoring_store
        if store is None:
            database = getattr(db, "database", None)
            if (
                isinstance(database, str)
                and database
                and database != ":memory:"
                and not database.startswith("file:")
            ):
                try:
                    store = SqliteSemanticScoringStore(database)
                    self._owns_scoring_store = True
                except Exception:
                    logger.exception(
                        "Failed to initialize shared semantic scoring store; "
                        "falling back to process-local statistics"
                    )
                    store = InMemorySemanticScoringStore()
            else:
                store = InMemorySemanticScoringStore()

        model = semantic_model or semantic_search_model_version(None)
        weights = fusion_weights or FusionWeights()
        self.semantic_scoring = SemanticSearchScoring(model, store, weights)
        self.thumb_stats = SharedNormalizationStats(
            self.semantic_scoring, VISUAL_MODALITY
        )
        self.desc_stats = SharedNormalizationStats(
            self.semantic_scoring, DESCRIPTION_MODALITY
        )

    def stop(self):
        """Close shared scoring resources and stop the embeddings requestor."""
        if getattr(self, "_owns_scoring_store", False):
            close = getattr(self.semantic_scoring.store, "close", None)
            if callable(close):
                close()
            self._owns_scoring_store = False
        self.requestor.stop()

    def _effective_candidate_limit(self, candidate_limit: int | None) -> int:
        if candidate_limit is not None:
            if type(candidate_limit) is not int or candidate_limit < 1:
                raise ValueError("candidate_limit must be a positive integer")
            return min(candidate_limit, MAX_SEMANTIC_SEARCH_CANDIDATE_LIMIT)
        configured = getattr(
            self, "candidate_limit", DEFAULT_SEMANTIC_SEARCH_CANDIDATE_LIMIT
        )
        if type(configured) is not int or configured < 1:
            return DEFAULT_SEMANTIC_SEARCH_CANDIDATE_LIMIT
        return min(configured, MAX_SEMANTIC_SEARCH_CANDIDATE_LIMIT)

    def _search_vector_candidates(
        self,
        table: str,
        column: str,
        query_embedding: bytes,
        event_ids: list[str] | None = None,
        candidate_limit: int | None = None,
    ) -> list[tuple[str, float]]:
        limit = self._effective_candidate_limit(candidate_limit)
        allowed_ids: set[str] | None = None
        if event_ids is not None:
            allowed_ids = {str(event_id) for event_id in event_ids}
            if not allowed_ids:
                return []
            target = min(limit, len(allowed_ids))
        else:
            target = limit

        k = limit
        max_k = max(MAX_SEMANTIC_SEARCH_CANDIDATE_LIMIT, k)
        while True:
            sql_query = f"""
                SELECT
                    id,
                    distance
                FROM {table}
                WHERE {column} MATCH ?
                    AND k = {k}
                ORDER BY distance, id
            """
            rows = self.db.execute_sql(sql_query, [query_embedding]).fetchall()
            matched: dict[str, float] = {}
            for row in rows:
                event_id = str(row[0])
                if allowed_ids is not None and event_id not in allowed_ids:
                    continue
                distance = float(row[1])
                if event_id not in matched or distance < matched[event_id]:
                    matched[event_id] = distance
            if len(matched) >= target or len(rows) < k or k >= max_k:
                ordered = sorted(matched.items(), key=lambda item: (item[1], item[0]))
                return [(event_id, distance) for event_id, distance in ordered[:target]]
            next_k = min(k * 2, max_k)
            if next_k <= k:
                ordered = sorted(matched.items(), key=lambda item: (item[1], item[0]))
                return [(event_id, distance) for event_id, distance in ordered[:target]]
            k = next_k

    def search_thumbnail(
        self,
        query: Event | str,
        event_ids: list[str] | None = None,
        candidate_limit: int | None = None,
    ) -> list[tuple[str, float]]:
        if query.__class__ == Event:
            cursor = self.db.execute_sql(
                """
                SELECT thumbnail_embedding FROM vec_thumbnails WHERE id = ?
                """,
                [query.id],
            )

            row = cursor.fetchone() if cursor else None

            if row:
                query_embedding = row[0]
            else:
                # If no embedding found, generate it and return it
                data = self.requestor.send_data(
                    EmbeddingsRequestEnum.embed_thumbnail.value,
                    {"id": str(query.id), "thumbnail": str(query.thumbnail)},
                )

                if not data:
                    return []

                query_embedding = serialize(data)
        else:
            data = self.requestor.send_data(
                EmbeddingsRequestEnum.generate_search.value, query
            )

            if not data:
                return []

            query_embedding = serialize(data)

        return self._search_vector_candidates(
            "vec_thumbnails",
            "thumbnail_embedding",
            query_embedding,
            event_ids,
            candidate_limit,
        )

    def search_description(
        self,
        query_text: str,
        event_ids: list[str] | None = None,
        candidate_limit: int | None = None,
    ) -> list[tuple[str, float]]:
        data = self.requestor.send_data(
            EmbeddingsRequestEnum.generate_search.value, query_text
        )

        if not data:
            return []

        query_embedding = serialize(data)

        return self._search_vector_candidates(
            "vec_descriptions",
            "description_embedding",
            query_embedding,
            event_ids,
            candidate_limit,
        )

    def register_face(self, face_name: str, image_data: bytes) -> dict[str, Any]:
        return self.requestor.send_data(
            EmbeddingsRequestEnum.register_face.value,
            {
                "face_name": face_name,
                "image": base64.b64encode(image_data).decode("ASCII"),
            },
        )

    def register_face_batch(
        self, face_name: str, images: list[bytes]
    ) -> dict[str, Any]:
        return self.requestor.send_data(
            EmbeddingsRequestEnum.register_face_batch.value,
            {
                "face_name": face_name,
                "images": [base64.b64encode(image).decode("ASCII") for image in images],
            },
        )

    def recognize_face(self, image_data: bytes) -> dict[str, Any]:
        return self.requestor.send_data(
            EmbeddingsRequestEnum.recognize_face.value,
            {
                "image": base64.b64encode(image_data).decode("ASCII"),
            },
        )

    def recognize_plate(
        self,
        image_data: bytes,
        camera: str | None = None,
        source_width: int | None = None,
        source_height: int | None = None,
    ) -> dict[str, Any]:
        payload = {
            "image": base64.b64encode(image_data).decode("ASCII"),
            "camera": camera,
        }

        if source_width is not None:
            payload["source_width"] = source_width

        if source_height is not None:
            payload["source_height"] = source_height

        return self.requestor.send_data(
            EmbeddingsRequestEnum.recognize_plate.value,
            payload,
        )

    def detect_targets(
        self, frames: list[dict[str, Any]], types: list[str]
    ) -> dict[str, Any] | None:
        """Detect face and plate candidates on pause frames.

        Args:
            frames: Frame dictionaries with frame_time, stream_type and raw
                image bytes in the image key.
            types: Candidate kinds to detect.

        Returns:
            The detector response, or None when detection timed out, was busy,
            or the embeddings process is unavailable.
        """
        frame_payloads = []

        for index, frame in enumerate(frames):
            frame_payload = {
                "index": index,
                "frame_time": frame["frame_time"],
                "stream_type": frame.get("stream_type"),
                "image": base64.b64encode(frame["image"]).decode("ASCII"),
            }

            for key in (
                "camera",
                "source_width",
                "source_height",
                "detect_width",
                "detect_height",
                "hosts",
                "host_sources",
                "host_errors",
                "no_host_types",
                "hosts_truncated",
            ):
                if key in frame:
                    frame_payload[key] = frame[key]

            frame_payloads.append(frame_payload)

        payload = {"types": types, "frames": frame_payloads}
        result = self.requestor.send_data(
            EmbeddingsRequestEnum.detect_targets.value,
            payload,
            timeout_ms=TARGET_CANDIDATE_TIMEOUT_MS,
        )

        if not isinstance(result, dict):
            return None

        return result

    def get_face_ids(self, name: str) -> list[str]:
        sql_query = """
            SELECT
                id
            FROM vec_descriptions
            WHERE id LIKE ?
        """

        return self.db.execute_sql(sql_query, (f"%{name}%",)).fetchall()

    def reprocess_face(self, face_file: str) -> dict[str, Any]:
        return self.requestor.send_data(
            EmbeddingsRequestEnum.reprocess_face.value, {"image_file": face_file}
        )

    def clear_face_classifier(self) -> None:
        self.requestor.send_data(
            EmbeddingsRequestEnum.clear_face_classifier.value, None
        )

    def delete_face_ids(self, face: str, ids: list[str]) -> None:
        folder = safe_join(FACE_DIR, face)

        if folder is None:
            logger.warning("Not deleting faces for invalid name %s", face)
            return

        for id in ids:
            file_path = safe_join(folder, id)

            if file_path and os.path.isfile(file_path):
                os.unlink(file_path)

        if face != "train" and len(os.listdir(folder)) == 0:
            os.rmdir(folder)

        self.requestor.send_data(
            EmbeddingsRequestEnum.clear_face_classifier.value, None
        )

    def rename_face(self, old_name: str, new_name: str) -> None:
        valid_name_pattern = r"^[\p{L}\p{N}\s'_-]{1,50}$"

        try:
            sanitized_old_name = sanitize_filename(old_name, replacement_text="_")
            sanitized_new_name = sanitize_filename(new_name, replacement_text="_")
        except ValidationError as e:
            raise ValueError(f"Invalid face name: {str(e)}") from e

        if not regex.match(valid_name_pattern, old_name):
            raise ValueError(f"Invalid old face name: {old_name}")
        if not regex.match(valid_name_pattern, new_name):
            raise ValueError(f"Invalid new face name: {new_name}")
        if sanitized_old_name != old_name:
            raise ValueError(f"Old face name contains invalid characters: {old_name}")
        if sanitized_new_name != new_name:
            raise ValueError(f"New face name contains invalid characters: {new_name}")

        old_path = os.path.normpath(os.path.join(FACE_DIR, old_name))
        new_path = os.path.normpath(os.path.join(FACE_DIR, new_name))

        # Prevent path traversal
        if not old_path.startswith(
            os.path.normpath(FACE_DIR)
        ) or not new_path.startswith(os.path.normpath(FACE_DIR)):
            raise ValueError("Invalid path detected")

        if not os.path.exists(old_path):
            raise ValueError(f"Face {old_name} not found.")

        os.rename(old_path, new_path)

        self.requestor.send_data(
            EmbeddingsRequestEnum.clear_face_classifier.value, None
        )

    def update_description(self, event_id: str, description: str) -> None:
        self.requestor.send_data(
            EmbeddingsRequestEnum.embed_description.value,
            {"id": event_id, "description": description},
        )

    def reprocess_plate(self, event: dict[str, Any]) -> dict[str, Any]:
        return self.requestor.send_data(
            EmbeddingsRequestEnum.reprocess_plate.value, {"event": event}
        )

    def reindex_embeddings(self) -> dict[str, Any]:
        return self.requestor.send_data(EmbeddingsRequestEnum.reindex.value, {})

    def start_classification_training(self, model_name: str) -> dict[str, Any]:
        threading.Thread(
            target=kickoff_model_training,
            args=(self.requestor, model_name),
            daemon=True,
        ).start()
        return {"success": True, "message": f"Began training {model_name} model."}

    def transcribe_audio(self, event: dict[str, any]) -> dict[str, any]:
        return self.requestor.send_data(
            EmbeddingsRequestEnum.transcribe_audio.value, {"event": event}
        )

    def generate_description_embedding(self, text: str) -> None:
        return self.requestor.send_data(
            EmbeddingsRequestEnum.embed_description.value,
            {"id": None, "description": text, "upsert": False},
        )

    def generate_image_embedding(self, event_id: str, thumbnail: bytes) -> None:
        return self.requestor.send_data(
            EmbeddingsRequestEnum.embed_thumbnail.value,
            {"id": str(event_id), "thumbnail": str(thumbnail), "upsert": False},
        )

    def generate_review_summary(self, start_ts: float, end_ts: float) -> str | None:
        return self.requestor.send_data(
            EmbeddingsRequestEnum.summarize_review.value,
            {"start_ts": start_ts, "end_ts": end_ts},
        )

    def regenerate_review_description(self, review_id: str) -> None:
        self.requestor.send_data(
            EmbeddingsRequestEnum.regenerate_review_description.value,
            {"review_id": review_id},
        )
