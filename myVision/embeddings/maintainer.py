"""Maintain embeddings in SQLite-vec."""

import base64
import datetime
import json
import logging
import threading
import time
from concurrent.futures import Future
from dataclasses import replace
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

import cv2
import numpy as np
from peewee import DoesNotExist

from myVision.comms.config_updater import ConfigSubscriber
from myVision.comms.detections_updater import (
    DetectionPublisher,
    DetectionSubscriber,
    DetectionTypeEnum,
)
from myVision.comms.embeddings_updater import (
    EmbeddingsRequestEnum,
    EmbeddingsResponder,
)
from myVision.comms.event_metadata_updater import (
    EventMetadataPublisher,
    EventMetadataSubscriber,
    EventMetadataTypeEnum,
)
from myVision.comms.events_updater import EventEndSubscriber, EventUpdateSubscriber
from myVision.comms.inter_process import InterProcessRequestor
from myVision.comms.recordings_updater import (
    RecordingsDataSubscriber,
    RecordingsDataTypeEnum,
)
from myVision.comms.review_updater import ReviewDataSubscriber
from myVision.config import FrigateConfig
from myVision.config.camera.camera import CameraTypeEnum
from myVision.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from myVision.config.classification import ObjectClassificationType
from myVision.data_processing.common.face.detector import DetectionResult
from myVision.data_processing.common.license_plate.model import (
    LicensePlateModelRunner,
)
from myVision.data_processing.common.target_candidates import (
    FACE_KIND,
    MAX_TARGET_FRAMES,
    PERSON_HOST_KIND,
    PLATE_KIND,
    VEHICLE_HOST_KIND,
    TargetCandidate,
    build_face_candidates,
    build_plate_candidates,
    crop_box,
    expand_box,
    normalized_box,
    selection_padding,
    sharpness_score,
    source_area_to_detect,
)
from myVision.data_processing.post.api import PostProcessorApi
from myVision.data_processing.post.audio_transcription import (
    AudioTranscriptionPostProcessor,
)
from myVision.data_processing.post.license_plate import (
    LicensePlatePostProcessor,
)
from myVision.data_processing.post.object_descriptions import ObjectDescriptionProcessor
from myVision.data_processing.post.review_descriptions import ReviewDescriptionProcessor
from myVision.data_processing.post.semantic_trigger import SemanticTriggerProcessor
from myVision.data_processing.real_time.api import RealTimeProcessorApi
from myVision.data_processing.real_time.bird import BirdRealTimeProcessor
from myVision.data_processing.real_time.custom_classification import (
    CustomObjectClassificationProcessor,
    CustomStateClassificationProcessor,
)
from myVision.data_processing.real_time.face import FaceRealTimeProcessor
from myVision.data_processing.real_time.license_plate import (
    LicensePlateRealTimeProcessor,
)
from myVision.data_processing.types import DataProcessorMetrics, PostProcessDataEnum
from myVision.db.sqlitevecq import SqliteVecQueueDatabase
from myVision.detectors.detection_runners import snapshot_loaded_devices
from myVision.embeddings.types import fold_runtime_devices
from myVision.events.types import (
    EventStateEnum,
    EventTypeEnum,
    RegenerateDescriptionEnum,
)
from myVision.genai import GenAIClientManager
from myVision.models import Event, Recordings, ReviewSegment, Timeline, Trigger
from myVision.scale.config_policy import is_semantic_search_enabled
from myVision.scale.embedding_pool import EmbeddingLane, EmbeddingPoolError
from myVision.types import TrackedObjectUpdateTypesEnum
from myVision.util.builtin import serialize
from myVision.util.file import get_event_thumbnail_bytes
from myVision.util.image import SharedMemoryFrameManager

from .embeddings import Embeddings

logger = logging.getLogger(__name__)

MAX_THUMBNAILS = 10
HOST_CONTAINMENT_RATIO = 0.8
HOST_DETECTION_BUDGET_S = 2.0

GENAI_UPDATE_TOPICS = frozenset(
    {
        CameraConfigUpdateEnum.add.name,
        CameraConfigUpdateEnum.objects.name,
        CameraConfigUpdateEnum.object_genai.name,
        CameraConfigUpdateEnum.review.name,
        CameraConfigUpdateEnum.review_genai.name,
    }
)


class EmbeddingMaintainer(threading.Thread):
    """Handle embedding queue and post event updates."""

    def __init__(
        self,
        config: FrigateConfig,
        metrics: DataProcessorMetrics,
        stop_event: MpEvent,
    ) -> None:
        super().__init__(name="embeddings_maintainer")
        self.config = config
        self.metrics = metrics
        self._published_devices: dict[str, str] = {}
        self.embeddings = None
        self._pending_semantic_triggers: list[
            tuple[Future[object], SemanticTriggerProcessor, dict[str, Any]]
        ] = []
        self.config_updater = CameraConfigUpdateSubscriber(
            self.config,
            self.config.cameras,
            [
                CameraConfigUpdateEnum.add,
                CameraConfigUpdateEnum.remove,
                CameraConfigUpdateEnum.detect,
                CameraConfigUpdateEnum.face_recognition,
                CameraConfigUpdateEnum.ffmpeg,
                CameraConfigUpdateEnum.lpr,
                CameraConfigUpdateEnum.motion,
                CameraConfigUpdateEnum.objects,
                CameraConfigUpdateEnum.object_genai,
                CameraConfigUpdateEnum.review,
                CameraConfigUpdateEnum.review_genai,
                CameraConfigUpdateEnum.semantic_search,
                CameraConfigUpdateEnum.zones,
            ],
        )
        self.enrichment_config_subscriber = ConfigSubscriber("config/")

        # Configure Frigate DB
        db = SqliteVecQueueDatabase(
            config.database.path,
            pragmas={
                "auto_vacuum": "FULL",  # Does not defragment database
                "cache_size": -512 * 1000,  # 512MB of cache
                "synchronous": "NORMAL",  # Safe when using WAL https://www.sqlite.org/pragma.html#pragma_synchronous
            },
            timeout=max(
                60, 10 * len([c for c in config.cameras.values() if c.enabled])
            ),
            load_vec_extension=True,
        )
        models = [Event, Recordings, ReviewSegment, Timeline, Trigger]
        db.bind(models)

        self.genai_manager = GenAIClientManager(config)

        if config.semantic_search.enabled:
            self.embeddings = Embeddings(config, db, metrics, self.genai_manager)

            # Check if we need to re-index events
            if config.semantic_search.reindex:
                self.embeddings.reindex()

            # Sync semantic search triggers in db with config
            self.embeddings.sync_triggers()

        # create communication for updating event descriptions
        self.requestor = InterProcessRequestor()

        self.event_subscriber = EventUpdateSubscriber()
        self.event_end_subscriber = EventEndSubscriber()
        self.event_metadata_publisher = EventMetadataPublisher()
        self.event_metadata_subscriber = EventMetadataSubscriber(
            EventMetadataTypeEnum.regenerate_description
        )
        self.recordings_subscriber = RecordingsDataSubscriber(
            RecordingsDataTypeEnum.saved
        )
        self.review_subscriber = ReviewDataSubscriber("")
        self.detection_subscriber = DetectionSubscriber(DetectionTypeEnum.video.value)
        self.detection_publisher = DetectionPublisher(DetectionTypeEnum.all.value)
        self.embeddings_responder = EmbeddingsResponder()
        self.frame_manager = SharedMemoryFrameManager()

        self.detected_license_plates: dict[str, dict[str, Any]] = {}

        # model runners to share between realtime and post processors
        self._lpr_model_runner: LicensePlateModelRunner | None = None

        # realtime processors
        self.realtime_processors: list[RealTimeProcessorApi] = []

        if self.config.classification.bird.enabled:
            self.realtime_processors.append(
                BirdRealTimeProcessor(
                    self.config, self.event_metadata_publisher, metrics
                )
            )

        for model_config in self.config.classification.custom.values():
            if not model_config.enabled:
                continue

            self.realtime_processors.append(
                CustomStateClassificationProcessor(
                    self.config, model_config, self.requestor, self.metrics
                )
                if model_config.state_config != None
                else CustomObjectClassificationProcessor(
                    self.config,
                    model_config,
                    self.event_metadata_publisher,
                    self.requestor,
                    self.metrics,
                )
            )

        # post processors
        self.post_processors: list[PostProcessorApi] = []

        if any(
            c.enabled_in_config and c.audio_transcription.enabled
            for c in self.config.cameras.values()
        ):
            self.post_processors.append(
                AudioTranscriptionPostProcessor(
                    self.config,
                    self.requestor,
                    self.embeddings,
                    metrics,
                    self.genai_manager,
                )
            )

        self.semantic_trigger_processor: SemanticTriggerProcessor | None = None
        if self.config.semantic_search.enabled:
            self.semantic_trigger_processor = SemanticTriggerProcessor(
                db,
                self.config,
                self.requestor,
                self.event_metadata_publisher,
                metrics,
                self.embeddings,
            )
            self.post_processors.append(self.semantic_trigger_processor)

        self._sync_face_lpr_processors()
        self._sync_genai_processors()

        self.stop_event = stop_event

        # recordings data
        self.recordings_available_through: dict[str, float] = {}

    def _sync_face_lpr_processors(self) -> None:
        """Create face and LPR processors once a camera explicitly opts in.

        The global face/LPR switches are only master switches. Models stay
        loaded after creation, so disabling every camera does not unload them.
        """
        cameras = self.config.cameras.values()

        if any(c.face_recognition.enabled for c in cameras) and not any(
            isinstance(p, FaceRealTimeProcessor) for p in self.realtime_processors
        ):
            logger.debug("Face recognition enabled, initializing FaceRealTimeProcessor")
            self.realtime_processors.append(
                FaceRealTimeProcessor(
                    self.config,
                    self.requestor,
                    self.event_metadata_publisher,
                    self.metrics,
                )
            )
            logger.debug("FaceRealTimeProcessor initialized successfully")

        if not any(c.lpr.enabled for c in cameras):
            return

        if self._lpr_model_runner is None:
            self._lpr_model_runner = LicensePlateModelRunner(
                self.requestor,
                device=self.config.lpr.device,
                model_size=self.config.lpr.model_size,
            )

        if not any(
            isinstance(p, LicensePlateRealTimeProcessor)
            for p in self.realtime_processors
        ):
            self.realtime_processors.append(
                LicensePlateRealTimeProcessor(
                    self.config,
                    self.requestor,
                    self.event_metadata_publisher,
                    self.metrics,
                    self._lpr_model_runner,
                    self.detected_license_plates,
                )
            )

        if not any(
            isinstance(p, LicensePlatePostProcessor) for p in self.post_processors
        ):
            self.post_processors.append(
                LicensePlatePostProcessor(
                    self.config,
                    self.requestor,
                    self.event_metadata_publisher,
                    self.metrics,
                    self._lpr_model_runner,
                    self.detected_license_plates,
                )
            )

    def _sync_genai_processors(self) -> None:
        """Create GenAI post processors for cameras that have GenAI enabled.

        Called at startup and again after camera config updates so enabling
        GenAI on the first camera does not require a restart. Processors are
        never removed once created.

        A profile can turn GenAI on without setting enabled_in_config, so both
        flags are checked.
        """
        cameras = self.config.cameras.values()

        if any(
            c.review.genai.enabled
            or c.review.genai.enabled_in_config
            or c.review.genai.fast_triage.enabled
            or c.review.genai.fast_triage.enabled_in_config
            for c in cameras
        ) and not any(
            isinstance(p, ReviewDescriptionProcessor) for p in self.post_processors
        ):
            logger.debug("Initializing review description processor")
            self.post_processors.append(
                ReviewDescriptionProcessor(
                    self.config,
                    self.requestor,
                    self.metrics,
                    self.genai_manager,
                )
            )

        if any(
            c.objects.genai.enabled or c.objects.genai.enabled_in_config
            for c in cameras
        ) and not any(
            isinstance(p, ObjectDescriptionProcessor) for p in self.post_processors
        ):
            logger.debug("Initializing object description processor")
            self.post_processors.append(
                ObjectDescriptionProcessor(
                    self.config,
                    self.embeddings,
                    self.requestor,
                    self.metrics,
                    self.genai_manager,
                    self.semantic_trigger_processor,
                )
            )

    def _check_camera_config_updates(self) -> None:
        """Apply camera config updates and register newly enabled processors."""
        updated_topics = self.config_updater.check_for_updates()

        for camera in updated_topics.get("remove", []):
            self.frame_manager.close_camera(camera)

        if updated_topics.keys() & {
            CameraConfigUpdateEnum.add.name,
            CameraConfigUpdateEnum.face_recognition.name,
            CameraConfigUpdateEnum.lpr.name,
        }:
            self._sync_face_lpr_processors()

        if updated_topics.keys() & GENAI_UPDATE_TOPICS:
            self._sync_genai_processors()

    def run(self) -> None:
        """Maintain a SQLite-vec database for semantic search."""
        while not self.stop_event.is_set():
            self._check_camera_config_updates()
            self._check_enrichment_config_updates()
            self._process_requests()
            self._process_updates()
            self._process_recordings_updates()
            self._process_review_updates()
            self._process_frame_updates()
            self._process_deferred_results()
            self._expire_dedicated_lpr()
            self._process_finalized()
            self._process_event_metadata()
            self._publish_runtime_devices()

        # Shutdown deferred processors
        self._shutdown_processors()

        self.config_updater.stop()
        self.enrichment_config_subscriber.stop()
        self.event_subscriber.stop()
        self.event_end_subscriber.stop()
        self.recordings_subscriber.stop()
        self.detection_subscriber.stop()
        self.detection_publisher.stop()
        self.event_metadata_publisher.stop()
        self.event_metadata_subscriber.stop()
        self.embeddings_responder.stop()
        self.requestor.stop()
        logger.info("Exiting embeddings maintenance...")

    def _shutdown_processors(self) -> None:
        """Shut down realtime, post, and embedding workers."""
        for processor in self.realtime_processors:
            processor.shutdown()

        for processor in self.post_processors:
            processor.shutdown()

        embeddings = getattr(self, "embeddings", None)
        shutdown = getattr(embeddings, "shutdown", None)
        if callable(shutdown):
            shutdown()

    def _check_enrichment_config_updates(self) -> None:
        """Check for enrichment config updates and delegate to processors."""
        topic, payload = self.enrichment_config_subscriber.check_for_update()

        if topic is None:
            return

        # Custom classification add/remove requires managing the processor list
        if topic.startswith("config/classification/custom/"):
            self._handle_custom_classification_update(topic, payload)
            return

        if topic == "config/genai":
            self.config.genai = payload
            self.genai_manager.update_config(self.config)

        # Broadcast to all processors — each decides if the topic is relevant
        for processor in self.realtime_processors:
            processor.update_config(topic, payload)

        for processor in self.post_processors:
            processor.update_config(topic, payload)

        # Apply the global master switch before deciding whether a camera opt-in
        # now needs a model. Existing processors already consumed the payload.
        if topic == "config/face_recognition" and payload is not None:
            self.config.face_recognition = payload
            self._sync_face_lpr_processors()
        elif topic == "config/lpr" and payload is not None:
            self.config.lpr = payload
            self._sync_face_lpr_processors()

    def _remove_custom_classification_processor(self, model_name: str) -> None:
        """Shut down and drop any running processor for a custom model."""
        remaining = []
        for processor in self.realtime_processors:
            if (
                isinstance(
                    processor,
                    (
                        CustomStateClassificationProcessor,
                        CustomObjectClassificationProcessor,
                    ),
                )
                and processor.model_config.name == model_name
            ):
                processor.shutdown()
            else:
                remaining.append(processor)
        self.realtime_processors = remaining
        self.metrics.classification_speeds.pop(model_name, None)
        self.metrics.classification_cps.pop(model_name, None)

    def _handle_custom_classification_update(
        self, topic: str, model_config: Any
    ) -> None:
        """Handle add/remove of custom classification processors."""
        model_name = topic.split("/")[-1]

        if model_config is None:
            self._remove_custom_classification_processor(model_name)
            logger.info(
                f"Successfully removed classification processor for model: {model_name}"
            )
            return

        self.config.classification.custom[model_name] = model_config

        # A disabled model must not run; tear down any existing processor and
        # do not register a new one.
        if not model_config.enabled:
            self._remove_custom_classification_processor(model_name)
            logger.info(f"Disabled classification processor for model: {model_name}")
            return

        for processor in self.realtime_processors:
            if (
                isinstance(
                    processor,
                    (
                        CustomStateClassificationProcessor,
                        CustomObjectClassificationProcessor,
                    ),
                )
                and processor.model_config.name == model_name
            ):
                processor.model_config = model_config
                logger.debug(
                    f"Updated config for classification processor: {model_name}"
                )
                return

        if model_config.state_config is not None:
            processor = CustomStateClassificationProcessor(
                self.config, model_config, self.requestor, self.metrics
            )
        else:
            processor = CustomObjectClassificationProcessor(
                self.config,
                model_config,
                self.event_metadata_publisher,
                self.requestor,
                self.metrics,
            )

        self.realtime_processors.append(processor)
        logger.info(
            f"Added classification processor for model: {model_name} (type: {type(processor).__name__})"
        )

    def _detect_targets(self, data: dict[str, Any]) -> dict[str, Any]:
        """Detect face and plate candidates on pause frames.

        Models stay loaded in their realtime processors, so this only decodes
        the submitted frames, runs the existing detectors, and scores the
        regions on the source image.
        """
        requested = {
            kind
            for kind in (data.get("types") or [FACE_KIND, PLATE_KIND])
            if kind in {FACE_KIND, PLATE_KIND}
        }
        face_processor = next(
            (
                processor
                for processor in self.realtime_processors
                if isinstance(processor, FaceRealTimeProcessor)
            ),
            None,
        )
        plate_processor = next(
            (
                processor
                for processor in self.realtime_processors
                if isinstance(processor, LicensePlateRealTimeProcessor)
            ),
            None,
        )

        unavailable = [
            kind
            for kind, processor in (
                (FACE_KIND, face_processor),
                (PLATE_KIND, plate_processor),
            )
            if kind in requested and processor is None
        ]

        frames = []
        for frame in (data.get("frames") or [])[:MAX_TARGET_FRAMES]:
            index = frame.get("index")
            frame_time = frame.get("frame_time")
            stream_type = frame.get("stream_type")
            encoded = frame.get("image")
            host_metadata = self._frame_host_metadata(frame)

            try:
                image = cv2.imdecode(
                    np.frombuffer(base64.b64decode(encoded), dtype=np.uint8),
                    cv2.IMREAD_COLOR,
                )
            except (TypeError, ValueError):
                image = None

            if image is None:
                frames.append(
                    {
                        "index": index,
                        "frame_time": frame_time,
                        "stream_type": stream_type,
                        "error": "Invalid image data",
                        "score": 0.0,
                        "candidates": [],
                        **host_metadata,
                    }
                )
                continue

            height, width = image.shape[:2]
            hosted_candidates: list[tuple[TargetCandidate, dict[str, Any] | None]] = []
            hosts = host_metadata["hosts"]
            face_hosts = (
                [
                    host
                    for host in hosts
                    if isinstance(host, dict) and host.get("kind") == PERSON_HOST_KIND
                ]
                if FACE_KIND in requested and face_processor is not None
                else []
            )
            vehicle_hosts = (
                [
                    host
                    for host in hosts
                    if isinstance(host, dict) and host.get("kind") == VEHICLE_HOST_KIND
                ]
                if PLATE_KIND in requested and plate_processor is not None
                else []
            )
            host_jobs = [(PERSON_HOST_KIND, host) for host in face_hosts] + [
                (VEHICLE_HOST_KIND, host) for host in vehicle_hosts
            ]
            budget_deadline = time.monotonic() + HOST_DETECTION_BUDGET_S

            for host_index, (host_kind, host) in enumerate(host_jobs):
                if time.monotonic() >= budget_deadline:
                    remaining = len(host_jobs) - host_index
                    host_metadata["hosts_skipped"] = remaining
                    host_metadata["hosts_truncated"] = True
                    logger.warning(
                        "Target host detection budget exceeded camera=%s frame_time=%s remaining=%d",
                        frame.get("camera"),
                        frame_time,
                        remaining,
                    )
                    break

                if host_kind == PERSON_HOST_KIND:
                    hosted_candidates.extend(
                        self._detect_host_faces(
                            face_processor,
                            image,
                            host,
                            host_metadata["detection_errors"],
                        )
                    )
                else:
                    hosted_candidates.extend(
                        self._detect_host_plates(
                            plate_processor,
                            image,
                            frame,
                            host,
                            vehicle_hosts,
                            host_metadata["detection_errors"],
                        )
                    )

            hosted_candidates.sort(
                key=lambda item: (-item[0].score, item[0].box[1], item[0].box[0])
            )
            frames.append(
                {
                    "index": index,
                    "frame_time": frame_time,
                    "stream_type": stream_type,
                    "width": width,
                    "height": height,
                    "score": hosted_candidates[0][0].score
                    if hosted_candidates
                    else 0.0,
                    "candidates": [
                        self._candidate_payload(candidate, image, width, height, host)
                        for candidate, host in hosted_candidates
                    ],
                    **host_metadata,
                }
            )

        frames.sort(
            key=lambda frame: (
                -frame["score"],
                frame.get("frame_time") or 0.0,
            )
        )

        return {
            "success": True,
            "frames": frames,
            "unavailable_types": unavailable,
        }

    @staticmethod
    def _frame_host_metadata(frame: dict[str, Any]) -> dict[str, Any]:
        """Return additive host metadata for one candidate frame."""
        return {
            "hosts": list(frame.get("hosts") or []),
            "host_sources": dict(frame.get("host_sources") or {}),
            "host_errors": dict(frame.get("host_errors") or {}),
            "no_host_types": list(frame.get("no_host_types") or []),
            "hosts_truncated": bool(frame.get("hosts_truncated", False)),
            "hosts_skipped": 0,
            "detection_errors": {},
        }

    @staticmethod
    def _host_box(host: dict[str, Any]) -> tuple[int, int, int, int] | None:
        """Return a host box as source pixel coordinates."""
        box = host.get("box")

        if not isinstance(box, (list, tuple)) or len(box) != 4:
            return None

        try:
            x1, y1, x2, y2 = (int(value) for value in box)
        except (TypeError, ValueError):
            return None

        return (x1, y1, x2, y2)

    @staticmethod
    def _detection_inside_host(
        box: tuple[int, int, int, int],
        host_box: tuple[int, int, int, int],
    ) -> bool:
        """Return whether a detection is centered in and mostly inside a host."""
        x1, y1, x2, y2 = box
        host_x1, host_y1, host_x2, host_y2 = host_box
        area = max(0, x2 - x1) * max(0, y2 - y1)

        if area <= 0:
            return False

        center_x = (x1 + x2) / 2
        center_y = (y1 + y2) / 2

        if not (host_x1 <= center_x <= host_x2 and host_y1 <= center_y <= host_y2):
            return False

        intersection_width = max(0, min(x2, host_x2) - max(x1, host_x1))
        intersection_height = max(0, min(y2, host_y2) - max(y1, host_y1))
        return (
            intersection_width * intersection_height
        ) / area >= HOST_CONTAINMENT_RATIO

    @staticmethod
    def _map_face_detection(
        detection: DetectionResult,
        offset_x: int,
        offset_y: int,
    ) -> DetectionResult:
        """Map a face detection from host crop coordinates to the source image."""
        x1, y1, x2, y2 = detection.face
        return replace(
            detection,
            face=(x1 + offset_x, y1 + offset_y, x2 + offset_x, y2 + offset_y),
            landmarks=tuple(
                (x + offset_x, y + offset_y) for x, y in detection.landmarks
            ),
        )

    def _detect_host_faces(
        self,
        processor: FaceRealTimeProcessor,
        image: np.ndarray,
        host: dict[str, Any],
        detection_errors: dict[str, str],
    ) -> list[tuple[TargetCandidate, dict[str, Any]]]:
        """Detect faces inside one person host and keep the ones it contains."""
        host_box = self._host_box(host)

        if host_box is None:
            return []

        height, width = image.shape[:2]
        x1 = max(0, min(host_box[0], width))
        y1 = max(0, min(host_box[1], height))
        x2 = max(x1, min(host_box[2], width))
        y2 = max(y1, min(host_box[3], height))

        if x2 - x1 < 1 or y2 - y1 < 1:
            return []

        crop = image[y1:y2, x1:x2]

        if crop.size == 0:
            return []

        try:
            detections = processor.detect_faces(crop)
        except Exception:
            logger.exception(
                "Failed to detect faces for host label=%s", host.get("label")
            )
            detection_errors[FACE_KIND] = "face_detection_failed"
            return []

        mapped = [
            self._map_face_detection(detection, x1, y1) for detection in detections
        ]
        gated = [
            detection
            for detection in mapped
            if self._detection_inside_host(detection.face, (x1, y1, x2, y2))
        ]

        return [(candidate, host) for candidate in build_face_candidates(image, gated)]

    def _detect_host_plates(
        self,
        processor: LicensePlateRealTimeProcessor,
        image: np.ndarray,
        frame: dict[str, Any],
        host: dict[str, Any],
        vehicle_hosts: list[dict[str, Any]],
        detection_errors: dict[str, str],
    ) -> list[tuple[TargetCandidate, dict[str, Any]]]:
        """Detect and validate plates that belong to one vehicle host."""
        host_box = self._host_box(host)
        camera = frame.get("camera")

        if host_box is None or not isinstance(camera, str) or not camera:
            return []

        source_height, source_width = image.shape[:2]
        other_boxes = []

        for other in vehicle_hosts:
            if other is host:
                continue

            other_box = self._host_box(other) if isinstance(other, dict) else None

            if other_box is not None:
                other_boxes.append(other_box)

        try:
            result = processor._detect_plate_candidates_for_car(
                camera,
                image,
                image,
                host_box,
                other_boxes,
                (source_height, source_width),
            )
        except Exception:
            logger.exception(
                "Failed to detect plates for host label=%s", host.get("label")
            )
            detection_errors[PLATE_KIND] = "plate_detection_failed"
            return []

        if result is None:
            return []

        rejected_reason = result.get("rejected_reason")

        if rejected_reason:
            logger.debug(
                "Plate candidate rejected camera=%s host=%s reason=%s",
                camera,
                host.get("label"),
                rejected_reason,
            )
            return []

        plate_box = result.get("plate_box")

        if not isinstance(plate_box, (list, tuple)) or len(plate_box) != 4:
            return []

        try:
            x1, y1, x2, y2 = (int(value) for value in plate_box)
        except (TypeError, ValueError):
            return []

        plate_area = max(0, x2 - x1) * max(0, y2 - y1)

        if plate_area <= 0:
            return []

        detect_width = int(frame.get("detect_width") or source_width)
        detect_height = int(frame.get("detect_height") or source_height)
        detect_area = source_area_to_detect(
            plate_area,
            source_width,
            source_height,
            detect_width,
            detect_height,
        )
        min_area = self.config.cameras[camera].lpr.min_area

        if detect_area < min_area:
            logger.debug(
                "Plate candidate rejected camera=%s host=%s reason=too_small area=%.0f min_area=%d",
                camera,
                host.get("label"),
                detect_area,
                min_area,
            )
            return []

        polygon = np.array(
            [[x1, y1], [x2, y1], [x2, y2], [x1, y2]],
            dtype=np.float32,
        )
        score = float(result.get("detection_score", 0.0))
        return [
            (candidate, host)
            for candidate in build_plate_candidates(image, [polygon], [score])
        ]

    @staticmethod
    def _candidate_host(
        candidate: TargetCandidate,
        hosts: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Find the smallest matching host that contains the candidate center."""
        expected_kind = {
            FACE_KIND: PERSON_HOST_KIND,
            PLATE_KIND: VEHICLE_HOST_KIND,
        }.get(candidate.kind)

        if expected_kind is None:
            return None

        center_x = (candidate.box[0] + candidate.box[2]) / 2
        center_y = (candidate.box[1] + candidate.box[3]) / 2
        matching: list[tuple[int, dict[str, Any]]] = []

        for host in hosts:
            if not isinstance(host, dict) or host.get("kind") != expected_kind:
                continue

            box = host.get("box")

            if not isinstance(box, (list, tuple)) or len(box) != 4:
                continue

            try:
                x1, y1, x2, y2 = (int(value) for value in box)
            except (TypeError, ValueError):
                continue

            if not (x1 <= center_x <= x2 and y1 <= center_y <= y2):
                continue

            matching.append((max(0, x2 - x1) * max(0, y2 - y1), host))

        if not matching:
            return None

        return min(matching, key=lambda item: item[0])[1]

    @staticmethod
    def _candidate_payload(
        candidate: TargetCandidate,
        image: np.ndarray,
        width: int,
        height: int,
        host: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Serialize a candidate with its selection crop."""
        selection = expand_box(
            candidate.box,
            selection_padding(candidate.kind),
            width,
            height,
        )
        crop = crop_box(image, selection)
        encoded_crop = None

        if crop.size:
            ok, buffer = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if ok:
                encoded_crop = base64.b64encode(buffer.tobytes()).decode("ascii")

        payload = {
            "kind": candidate.kind,
            "box": list(candidate.box),
            "normalized_box": list(normalized_box(candidate.box, width, height)),
            "selection_box": list(selection),
            "confidence": round(candidate.confidence, 4),
            "score": candidate.score,
            "sharpness": round(sharpness_score(crop), 2),
            "exposure": round(candidate.exposure, 4),
            "crop_width": selection[2] - selection[0],
            "crop_height": selection[3] - selection[1],
            "crop": encoded_crop,
        }

        if host is not None:
            payload["host"] = dict(host)
            payload["verification"] = "host_gated"

        return payload

    def _process_requests(self) -> None:
        """Process embeddings requests"""

        def _handle_request(topic: str, data: dict[str, Any]) -> str:
            try:
                if topic == EmbeddingsRequestEnum.detect_targets.value:
                    return self._detect_targets(data)

                # First handle the embedding-specific topics when semantic search is enabled
                if self.config.semantic_search.enabled:
                    if topic == EmbeddingsRequestEnum.embed_description.value:
                        if not self._semantic_search_enabled_for_event(data.get("id")):
                            return None
                        return serialize(
                            self.embeddings.embed_description(
                                data["id"],
                                data["description"],
                                lane=EmbeddingLane.INTERACTIVE,
                            ),
                            pack=False,
                        )
                    elif topic == EmbeddingsRequestEnum.embed_thumbnail.value:
                        if not self._semantic_search_enabled_for_event(data.get("id")):
                            return None
                        thumbnail = base64.b64decode(data["thumbnail"])
                        return serialize(
                            self.embeddings.embed_thumbnail(
                                data["id"],
                                thumbnail,
                                lane=EmbeddingLane.INTERACTIVE,
                            ),
                            pack=False,
                        )
                    elif topic == EmbeddingsRequestEnum.generate_search.value:
                        return serialize(
                            self.embeddings.embed_description(
                                "",
                                data,
                                upsert=False,
                                lane=EmbeddingLane.INTERACTIVE,
                            ),
                            pack=False,
                        )
                    elif topic == EmbeddingsRequestEnum.reindex.value:
                        response = self.embeddings.start_reindex()
                        return "started" if response else "in_progress"

                processors = [self.realtime_processors, self.post_processors]
                for processor_list in processors:
                    for processor in processor_list:
                        resp = processor.handle_request(topic, data)
                        if resp is not None:
                            return resp

                logger.error(f"No processor handled the topic {topic}")
                return None
            except Exception as e:
                logger.exception(f"Unable to handle embeddings request {e}")

        self.embeddings_responder.check_for_request(_handle_request)

    def _process_updates(self) -> None:
        """Process event updates"""
        update = self.event_subscriber.check_for_update()

        if update is None:
            return

        source_type, event_type, camera, frame_name, data, frame_time = update

        logger.debug(
            f"Received update - source_type: {source_type}, camera: {camera}, data label: {data.get('label') if data else 'None'}"
        )

        if not camera or source_type != EventTypeEnum.tracked_object:
            logger.debug(
                f"Skipping update - camera: {camera}, source_type: {source_type}"
            )
            return

        if self.config.semantic_search.enabled:
            self.embeddings.update_stats()

        camera_config = self.config.cameras.get(camera)
        if camera_config is None:
            return

        # no need to process updated objects if no processors are active
        if len(self.realtime_processors) == 0 and len(self.post_processors) == 0:
            logger.debug(
                f"No processors active - realtime: {len(self.realtime_processors)}, post: {len(self.post_processors)}"
            )
            return

        # Create our own thumbnail based on the bounding box and the frame time
        yuv_frame = self.frame_manager.get(
            frame_name, camera_config.frame_shape_yuv, frame_time
        )

        if yuv_frame is None:
            logger.debug(
                "Unable to process object update because frame is unavailable."
            )
            return

        logger.debug(
            f"Processing {len(self.realtime_processors)} realtime processors for object {data.get('id')} (label: {data.get('label')})"
        )
        for processor in self.realtime_processors:
            logger.debug(f"Calling process_frame on {processor.__class__.__name__}")
            processor.process_frame(data, yuv_frame)

        for processor in self.post_processors:
            if isinstance(processor, ObjectDescriptionProcessor):
                # skip end events — _process_finalized handles them via event_end_subscriber.
                # processing them here can re-create tracked_events entries after cleanup
                # when the event_subscriber queue is backlogged behind event_end_subscriber.
                if event_type == EventStateEnum.end:
                    continue

                processor.process_data(
                    {
                        "camera": camera,
                        "data": data,
                        "state": "update",
                        "yuv_frame": yuv_frame,
                    },
                    PostProcessDataEnum.tracked_object,
                )

    def _process_finalized(self) -> None:
        """Process the end of an event."""
        self._process_pending_semantic_triggers()
        while True:
            ended = self.event_end_subscriber.check_for_update()

            if ended == None:
                break

            event_id, camera, updated_db = ended

            # expire in realtime processors
            for processor in self.realtime_processors:
                processor.expire_object(event_id, camera)

            thumbnail: bytes | None = None
            embedding_future: Future[object] | None = None

            if updated_db:
                try:
                    event: Event = Event.get(Event.id == event_id)
                except DoesNotExist:
                    for processor in self.post_processors:
                        if isinstance(processor, ObjectDescriptionProcessor):
                            processor.cleanup_event(event_id)
                    continue

                # Skip the event if not an object
                if event.data.get("type") != "object":
                    for processor in self.post_processors:
                        if isinstance(processor, ObjectDescriptionProcessor):
                            processor.cleanup_event(event_id)
                    continue

                # Extract valid thumbnail
                thumbnail = get_event_thumbnail_bytes(event)

                # Embed the thumbnail in the background worker pool
                embedding_future = self._embed_thumbnail(event_id, thumbnail, camera)

            # every post processor below reads config.cameras[camera], but
            # tracked_events still has to be released or the thumbnails held
            # for this event leak, same as the two exits above
            if camera not in self.config.cameras:
                logger.debug("Skipping post processing for removed camera %s", camera)

                for processor in self.post_processors:
                    if isinstance(processor, ObjectDescriptionProcessor):
                        processor.cleanup_event(event_id)

                continue

            # call any defined post processors
            for processor in self.post_processors:
                if isinstance(processor, LicensePlatePostProcessor):
                    recordings_available = self.recordings_available_through.get(camera)
                    if (
                        recordings_available is not None
                        and event_id in self.detected_license_plates
                        and self.config.cameras[camera].type != "lpr"
                    ):
                        processor.process_data(
                            {
                                "event_id": event_id,
                                "camera": camera,
                                "recordings_available": self.recordings_available_through[
                                    camera
                                ],
                                "obj_data": self.detected_license_plates[event_id][
                                    "obj_data"
                                ],
                            },
                            PostProcessDataEnum.recording,
                        )
                elif isinstance(processor, AudioTranscriptionPostProcessor):
                    continue
                elif isinstance(processor, SemanticTriggerProcessor):
                    if not is_semantic_search_enabled(self.config, camera):
                        continue
                    semantic_payload = {
                        "event_id": event_id,
                        "camera": camera,
                        "type": "image",
                    }
                    if embedding_future is not None and not embedding_future.done():
                        pending = getattr(self, "_pending_semantic_triggers", None)
                        if pending is None:
                            pending = []
                            self._pending_semantic_triggers = pending
                        pending.append(
                            (
                                embedding_future,
                                processor,
                                semantic_payload,
                            )
                        )
                    else:
                        processor.process_data(
                            semantic_payload, PostProcessDataEnum.tracked_object
                        )
                elif isinstance(processor, ObjectDescriptionProcessor):
                    if not updated_db:
                        # Still need to cleanup tracked events even if not processing
                        processor.cleanup_event(event_id)
                        continue

                    processor.process_data(
                        {
                            "event": event,
                            "camera": camera,
                            "state": "finalize",
                            "thumbnail": thumbnail,
                        },
                        PostProcessDataEnum.tracked_object,
                    )
                else:
                    processor.process_data(
                        {"event_id": event_id, "camera": camera},
                        PostProcessDataEnum.tracked_object,
                    )

    def _expire_dedicated_lpr(self) -> None:
        """Remove plates not seen for longer than expiration timeout for dedicated lpr cameras."""
        now = datetime.datetime.now().timestamp()

        to_remove = []

        for id, data in self.detected_license_plates.items():
            camera_config = self.config.cameras.get(data["camera"])

            if camera_config is None:
                # camera was removed, drop the entry rather than expiring it
                to_remove.append(id)
                continue

            last_seen = data.get("last_seen", 0)
            if not last_seen:
                continue

            if now - last_seen > camera_config.lpr.expire_time:
                to_remove.append(id)
        for id in to_remove:
            self.event_metadata_publisher.publish(
                (id, now),
                EventMetadataTypeEnum.manual_event_end.value,
            )
            self.detected_license_plates.pop(id)

    def _process_recordings_updates(self) -> None:
        """Process recordings updates."""
        while True:
            update = self.recordings_subscriber.check_for_update()

            if not update:
                break

            (raw_topic, payload) = update

            if not raw_topic or not payload:
                break

            topic = str(raw_topic)

            if topic.endswith(RecordingsDataTypeEnum.saved.value):
                camera, _stream_type, recordings_available_through_timestamp, _ = (
                    payload
                )

                self.recordings_available_through[camera] = (
                    recordings_available_through_timestamp
                )

                logger.debug(
                    f"{camera} now has recordings available through {recordings_available_through_timestamp}"
                )

    def _process_review_updates(self) -> None:
        """Process review updates."""
        while True:
            review_updates = self.review_subscriber.check_for_update()

            if review_updates == None:
                break

            for processor in self.post_processors:
                if isinstance(processor, ReviewDescriptionProcessor):
                    processor.process_data(review_updates, PostProcessDataEnum.review)

    def _publish_runtime_devices(self) -> None:
        """Push each enrichment's loaded device to the shared metrics dict.

        Runs every loop iteration, so only changed entries cross the manager
        boundary.
        """
        for enrichment, device in fold_runtime_devices(
            snapshot_loaded_devices()
        ).items():
            if self._published_devices.get(enrichment) != device:
                self.metrics.runtime_devices[enrichment] = device
                self._published_devices[enrichment] = device

    def _process_event_metadata(self):
        # Check for regenerate description requests
        (topic, payload) = self.event_metadata_subscriber.check_for_update()

        if topic is None:
            return

        event_id, source, force = payload

        if event_id:
            for processor in self.post_processors:
                if isinstance(processor, ObjectDescriptionProcessor):
                    processor.handle_request(
                        "regenerate_description",
                        {
                            "event_id": event_id,
                            "source": RegenerateDescriptionEnum(source),
                            "force": force,
                        },
                    )

    def _process_frame_updates(self) -> None:
        """Process event updates"""
        (topic, data) = self.detection_subscriber.check_for_update()

        if topic is None:
            return

        camera, frame_name, frame_time, _, motion_boxes, _ = data

        if not camera or camera not in self.config.cameras:
            return

        camera_config = self.config.cameras.get(camera)
        if camera_config is None:
            return

        dedicated_lpr_enabled = (
            camera_config.type == CameraTypeEnum.lpr
            and "license_plate" not in camera_config.objects.track
        )

        has_enabled_custom = any(
            c.enabled for c in self.config.classification.custom.values()
        )

        if not dedicated_lpr_enabled and not has_enabled_custom:
            # no active features that use this data
            return

        yuv_frame = self.frame_manager.get(
            frame_name, camera_config.frame_shape_yuv, frame_time
        )

        if yuv_frame is None:
            logger.debug(
                "Unable to process dedicated LPR update because frame is unavailable."
            )
            return

        for processor in self.realtime_processors:
            if (
                dedicated_lpr_enabled
                and len(motion_boxes) > 0
                and isinstance(processor, LicensePlateRealTimeProcessor)
            ):
                processor.process_frame(camera, yuv_frame, True)

            if isinstance(processor, CustomStateClassificationProcessor):
                processor.process_frame(
                    {"camera": camera, "motion": motion_boxes}, yuv_frame
                )

    def _process_deferred_results(self) -> None:
        """Drain results from deferred processors and perform IPC side-effects."""
        for processor in self.realtime_processors:
            results = processor.drain_results()

            for result in results:
                if result.get("type") != "classification":
                    continue

                if result["processor"] == "state":
                    self.requestor.send_data(
                        f"{result['camera']}/classification/{result['model_name']}",
                        result["state"],
                    )

                    # the first state verified after startup is not a change
                    if result["previous_state"] is not None:
                        self.detection_publisher.publish(
                            (
                                result["camera"],
                                {
                                    "model": result["model_name"],
                                    "from": result["previous_state"],
                                    "to": result["state"],
                                    "timestamp": result["timestamp"],
                                },
                            ),
                            DetectionTypeEnum.classification_state.value,
                        )
                elif result["processor"] == "object":
                    object_id = result["object_id"]
                    camera = result["camera"]
                    timestamp = result["timestamp"]
                    model_name = result["model_name"]
                    label = result["label"]
                    score = result["score"]
                    classification_type = result["classification_type"]

                    if classification_type == ObjectClassificationType.sub_label:
                        self.event_metadata_publisher.publish(
                            (object_id, label, score),
                            EventMetadataTypeEnum.sub_label,
                        )
                        self.requestor.send_data(
                            "tracked_object_update",
                            json.dumps(
                                {
                                    "type": TrackedObjectUpdateTypesEnum.classification,
                                    "id": object_id,
                                    "camera": camera,
                                    "timestamp": timestamp,
                                    "model": model_name,
                                    "sub_label": label,
                                    "score": score,
                                }
                            ),
                        )
                    elif classification_type == ObjectClassificationType.attribute:
                        self.event_metadata_publisher.publish(
                            (object_id, model_name, label, score),
                            EventMetadataTypeEnum.attribute.value,
                        )
                        self.requestor.send_data(
                            "tracked_object_update",
                            json.dumps(
                                {
                                    "type": TrackedObjectUpdateTypesEnum.classification,
                                    "id": object_id,
                                    "camera": camera,
                                    "timestamp": timestamp,
                                    "model": model_name,
                                    "attribute": label,
                                    "score": score,
                                }
                            ),
                        )

    def _semantic_search_enabled_for_event(self, event_id: Any) -> bool:
        """Resolve effective semantic search scope for an event id."""
        try:
            event = Event.get(Event.id == event_id)
        except Exception:
            return is_semantic_search_enabled(self.config)
        return is_semantic_search_enabled(self.config, event.camera)

    def _embed_thumbnail(
        self,
        event_id: str,
        thumbnail: bytes,
        camera: str | None = None,
    ) -> Future[object] | None:
        """Submit thumbnail embedding for an event."""
        if not is_semantic_search_enabled(self.config, camera):
            return None

        try:
            submitter = getattr(self.embeddings, "submit_embed_thumbnail", None)
            if callable(submitter):
                result = submitter(event_id, thumbnail)
                if isinstance(result, Future):
                    return result
                return None
            self.embeddings.embed_thumbnail(event_id, thumbnail)
        except (ValueError, EmbeddingPoolError):
            logger.warning(f"Failed to embed thumbnail for event {event_id}")
        return None

    def _process_pending_semantic_triggers(self) -> None:
        """Process deferred semantic trigger work after embeddings finish."""
        pending = getattr(self, "_pending_semantic_triggers", None)
        if not pending:
            return
        remaining: list[
            tuple[Future[object], SemanticTriggerProcessor, dict[str, Any]]
        ] = []
        for future, processor, payload in pending:
            if not future.done():
                remaining.append((future, processor, payload))
                continue
            try:
                future.result()
            except Exception as err:
                logger.warning(
                    "Deferred semantic trigger embedding failed for event %s: %s",
                    payload.get("event_id"),
                    err,
                )
                continue
            if payload.get("camera") not in self.config.cameras:
                continue
            camera = payload.get("camera")
            if not isinstance(camera, str) or not is_semantic_search_enabled(
                self.config, camera
            ):
                continue
            try:
                processor.process_data(payload, PostProcessDataEnum.tracked_object)
            except Exception:
                logger.exception(
                    "Unable to process deferred semantic trigger for event %s",
                    payload.get("event_id"),
                )
        self._pending_semantic_triggers = remaining
