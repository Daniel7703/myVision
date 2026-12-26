"""Post processor for object descriptions using GenAI."""

import datetime
import logging
import os
import threading
import time
from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np
from peewee import DoesNotExist

from myVision.comms.inter_process import InterProcessRequestor
from myVision.config import CameraConfig, FrigateConfig
from myVision.const import CLIPS_DIR, UPDATE_EVENT_DESCRIPTION
from myVision.data_processing.post.semantic_trigger import SemanticTriggerProcessor
from myVision.data_processing.post.task_executor import BoundedDescriptionExecutor
from myVision.data_processing.types import PostProcessDataEnum
from myVision.frame_privacy.adapters import (
    transform_encoded_for_model,
    transform_frame_for_model,
)
from myVision.genai.manager import GenAIClientManager
from myVision.models import Event
from myVision.scale.config_policy import is_semantic_search_enabled
from myVision.types import TrackedObjectUpdateTypesEnum
from myVision.util.builtin import EventsPerSecond, InferenceSpeed
from myVision.util.file import get_event_thumbnail_bytes, load_event_snapshot_image
from myVision.util.image import create_thumbnail, ensure_jpeg_bytes

if TYPE_CHECKING:
    from myVision.embeddings.embeddings import Embeddings

from ..post.api import PostProcessorApi
from ..types import DataProcessorMetrics

logger = logging.getLogger(__name__)

MAX_THUMBNAILS = 10
OBJECT_DESCRIPTION_THUMBNAIL_HEIGHT = 256
OBJECT_DESCRIPTION_THUMBNAIL_QUALITY = 80
OBJECT_DESCRIPTION_WORKERS = 2
OBJECT_DESCRIPTION_PENDING_LIMIT = 32
OBJECT_DESCRIPTION_BREAKER_FAILURES = 3
OBJECT_DESCRIPTION_BREAKER_OPEN_SECONDS = 120.0


class ObjectDescriptionProcessor(PostProcessorApi):
    def __init__(
        self,
        config: FrigateConfig,
        embeddings: "Embeddings",
        requestor: InterProcessRequestor,
        metrics: DataProcessorMetrics,
        genai_manager: GenAIClientManager,
        semantic_trigger_processor: SemanticTriggerProcessor | None,
    ):
        super().__init__(config, metrics, None)
        self.config = config
        self.embeddings = embeddings
        self.requestor = requestor
        self.metrics = metrics
        self.genai_manager = genai_manager
        self.semantic_trigger_processor = semantic_trigger_processor
        self.tracked_events: dict[str, list[bytes]] = {}
        self.early_request_sent: dict[str, bool] = {}
        self.object_desc_speed = InferenceSpeed(self.metrics.object_desc_speed)
        self.object_desc_dps = EventsPerSecond()
        self.object_desc_dps.start()
        self._description_executor = BoundedDescriptionExecutor(
            "object_description",
            max_workers=OBJECT_DESCRIPTION_WORKERS,
            max_pending=OBJECT_DESCRIPTION_PENDING_LIMIT,
        )
        self._description_shutdown = False
        self._breaker_lock = threading.Lock()
        self._consecutive_failures = 0
        self._breaker_open_until = 0.0
        self._breaker_half_open = False

    def __handle_frame_update(
        self, camera: str, data: dict, yuv_frame: np.ndarray
    ) -> None:
        """Handle an update to a frame for an object."""
        camera_config = self.config.cameras[camera]

        if not camera_config.objects.genai.enabled:
            return

        # no need to save our own thumbnails if the object has become stationary
        if not data["stationary"]:
            if data["id"] not in self.tracked_events:
                self.tracked_events[data["id"]] = []

            thumbnail = create_thumbnail(
                yuv_frame,
                data["box"],
                height=OBJECT_DESCRIPTION_THUMBNAIL_HEIGHT,
                quality=OBJECT_DESCRIPTION_THUMBNAIL_QUALITY,
            )

            if thumbnail is None:
                return

            # Limit the number of thumbnails saved
            if len(self.tracked_events[data["id"]]) >= MAX_THUMBNAILS:
                # Always keep the first thumbnail for the event
                self.tracked_events[data["id"]].pop(1)

            self.tracked_events[data["id"]].append(thumbnail)

        # check if we're configured to send an early request after a minimum number of updates received
        if camera_config.objects.genai.send_triggers.after_significant_updates:
            if (
                len(self.tracked_events.get(data["id"], []))
                >= camera_config.objects.genai.send_triggers.after_significant_updates
                and data["id"] not in self.early_request_sent
            ):
                if data["has_clip"] and data["has_snapshot"]:
                    try:
                        event: Event = Event.get(Event.id == data["id"])
                    except DoesNotExist:
                        logger.error(f"Event {data['id']} not found")
                        return

                    if (
                        not camera_config.objects.genai.objects
                        or event.label in camera_config.objects.genai.objects
                    ) and (
                        not camera_config.objects.genai.required_zones
                        or set(data["entered_zones"])
                        & set(camera_config.objects.genai.required_zones)
                    ):
                        logger.debug(f"{camera} sending early request to GenAI")

                        self.early_request_sent[data["id"]] = True

                        if camera_config.objects.genai.debug_save_thumbnails:
                            self._save_debug_thumbnails(data["id"])

                        # Snapshot immutable bytes without copying the images
                        thumbnails_snapshot = tuple(self.tracked_events[data["id"]])
                        self._submit_description(event, thumbnails_snapshot)

    def __handle_frame_finalize(
        self, camera: str, event: Event, thumbnail: bytes
    ) -> None:
        """Handle the finalization of a frame."""
        camera_config = self.config.cameras[camera]

        if (
            camera_config.objects.genai.enabled
            and camera_config.objects.genai.send_triggers.tracked_object_end
            and (
                not camera_config.objects.genai.objects
                or event.label in camera_config.objects.genai.objects
            )
            and (
                not camera_config.objects.genai.required_zones
                or set(event.zones) & set(camera_config.objects.genai.required_zones)
            )
        ):
            self._process_genai_description(event, camera_config, thumbnail)
        else:
            self.cleanup_event(str(event.id))

    def __regenerate_description(self, event_id: str, source: str, force: bool) -> None:
        """Regenerate the description for an event."""
        try:
            event: Event = Event.get(Event.id == event_id)
        except DoesNotExist:
            logger.error(f"Event {event_id} not found for description regeneration")
            return

        camera_config = self.config.cameras.get(str(event.camera))

        if camera_config is None:
            logger.error("Camera %s no longer exists", event.camera)
            return

        if not camera_config.objects.genai.enabled and not force:
            logger.error(f"GenAI not enabled for camera {event.camera}")
            return

        thumbnail = get_event_thumbnail_bytes(event)

        if thumbnail is None:
            logger.error("No thumbnail available for %s", event.id)
            return

        # ensure we have a jpeg to pass to the model
        thumbnail = ensure_jpeg_bytes(thumbnail)

        logger.debug(
            f"Trying {source} regeneration for {event}, has_snapshot: {event.has_snapshot}"
        )

        snapshot_image: bytes | None = None
        if event.has_snapshot and source == "snapshot":
            snapshot_image = self._read_and_crop_snapshot(event)
            if not snapshot_image:
                return

        embed_image: tuple[bytes, ...]
        if snapshot_image is not None:
            embed_image = (snapshot_image,)
        elif len(self.tracked_events.get(event_id, [])) > 0:
            embed_image = tuple(self.tracked_events[event_id])
        else:
            embed_image = (thumbnail,)

        self._submit_description(event, embed_image)

    def process_data(self, frame_data: dict, data_type: PostProcessDataEnum) -> None:
        """Process a frame update."""
        self.metrics.object_desc_dps.value = self.object_desc_dps.eps()

        if data_type != PostProcessDataEnum.tracked_object:
            return

        if self.genai_manager.description_client is None:
            return

        state: str | None = frame_data.get("state", None)

        if state is not None:
            logger.debug(f"Processing {state} for {frame_data['camera']}")

        if state == "update":
            self.__handle_frame_update(
                frame_data["camera"], frame_data["data"], frame_data["yuv_frame"]
            )
        elif state == "finalize":
            self.__handle_frame_finalize(
                frame_data["camera"], frame_data["event"], frame_data["thumbnail"]
            )

    def handle_request(self, topic: str, data: dict[str, Any]) -> str | None:
        """Handle a request."""
        if topic == "regenerate_description":
            self.__regenerate_description(
                data["event_id"], data["source"], data["force"]
            )
        return None

    def cleanup_event(self, event_id: str) -> None:
        """Clean up tracked event data to prevent memory leaks.

        This should be called when an event ends, regardless of whether
        genai processing is triggered.
        """
        if event_id in self.tracked_events:
            del self.tracked_events[event_id]
        if event_id in self.early_request_sent:
            del self.early_request_sent[event_id]

    def _model_images(self, camera: str, images: Sequence[bytes]) -> list[bytes]:
        """Return only the images a vision model may see.

        An image that could not be transformed is dropped instead of being
        sent, so untransformed pixels never leave this system.

        Args:
            camera: Camera the images belong to
            images: The encoded images

        Returns:
            The images that may be sent to the model
        """
        camera_config = self.config.cameras.get(camera)

        if camera_config is None:
            logger.warning(
                "Not sending images of unknown camera %s to the model", camera
            )
            return []

        kept: list[bytes] = []

        for image in images:
            model_image = transform_encoded_for_model(
                camera_config, "object_description", image
            )

            if model_image is None:
                logger.warning(
                    "Not sending an image of %s because it could not be transformed",
                    camera,
                )
                continue

            kept.append(model_image)

        return kept

    def _read_and_crop_snapshot(self, event: Event) -> bytes | None:
        """Read, decode, and crop the snapshot image."""

        try:
            img, _ = load_event_snapshot_image(event)
            if img is None:
                logger.error(f"Cannot load snapshot for {event.id}, file not found")
                return None

            camera_config = self.config.cameras.get(str(event.camera))

            if camera_config is None:
                logger.error("Camera %s no longer exists", event.camera)
                return None

            model_frame = transform_frame_for_model(
                camera_config, "object_description", img
            )

            if model_frame is None:
                logger.warning(
                    "Not sending the snapshot of event %s because it could not be "
                    "transformed",
                    event.id,
                )
                return None

            # Crop snapshot based on region
            # provide full image if region doesn't exist (manual events)
            height, width = model_frame.shape[:2]
            x1_rel, y1_rel, width_rel, height_rel = event.data.get(
                "region", [0, 0, 1, 1]
            )
            x1, y1 = int(x1_rel * width), int(y1_rel * height)

            cropped_image = model_frame[
                y1 : y1 + int(height_rel * height),
                x1 : x1 + int(width_rel * width),
            ]

            _, buffer = cv2.imencode(".jpg", cropped_image)

            return buffer.tobytes()
        except Exception:
            return None

    def _process_genai_description(
        self, event: Event, camera_config: CameraConfig, thumbnail: bytes
    ) -> None:
        event_id = str(event.id)

        snapshot_image: bytes | None = None
        if event.has_snapshot and camera_config.objects.genai.use_snapshot:
            snapshot_image = self._read_and_crop_snapshot(event)

            if not snapshot_image:
                self.cleanup_event(event_id)
                return

        num_thumbnails = len(self.tracked_events.get(event_id, []))

        # ensure we have a jpeg to pass to the model
        thumbnail = ensure_jpeg_bytes(thumbnail)

        embed_image: tuple[bytes, ...]
        if snapshot_image is not None:
            embed_image = (snapshot_image,)
        elif num_thumbnails > 0:
            embed_image = tuple(self.tracked_events[event_id])
        else:
            embed_image = (thumbnail,)

        if camera_config.objects.genai.debug_save_thumbnails and num_thumbnails > 0:
            self._save_debug_thumbnails(event_id)

        self._submit_description(event, embed_image)

        # Clean up tracked events and early request state
        self.cleanup_event(event_id)

    def _save_debug_thumbnails(self, event_id: str) -> None:
        """Write the tracked thumbnails for an event to the genai-requests dir."""
        tracked = self.tracked_events.get(event_id, [])
        logger.debug(f"Saving {len(tracked)} thumbnails for event {event_id}")

        Path(os.path.join(CLIPS_DIR, f"genai-requests/{event_id}")).mkdir(
            parents=True, exist_ok=True
        )

        for idx, jpg_bytes in enumerate(tracked, 1):
            if not jpg_bytes:
                logger.warning(f"Unable to save thumbnail {idx} for {event_id}.")
                continue

            with open(
                os.path.join(
                    CLIPS_DIR,
                    f"genai-requests/{event_id}/{idx}.jpg",
                ),
                "wb",
            ) as j:
                j.write(jpg_bytes)

    def _submit_description(self, event: Event, thumbnails: Sequence[bytes]) -> bool:
        """Submit a bounded object description unless the breaker is open."""
        images = tuple(self._model_images(str(event.camera), thumbnails))

        if not images:
            logger.warning(
                "Not describing event %s because no image could be transformed",
                event.id,
            )
            return False

        if not self._breaker_allows_enqueue():
            logger.debug(
                "Skipping object description for %s: breaker is open", event.id
            )
            return False

        return self._description_executor.submit(
            str(event.id),
            partial(self._genai_embed_description, event, images),
        )

    def _breaker_allows_enqueue(self) -> bool:
        """Return whether new object description work may be queued."""
        with self._breaker_lock:
            return (
                not self._breaker_half_open
                and self._breaker_open_until <= time.monotonic()
            )

    def _breaker_allows_attempt(self) -> bool:
        """Allow one half-open probe after the cooldown expires."""
        now = time.monotonic()

        with self._breaker_lock:
            if self._breaker_open_until == 0.0:
                return True

            if now < self._breaker_open_until:
                return False

            if self._breaker_half_open:
                return False

            self._breaker_half_open = True
            logger.info("Object description breaker half-open; allowing one probe")
            return True

    def _record_model_failure(self) -> None:
        """Record a model failure and open or reopen the breaker if needed."""
        now = time.monotonic()

        with self._breaker_lock:
            self._consecutive_failures += 1

            if self._breaker_half_open:
                self._breaker_half_open = False
                self._breaker_open_until = now + OBJECT_DESCRIPTION_BREAKER_OPEN_SECONDS
                logger.warning(
                    "Object description breaker reopened after a failed probe"
                )
                return

            if self._breaker_open_until > now:
                # Do not extend an open cooldown for stale in-flight failures.
                return

            if self._consecutive_failures >= OBJECT_DESCRIPTION_BREAKER_FAILURES:
                self._breaker_open_until = now + OBJECT_DESCRIPTION_BREAKER_OPEN_SECONDS
                logger.warning(
                    "Object description breaker opened after %d consecutive failures",
                    self._consecutive_failures,
                )

    def _record_model_success(self) -> None:
        """Close the breaker after a successful model response."""
        with self._breaker_lock:
            was_open = self._breaker_open_until > 0.0 or self._breaker_half_open
            self._consecutive_failures = 0
            self._breaker_open_until = 0.0
            self._breaker_half_open = False

        if was_open:
            logger.info("Object description breaker closed after a successful request")

    def _genai_embed_description(
        self, event: Event, thumbnails: Sequence[bytes]
    ) -> None:
        """Embed the description for an event."""
        start = datetime.datetime.now().timestamp()
        camera_config = self.config.cameras[str(event.camera)]
        client = self.genai_manager.description_client

        if client is None:
            return

        if not self._breaker_allows_attempt():
            logger.debug(
                "Skipping object description for %s: breaker is open", event.id
            )
            return

        try:
            description = client.generate_object_description(
                camera_config, list(thumbnails), event
            )
        except Exception:
            self._record_model_failure()
            raise

        if not description:
            self._record_model_failure()
            logger.debug("Failed to generate description for %s", event.id)
            return

        self._record_model_success()

        # fire and forget description update
        self.requestor.send_data(
            UPDATE_EVENT_DESCRIPTION,
            {
                "type": TrackedObjectUpdateTypesEnum.description,
                "id": event.id,
                "description": description,
                "camera": event.camera,
            },
        )

        # Embed the description
        if is_semantic_search_enabled(self.config, event.camera):
            self.embeddings.embed_description(str(event.id), description)

            # Check semantic trigger for this description
            if self.semantic_trigger_processor is not None:
                self.semantic_trigger_processor.process_data(
                    {"event_id": event.id, "camera": event.camera, "type": "text"},
                    PostProcessDataEnum.tracked_object,
                )

        # Update inference timing metrics
        self.object_desc_speed.update(datetime.datetime.now().timestamp() - start)
        self.object_desc_dps.update()

        logger.debug(
            "Generated description for %s (%d images): %s",
            event.id,
            len(thumbnails),
            description,
        )

    def stats(self) -> dict[str, Any]:
        """Return bounded executor and breaker state for observability."""
        executor_stats = self._description_executor.stats()

        with self._breaker_lock:
            now = time.monotonic()
            if self._breaker_half_open:
                breaker_state = "half_open"
            elif self._breaker_open_until > now:
                breaker_state = "open"
            else:
                breaker_state = "closed"

            breaker_stats = {
                "state": breaker_state,
                "consecutive_failures": self._consecutive_failures,
                "open_remaining_seconds": round(
                    max(0.0, self._breaker_open_until - now), 3
                ),
            }

        return {"executor": executor_stats, "breaker": breaker_stats}

    def shutdown(self) -> None:
        """Stop accepting description work and release the executor."""
        if self._description_shutdown:
            return

        executor = getattr(self, "_description_executor", None)
        if executor is not None:
            executor.shutdown()

        self._description_shutdown = True
