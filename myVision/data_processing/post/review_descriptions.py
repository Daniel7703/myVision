"""Post processor for review items to get descriptions."""

import copy
import datetime
import logging
import math
import os
import shutil
import threading
import time
from concurrent.futures import CancelledError
from concurrent.futures import TimeoutError as FutureTimeoutError
from functools import partial
from pathlib import Path
from typing import Any, cast

import cv2
from cv2.typing import MatLike
from peewee import DoesNotExist
from playhouse.shortcuts import model_to_dict
from titlecase import titlecase

from myVision.activity_contexts import ACTIVITY_CONTEXTS, resolve_activity_context
from myVision.comms.embeddings_updater import EmbeddingsRequestEnum
from myVision.comms.inter_process import InterProcessRequestor
from myVision.comms.review_updater import FastTriageDataPublisher
from myVision.config import FrigateConfig
from myVision.config.camera import CameraConfig
from myVision.config.camera.review import (
    GenAIReviewConfig,
    ImageSourceEnum,
    ReviewFrameModeEnum,
)
from myVision.const import (
    ATTRIBUTE_LABEL_DISPLAY_MAP,
    CACHE_DIR,
    CLIPS_DIR,
    STREAM_TYPE_MAIN,
    UPDATE_REVIEW_DESCRIPTION,
    UPDATE_REVIEW_FAST_TRIAGE,
)
from myVision.data_processing.post.task_executor import (
    BoundedDescriptionExecutor,
    DaemonTaskExecutor,
)
from myVision.data_processing.types import PostProcessDataEnum
from myVision.frame_privacy.adapters import (
    transform_encoded_for_model,
    transform_frame_for_model,
)
from myVision.genai import GenAIClient
from myVision.genai.manager import GenAIClientManager
from myVision.models import Event, Recordings, ReviewSegment
from myVision.output.preview import is_camera_preview_frame
from myVision.util.builtin import EventsPerSecond, InferenceSpeed
from myVision.util.image import get_image_from_recording
from myVision.util.recording_coverage import recording_overlap

from ..post.api import PostProcessorApi
from ..types import DataProcessorMetrics
from .fast_triage import (
    FAST_TRIAGE_FRAME_POLL,
    FAST_TRIAGE_FRAME_WAIT,
    FAST_TRIAGE_MAX_FRAMES,
    FAST_TRIAGE_MIN_FRAMES,
    list_recent_preview_frames,
    should_start_fast_triage,
)
from .review_annotations import build_frame_captions, describe_classification_change

logger = logging.getLogger(__name__)

RECORDING_BUFFER_EXTENSION_PERCENT = 0.10
MIN_RECORDING_DURATION = 10
MAX_IMAGE_TOKENS = 24000
MAX_FRAMES_PER_SECOND = 1
MAX_ANNOTATED_FRAMES = 28
DESCRIPTION_MAX_IMAGE_HEIGHT = 320
DESCRIPTION_JPEG_QUALITY = 85


def _limit_image_height(
    image: MatLike, max_height: int = DESCRIPTION_MAX_IMAGE_HEIGHT
) -> MatLike:
    """Downscale an image when it exceeds the description height bound."""
    height, width = image.shape[:2]

    if height <= max_height:
        return image

    scale = max_height / height
    return cv2.resize(
        image,
        (max(1, int(width * scale)), max_height),
        interpolation=cv2.INTER_AREA,
    )


class ReviewDescriptionProcessor(PostProcessorApi):
    def __init__(
        self,
        config: FrigateConfig,
        requestor: InterProcessRequestor,
        metrics: DataProcessorMetrics,
        genai_manager: GenAIClientManager,
    ):
        super().__init__(config, metrics, None)
        self.requestor = requestor
        self.metrics = metrics
        self.genai_manager = genai_manager
        self.review_desc_speed = InferenceSpeed(self.metrics.review_desc_speed)
        self.review_desc_dps = EventsPerSecond()
        self.review_desc_dps.start()
        self.fast_triage_speed = InferenceSpeed(self.metrics.fast_triage_speed)
        self.fast_triage_dps = EventsPerSecond()
        self.fast_triage_dps.start()

        # one review's ffmpeg extraction at a time, as on the maintainer loop
        self._frame_extraction_lock = threading.Lock()

        # early behavior triage state
        self._fast_triage_lock = threading.Lock()
        self._fast_triage_inflight: dict[str, tuple[str, int]] = {}
        self._fast_triage_attempts: dict[str, int] = {}
        self._fast_triage_scheduled: dict[str, threading.Timer] = {}
        self._fast_triage_review_data: dict[str, dict[str, Any]] = {}
        self._fast_triage_stopped: set[str] = set()
        self._fast_triage_last_start: dict[str, float] = {}
        self._fast_triage_tokens: dict[str, int] = {}
        self._fast_triage_sequence = 0
        self._fast_triage_shutdown = False
        self._fast_triage_executor = DaemonTaskExecutor("fast_triage", max_workers=2)
        self.fast_triage_publisher = FastTriageDataPublisher()
        self._description_executor = BoundedDescriptionExecutor(
            "review_description",
            max_workers=1,
            max_pending=8,
        )
        self._description_shutdown = False

    def calculate_frame_count(
        self,
        camera: str,
        duration: float,
        image_source: ImageSourceEnum = ImageSourceEnum.preview,
        height: int = DESCRIPTION_MAX_IMAGE_HEIGHT,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> int:
        """Calculate optimal number of frames based on event duration, context size,
        image source, and resolution.

        Per-image token cost is asked of the GenAI provider so providers that know
        their model's true cost (e.g. llama.cpp can probe the loaded mmproj) can
        diverge from the default ~1-token-per-1250-pixels heuristic. The frame
        budget is bounded by:
          - remaining context window after prompt + response reservations
          - a fixed MAX_IMAGE_TOKENS ceiling
          - MAX_FRAMES_PER_SECOND x duration, to avoid drowning short events in
            near-duplicate frames where the model latches onto the redundant middle
            and skips the start/end action
          - MAX_ANNOTATED_FRAMES in annotated mode, where the tracking notes
            already carry the sequence
        """
        client = self.genai_manager.description_client

        if client is None:
            return 3

        context_size = client.get_context_size()
        camera_config = self.config.cameras[camera]

        detect_width = camera_config.detect.width
        detect_height = camera_config.detect.height

        if not detect_width or not detect_height:
            aspect_ratio = 16 / 9
        else:
            aspect_ratio = detect_width / detect_height

        if image_source == ImageSourceEnum.recordings:
            if aspect_ratio >= 1:
                # Landscape or square: constrain height
                width = int(height * aspect_ratio)
            else:
                # Portrait: constrain width
                width = height
                height = int(width / aspect_ratio)
        else:
            if aspect_ratio >= 1:
                # Landscape or square: constrain height
                target_height = 180
                width = int(target_height * aspect_ratio)
                height = target_height
            else:
                # Portrait: constrain width
                target_width = 180
                width = target_width
                height = int(target_width / aspect_ratio)

        tokens_per_image = client.estimate_image_tokens(width, height)
        prompt_tokens = 3800
        response_tokens = 300
        context_budget = context_size - prompt_tokens - response_tokens
        image_token_budget = min(context_budget, MAX_IMAGE_TOKENS)
        max_frames_by_tokens = int(image_token_budget / tokens_per_image)
        max_frames_by_duration = int(duration * MAX_FRAMES_PER_SECOND)
        max_frames = min(max_frames_by_tokens, max_frames_by_duration)

        if frame_mode == ReviewFrameModeEnum.annotated_frames:
            max_frames = min(max_frames, MAX_ANNOTATED_FRAMES)

        return max(max_frames, 3)

    def process_data(
        self, data: dict[str, Any], data_type: PostProcessDataEnum
    ) -> None:
        self.metrics.review_desc_dps.value = self.review_desc_dps.eps()

        if data_type != PostProcessDataEnum.review:
            return

        camera = data["after"]["camera"]
        camera_config = self.config.cameras.get(camera)

        if camera_config is None:
            return

        self._maybe_start_fast_triage(data, camera_config)

        if self.genai_manager.description_client is None:
            return

        if not camera_config.review.genai.enabled:
            return

        id = data["after"]["id"]

        if data["type"] == "new" or data["type"] == "update":
            return
        else:
            final_data = data["after"]

            if (
                final_data["severity"] == "alert"
                and not camera_config.review.genai.alerts
            ):
                return
            elif (
                final_data["severity"] == "detection"
                and not camera_config.review.genai.detections
            ):
                return

            self._description_executor.submit(
                str(id),
                partial(
                    self._describe_finished_review,
                    camera_config,
                    final_data,
                    camera_config.review.genai.image_source,
                ),
            )

    def _maybe_start_fast_triage(
        self, data: dict[str, Any], camera_config: CameraConfig
    ) -> None:
        """Observe review updates and schedule fast triage attempts."""
        if self._fast_triage_is_shutdown():
            return

        fast_config = camera_config.review.genai.fast_triage
        review_data = data.get("after") or {}
        review_id = review_data.get("id")

        if not review_id:
            return

        if data.get("type") == "end":
            self._stop_fast_triage(review_id)
            return

        if not fast_config.enabled:
            with self._fast_triage_lock:
                has_state = (
                    review_id in self._fast_triage_attempts
                    or review_id in self._fast_triage_scheduled
                )

            if has_state:
                self._stop_fast_triage(review_id)

            return

        if data.get("type") not in ("new", "update"):
            return

        camera = review_data.get("camera")

        if not camera:
            return

        with self._fast_triage_lock:
            if review_id not in self._fast_triage_stopped:
                self._fast_triage_review_data[review_id] = review_data

            attempts = self._fast_triage_attempts.get(review_id, 0)

            if (
                review_id in self._fast_triage_stopped
                or attempts >= fast_config.max_attempts
                or review_id in self._fast_triage_scheduled
            ):
                return

        if not should_start_fast_triage(
            review_data.get("data") or {}, fast_config.required_zones
        ):
            return

        with self._fast_triage_lock:
            if (
                review_id in self._fast_triage_stopped
                or review_id in self._fast_triage_scheduled
            ):
                return

            if camera in self._fast_triage_inflight:
                if self._fast_triage_inflight[camera][0] == review_id:
                    return

                self._schedule_fast_triage_locked(review_id, FAST_TRIAGE_FRAME_POLL)
                return

            last_start = self._fast_triage_last_start.get(camera)

            if last_start is not None:
                delay = fast_config.interval - (time.monotonic() - last_start)

                if delay > 0:
                    self._schedule_fast_triage_locked(review_id, delay)
                    return

            self._start_fast_triage_attempt_locked(
                review_id, camera_config, review_data, time.monotonic()
            )

    def _start_fast_triage_attempt_locked(
        self,
        review_id: str,
        camera_config: CameraConfig,
        review_data: dict[str, Any],
        started: float,
    ) -> None:
        """Start one fast triage attempt. Caller must hold the state lock."""
        if self._fast_triage_shutdown:
            return

        camera = review_data["camera"]
        self._fast_triage_attempts[review_id] = (
            self._fast_triage_attempts.get(review_id, 0) + 1
        )
        self._fast_triage_last_start[camera] = started
        self._fast_triage_sequence += 1
        token = self._fast_triage_sequence
        self._fast_triage_inflight[camera] = (review_id, token)
        self._fast_triage_tokens[review_id] = token

        threading.Thread(
            target=self._run_fast_triage,
            name=f"fast_triage_{review_id}",
            daemon=True,
            args=(camera_config, review_data, token, started),
        ).start()

    def _schedule_fast_triage(self, review_id: str, delay: float) -> None:
        with self._fast_triage_lock:
            self._schedule_fast_triage_locked(review_id, delay)

    def _schedule_fast_triage_locked(self, review_id: str, delay: float) -> None:
        if self._fast_triage_shutdown:
            return

        if (
            review_id in self._fast_triage_stopped
            or review_id in self._fast_triage_scheduled
        ):
            return

        timer = threading.Timer(
            max(delay, 0.0), self._on_fast_triage_timer, args=(review_id,)
        )
        timer.daemon = True
        self._fast_triage_scheduled[review_id] = timer
        timer.start()

    def _on_fast_triage_timer(self, review_id: str) -> None:
        with self._fast_triage_lock:
            self._fast_triage_scheduled.pop(review_id, None)

            if self._fast_triage_shutdown or review_id in self._fast_triage_stopped:
                return

            review_data = self._fast_triage_review_data.get(review_id)
            attempts = self._fast_triage_attempts.get(review_id, 0)

        if review_data is None:
            return

        camera = review_data.get("camera")

        if not isinstance(camera, str):
            self._stop_fast_triage(review_id)
            return

        camera_config = self.config.cameras.get(camera)

        if camera_config is None:
            self._stop_fast_triage(review_id)
            return

        fast_config = camera_config.review.genai.fast_triage

        if not fast_config.enabled or attempts >= fast_config.max_attempts:
            self._stop_fast_triage(review_id)
            return

        if not should_start_fast_triage(
            review_data.get("data") or {}, fast_config.required_zones
        ):
            return

        with self._fast_triage_lock:
            if (
                review_id in self._fast_triage_stopped
                or review_id in self._fast_triage_scheduled
            ):
                return

            if camera in self._fast_triage_inflight:
                if self._fast_triage_inflight[camera][0] == review_id:
                    return

                self._schedule_fast_triage_locked(review_id, FAST_TRIAGE_FRAME_POLL)
                return

            last_start = self._fast_triage_last_start.get(camera)

            if last_start is not None:
                delay = fast_config.interval - (time.monotonic() - last_start)

                if delay > 0:
                    self._schedule_fast_triage_locked(review_id, delay)
                    return

            self._start_fast_triage_attempt_locked(
                review_id, camera_config, review_data, time.monotonic()
            )

    def _stop_fast_triage(self, review_id: str) -> None:
        """Stop scheduling attempts for a review, allowing an active worker to finish."""
        with self._fast_triage_lock:
            self._fast_triage_stopped.add(review_id)
            timer = self._fast_triage_scheduled.pop(review_id, None)

            if timer is not None:
                timer.cancel()

            has_inflight = any(
                entry_review == review_id
                for entry_review, _ in self._fast_triage_inflight.values()
            )

            if not has_inflight:
                self._fast_triage_tokens.pop(review_id, None)

            self._fast_triage_attempts.pop(review_id, None)
            self._fast_triage_review_data.pop(review_id, None)

    def _run_fast_triage(
        self,
        camera_config: CameraConfig,
        review_data: dict[str, Any],
        token: int,
        started: float,
    ) -> None:
        """Coordinate frame collection and the bounded model request."""
        camera = camera_config.name
        assert camera is not None
        review_id = review_data["id"]
        fast_config = camera_config.review.genai.fast_triage
        client = self.genai_manager.description_client
        paths: list[tuple[str, float]] = []

        if self._fast_triage_is_shutdown():
            self._release_fast_triage(camera, review_id, token)
            return

        if client is None:
            self._finish_fast_triage(
                review_id,
                camera,
                token,
                "unavailable",
                0,
                started,
                reason="no_descriptions_model",
            )
            self._release_fast_triage(camera, review_id, token)
            return

        while True:
            if self._fast_triage_is_shutdown():
                self._release_fast_triage(camera, review_id, token)
                return

            paths = list_recent_preview_frames(
                camera,
                float(review_data["start_time"]),
                FAST_TRIAGE_MAX_FRAMES,
            )

            if len(paths) >= FAST_TRIAGE_MIN_FRAMES:
                break

            if time.monotonic() >= started + FAST_TRIAGE_FRAME_WAIT:
                break

            time.sleep(FAST_TRIAGE_FRAME_POLL)

        if len(paths) < FAST_TRIAGE_MIN_FRAMES:
            self._finish_fast_triage(
                review_id,
                camera,
                token,
                "skipped",
                len(paths),
                started,
                reason="insufficient_frames",
            )
            self._release_fast_triage(camera, review_id, token)
            return

        frames = self._load_fast_triage_frames(
            camera,
            paths,
            review_id,
            camera_config.review.genai.debug_save_thumbnails,
        )

        if len(frames) < FAST_TRIAGE_MIN_FRAMES:
            self._finish_fast_triage(
                review_id,
                camera,
                token,
                "skipped",
                len(frames),
                started,
                reason="insufficient_frames",
            )
            self._release_fast_triage(camera, review_id, token)
            return

        model_timeout = fast_config.model_timeout

        if self._fast_triage_is_shutdown():
            self._release_fast_triage(camera, review_id, token)
            return

        model_started = time.monotonic()
        future = self._fast_triage_executor.submit(
            client.generate_fast_behavior_triage,
            review_data,
            [frame for frame, _ in frames],
            [timestamp for _, timestamp in frames],
            camera_config.review.genai.preferred_language,
            model_timeout,
            camera_config.review.genai.debug_save_thumbnails,
            prompt_template=fast_config.prompt,
        )
        future.add_done_callback(
            lambda _: self._release_fast_triage(camera, review_id, token)
        )

        try:
            output = future.result(timeout=model_timeout)
        except FutureTimeoutError:
            # The provider may not be cancellable. Keep the camera in-flight
            # until the worker really exits so a second request cannot start.
            self._finish_fast_triage(
                review_id,
                camera,
                token,
                "timeout",
                len(frames),
                started,
                reason="deadline_exceeded",
            )
            return
        except (CancelledError, RuntimeError):
            if self._fast_triage_is_shutdown():
                self._release_fast_triage(camera, review_id, token)
                return

            logger.exception("Fast behavior triage failed for review %s", review_id)
            self._finish_fast_triage(
                review_id,
                camera,
                token,
                "failed",
                len(frames),
                started,
                reason="model_error",
            )
            self._release_fast_triage(camera, review_id, token)
            return
        except Exception:
            if self._fast_triage_is_shutdown():
                self._release_fast_triage(camera, review_id, token)
                return

            logger.exception("Fast behavior triage failed for review %s", review_id)
            self._finish_fast_triage(
                review_id,
                camera,
                token,
                "failed",
                len(frames),
                started,
                reason="model_error",
            )
            self._release_fast_triage(camera, review_id, token)
            return

        if self._fast_triage_is_shutdown():
            self._release_fast_triage(camera, review_id, token)
            return

        if output is None:
            self._finish_fast_triage(
                review_id,
                camera,
                token,
                "failed",
                len(frames),
                started,
                reason="invalid_response",
            )
            self._release_fast_triage(camera, review_id, token)
            return

        self.fast_triage_speed.update(time.monotonic() - model_started)
        self.fast_triage_dps.update()
        behaviors = [behavior.model_dump() for behavior in output.behaviors]
        needs_review = bool(behaviors)
        self._finish_fast_triage(
            review_id,
            camera,
            token,
            "success",
            len(frames),
            started,
            title=output.title,
            behaviors=behaviors,
            needs_review=needs_review,
            summary=output.summary,
            score=output.score,
            risk_level=output.risk_level,
        )
        self._release_fast_triage(camera, review_id, token)

    def _model_frame(
        self, camera: str, component: str, frame: MatLike
    ) -> MatLike | None:
        """Return the frame a vision model may see.

        Args:
            camera: Camera the frame belongs to
            component: The component that hands the frame to the model
            frame: The decoded frame, before it is encoded for the model

        Returns:
            The frame to encode, or None when the frame must not leave this
            system because it could not be transformed
        """
        camera_config = self.config.cameras.get(camera)

        if camera_config is None:
            logger.warning(
                "Not sending a frame of unknown camera %s to the model", camera
            )
            return None

        return transform_frame_for_model(camera_config, component, frame)

    def _model_image(self, camera: str, component: str, data: bytes) -> bytes | None:
        """Return the encoded image a vision model may see.

        Args:
            camera: Camera the image belongs to
            component: The component that hands the image to the model
            data: The encoded image

        Returns:
            The encoded image, or None when the image must not leave this
            system because it could not be transformed
        """
        camera_config = self.config.cameras.get(camera)

        if camera_config is None:
            logger.warning(
                "Not sending an image of unknown camera %s to the model", camera
            )
            return None

        return transform_encoded_for_model(camera_config, component, data)

    def _load_fast_triage_frames(
        self,
        camera: str,
        paths: list[tuple[str, float]],
        review_id: str,
        save_debug: bool,
    ) -> list[tuple[bytes, float]]:
        """Read and encode selected preview frames as JPEG bytes."""
        frames: list[tuple[bytes, float]] = []

        for idx, (thumb_path, timestamp) in enumerate(paths):
            thumb_data: MatLike | None = cv2.imread(thumb_path)

            if thumb_data is None:
                logger.warning(
                    "Could not read fast triage preview frame at %s, skipping",
                    thumb_path,
                )
                continue

            model_frame = self._model_frame(camera, "review_fast_triage", thumb_data)

            if model_frame is None:
                logger.warning(
                    "Not sending the fast triage preview frame at %s because it "
                    "could not be transformed",
                    thumb_path,
                )
                continue

            ret, jpg = cv2.imencode(
                ".jpg",
                _limit_image_height(model_frame),
                [int(cv2.IMWRITE_JPEG_QUALITY), DESCRIPTION_JPEG_QUALITY],
            )

            if not ret:
                continue

            frames.append((jpg.tobytes(), timestamp))

            if save_debug:
                Path(os.path.join(CLIPS_DIR, "genai-requests", review_id)).mkdir(
                    parents=True, exist_ok=True
                )
                shutil.copy(
                    thumb_path,
                    os.path.join(CLIPS_DIR, f"genai-requests/{review_id}/{idx}.webp"),
                )

        return frames

    def _finish_fast_triage(
        self,
        review_id: str,
        camera: str,
        token: int,
        status: str,
        frame_count: int,
        started: float,
        title: str | None = None,
        behaviors: list[dict[str, Any]] | None = None,
        needs_review: bool = False,
        summary: str | None = None,
        score: float | None = None,
        risk_level: int | None = None,
        reason: str | None = None,
    ) -> None:
        """Validate the current request and publish its final result."""
        with self._fast_triage_lock:
            if self._fast_triage_tokens.get(review_id) != token:
                return

            self._fast_triage_tokens.pop(review_id, None)
            stopped = review_id in self._fast_triage_stopped
            attempts = self._fast_triage_attempts.get(review_id, 0)

        result: dict[str, Any] = {
            "status": status,
            "source": "preview",
            "generated_at": time.time(),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "frames": frame_count,
            "needs_review": needs_review,
            "summary": summary,
            "reason": reason,
        }

        if title is not None:
            result["title"] = title

        if behaviors is not None:
            result["behaviors"] = behaviors

        if score is not None:
            result["score"] = score

        if risk_level is not None:
            result["risk_level"] = risk_level

        payload = {
            "id": review_id,
            "camera": camera,
            "fast_triage": result,
        }
        self.requestor.send_data(UPDATE_REVIEW_FAST_TRIAGE, payload)
        self.fast_triage_publisher.publish(
            {
                "review_id": review_id,
                "camera": camera,
                "fast_triage": result,
            }
        )

        if stopped or needs_review or status == "unavailable":
            self._stop_fast_triage(review_id)
            return

        camera_config = self.config.cameras.get(camera)

        if camera_config is None:
            self._stop_fast_triage(review_id)
            return

        fast_config = camera_config.review.genai.fast_triage

        if not fast_config.enabled or attempts >= fast_config.max_attempts:
            self._stop_fast_triage(review_id)
            return

        with self._fast_triage_lock:
            last_start = self._fast_triage_last_start.get(camera, time.monotonic())

        delay = fast_config.interval - (time.monotonic() - last_start)
        self._schedule_fast_triage(review_id, max(delay, 0.0))

    def _release_fast_triage(self, camera: str, review_id: str, token: int) -> None:
        """Release a camera once no worker can still be using it."""
        with self._fast_triage_lock:
            if self._fast_triage_inflight.get(camera) == (review_id, token):
                self._fast_triage_inflight.pop(camera, None)

    def _fast_triage_is_shutdown(self) -> bool:
        with self._fast_triage_lock:
            return self._fast_triage_shutdown

    def _describe_finished_review(
        self,
        camera_config: CameraConfig,
        final_data: dict[str, Any],
        image_source: ImageSourceEnum,
        preview_fallback: bool = True,
        named_objects: list[tuple[str, str]] | None = None,
    ) -> None:
        """Gather frames for a finished review item and start its description.

        Runs off the maintainer loop since recording frames shell out to ffmpeg
        once per frame.
        """
        camera = final_data["camera"]
        id = final_data["id"]
        genai_config = camera_config.review.genai
        frames: list[tuple[bytes, float]] = []

        if image_source == ImageSourceEnum.recordings:
            buffer_extension = get_recording_buffer_extension(
                final_data["end_time"] - final_data["start_time"]
            )
            with self._frame_extraction_lock:
                frames = self.get_recording_frames(
                    camera,
                    final_data["start_time"] - buffer_extension,
                    final_data["end_time"] + buffer_extension,
                    height=DESCRIPTION_MAX_IMAGE_HEIGHT,
                    frame_mode=genai_config.frame_mode,
                )

            if frames:
                if genai_config.debug_save_thumbnails:
                    self.save_debug_recording_frames(id, frames)
            elif not preview_fallback:
                logger.error("No recording frames are available for review item %s", id)
                return
            else:
                logger.warning(
                    "No recording frames found for %s, falling back to preview frames",
                    camera,
                )

        if not frames:
            frames = self.get_preview_frames_as_bytes(
                camera,
                final_data["start_time"],
                final_data["end_time"],
                final_data["thumb_path"],
                id,
                genai_config.debug_save_thumbnails,
                genai_config.frame_mode,
            )

        self.start_analysis(camera_config, final_data, frames, named_objects)

    def handle_request(self, topic: str, request_data: dict[str, Any]) -> str | None:
        if topic == EmbeddingsRequestEnum.regenerate_review_description.value:
            review_id = request_data["review_id"]
            logger.debug("Found GenAI Review description request for %s", review_id)

            # frame extraction shells out to ffmpeg once per frame, so run the
            # whole thing on the review description executor and answer now
            self._description_executor.submit(
                str(review_id),
                partial(self.regenerate_description, review_id),
            )
            return "started"
        elif topic == EmbeddingsRequestEnum.summarize_review.value:
            start_ts = request_data["start_ts"]
            end_ts = request_data["end_ts"]
            logger.debug(
                f"Found GenAI Review Summary request for {start_ts} to {end_ts}"
            )

            # Query all review segments with camera and time information
            segments: list[dict[str, Any]] = [
                {
                    "camera": r["camera"].replace("_", " ").title(),
                    "start_time": r["start_time"],
                    "end_time": r["end_time"],
                    "metadata": r["data"]["metadata"],
                    "state_changes": [
                        describe_classification_change(change)
                        for change in sorted_classification_state_changes(r["data"])
                    ],
                }
                for r in (
                    ReviewSegment.select(
                        ReviewSegment.camera,
                        ReviewSegment.start_time,
                        ReviewSegment.end_time,
                        ReviewSegment.data,
                    )
                    .where(
                        (ReviewSegment.data["metadata"].is_null(False))
                        & (ReviewSegment.start_time < end_ts)
                        & (ReviewSegment.end_time > start_ts)
                    )
                    .order_by(ReviewSegment.start_time.asc())
                    .dicts()
                    .iterator()
                )
            ]

            if len(segments) == 0:
                logger.debug("No review items with metadata found during time period")
                return "No activity was found during this time period."

            # Identify primary items (important items that need review)
            primary_segments = [
                seg
                for seg in segments
                if seg["metadata"].get("potential_threat_level", 0) > 0
                or seg["metadata"].get("other_concerns")
            ]

            if not primary_segments:
                return "No concerns were found during this time period."

            # Build hierarchical structure: each primary event with its contextual items
            events_with_context = []

            for primary_seg in primary_segments:
                # Start building the primary event structure
                primary_item = copy.deepcopy(primary_seg["metadata"])
                primary_item["camera"] = primary_seg["camera"]
                primary_item["start_time"] = primary_seg["start_time"]
                primary_item["end_time"] = primary_seg["end_time"]

                if primary_seg["state_changes"]:
                    primary_item["state_changes"] = primary_seg["state_changes"]

                # Find overlapping contextual items from other cameras
                primary_start = primary_seg["start_time"]
                primary_end = primary_seg["end_time"]
                primary_camera = primary_seg["camera"]
                contextual_items = []
                seen_contextual_cameras = set()

                for seg in segments:
                    seg_camera = seg["camera"]

                    if seg_camera == primary_camera:
                        continue

                    if seg in primary_segments:
                        continue

                    seg_start = seg["start_time"]
                    seg_end = seg["end_time"]

                    if seg_start < primary_end and primary_start < seg_end:
                        # Avoid duplicates if same camera has multiple overlapping
                        # segments. One with state changes is kept as its own item
                        # so each change stays within its item's time range.
                        if (
                            seg_camera in seen_contextual_cameras
                            and not seg["state_changes"]
                        ):
                            continue

                        contextual_item = copy.deepcopy(seg["metadata"])
                        contextual_item["camera"] = seg_camera
                        contextual_item["start_time"] = seg_start
                        contextual_item["end_time"] = seg_end

                        if seg["state_changes"]:
                            contextual_item["state_changes"] = seg["state_changes"]

                        contextual_items.append(contextual_item)
                        seen_contextual_cameras.add(seg_camera)

                # Add context array to primary item
                primary_item["context"] = contextual_items
                events_with_context.append(primary_item)

            total_context_items = sum(
                len(event.get("context", [])) for event in events_with_context
            )
            logger.debug(
                f"Summary includes {len(events_with_context)} primary events with "
                f"{total_context_items} total contextual items"
            )

            if self.config.review.genai.debug_save_thumbnails:
                Path(
                    os.path.join(CLIPS_DIR, "genai-requests", f"{start_ts}-{end_ts}")
                ).mkdir(parents=True, exist_ok=True)

            client = self.genai_manager.description_client

            if client is None:
                return None

            return client.generate_review_summary(
                start_ts,
                end_ts,
                events_with_context,
                self.config.review.genai.preferred_language,
                self.config.review.genai.debug_save_thumbnails,
            )
        else:
            return None

    def regenerate_description(self, review_id: str) -> None:
        """Re-run a finished review item through the description process.

        Frames always come from recordings: preview frames only live in the
        cache briefly and are much harder to sample from once they have been
        compressed into a preview clip. Alerts and detections are both accepted
        regardless of the per-camera alerts/detections toggles, since the run
        was asked for explicitly.
        """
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
            preview_fallback=False,
            named_objects=get_named_objects(
                final_data["data"].get("detections") or [],
                self.config.all_attributes,
            ),
        )

    def start_analysis(
        self,
        camera_config: CameraConfig,
        final_data: dict[str, Any],
        frames: list[tuple[bytes, float]],
        named_objects: list[tuple[str, str]] | None = None,
    ) -> None:
        """Run description generation for a review item on the current worker.

        Callers run this from the review description executor so frame data stays
        local to the worker instead of being queued as a separate job.
        """
        client = self.genai_manager.description_client

        if client is None:
            logger.debug(
                "Skipping review description for %s: no GenAI client",
                final_data["id"],
            )
            return

        thumbs = [frame for frame, _ in frames]
        captions: list[str] = []

        if (
            camera_config.review.genai.frame_mode
            == ReviewFrameModeEnum.annotated_frames
        ):
            captions = build_frame_captions(
                final_data["data"].get("detections") or [],
                [timestamp for _, timestamp in frames],
                sorted_classification_state_changes(final_data["data"]),
            )

            if not captions:
                logger.debug(
                    "No tracking annotations for review item %s, sending plain frames",
                    final_data["id"],
                )

        self.review_desc_dps.update()
        run_analysis(
            self.requestor,
            client,
            self.review_desc_speed,
            camera_config,
            final_data,
            thumbs,
            captions,
            camera_config.review.genai,
            sorted(self.config.all_labels),
            self.config.all_attributes,
            named_objects,
        )

    def save_debug_recording_frames(
        self, review_id: str, frames: list[tuple[bytes, float]]
    ) -> None:
        """Write the recording frames sent to the provider out for debugging."""
        Path(os.path.join(CLIPS_DIR, "genai-requests", review_id)).mkdir(
            parents=True, exist_ok=True
        )

        for idx, (frame_bytes, _) in enumerate(frames):
            with open(
                os.path.join(CLIPS_DIR, f"genai-requests/{review_id}/{idx}.jpg"),
                "wb",
            ) as f:
                f.write(frame_bytes)

    def get_cache_frames(
        self,
        camera: str,
        start_time: float,
        end_time: float,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> list[tuple[str, float]]:
        """Preview frame paths paired with the time each one was captured."""
        preview_dir = os.path.join(CACHE_DIR, "preview_frames")
        file_start = f"preview_{camera}-"
        start_file = f"{file_start}{start_time}.webp"
        end_file = f"{file_start}{end_time}.webp"

        camera_files = [
            entry.name
            for entry in os.scandir(preview_dir)
            if is_camera_preview_frame(entry.name, camera)
        ]
        camera_files.sort()

        all_frames: list[str] = []

        for file in camera_files:
            if file < start_file:
                if len(all_frames):
                    all_frames[0] = os.path.join(preview_dir, file)
                else:
                    all_frames.append(os.path.join(preview_dir, file))

                continue

            if file > end_file:
                all_frames.append(os.path.join(preview_dir, file))
                break

            all_frames.append(os.path.join(preview_dir, file))

        frame_count = len(all_frames)
        desired_frame_count = self.calculate_frame_count(
            camera,
            duration=end_time - start_time,
            frame_mode=frame_mode,
        )

        def with_timestamp(path: str) -> tuple[str, float]:
            # Preview frames are named preview_<camera>-<timestamp>.webp
            stem = os.path.basename(path).removesuffix(".webp")

            try:
                return (path, float(stem.removeprefix(file_start)))
            except ValueError:
                return (path, start_time)

        if frame_count <= desired_frame_count:
            return [with_timestamp(f) for f in all_frames]

        selected_frames = []
        step_size = (frame_count - 1) / (desired_frame_count - 1)

        for i in range(desired_frame_count):
            index = round(i * step_size)
            selected_frames.append(with_timestamp(all_frames[index]))

        return selected_frames

    def get_recording_frames(
        self,
        camera: str,
        start_time: float,
        end_time: float,
        height: int = DESCRIPTION_MAX_IMAGE_HEIGHT,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> list[tuple[bytes, float]]:
        """Get frames from recordings paired with the time each was captured."""
        duration = end_time - start_time
        desired_frame_count = self.calculate_frame_count(
            camera, duration, ImageSourceEnum.recordings, height, frame_mode
        )

        # Calculate evenly spaced timestamps throughout the duration
        if desired_frame_count == 1:
            timestamps = [start_time + duration / 2]
        else:
            step = duration / (desired_frame_count - 1)
            timestamps = [start_time + (i * step) for i in range(desired_frame_count)]

        def extract_frame_from_recording(ts: float) -> bytes | None:
            """Extract a single frame from recording at given timestamp."""
            try:
                recording = (
                    Recordings.select(
                        Recordings.path,
                        Recordings.start_time,
                    )
                    .where(recording_overlap(ts, ts))
                    .where(Recordings.camera == camera)
                    .where(Recordings.stream_type == STREAM_TYPE_MAIN)
                    .order_by(Recordings.start_time.desc())
                    .limit(1)
                    .get()
                )

                # start_time is a DateTimeField holding a unix timestamp
                time_in_segment = ts - cast(float, recording.start_time)
                return get_image_from_recording(
                    self.config.ffmpeg,
                    recording.path,
                    time_in_segment,
                    "mjpeg",
                    height=height,
                )
            except DoesNotExist:
                return None

        frames: list[tuple[bytes, float]] = []

        for timestamp in timestamps:
            try:
                # Try to extract frame at exact timestamp
                image_data = extract_frame_from_recording(timestamp)

                if not image_data:
                    # Try with rounded timestamp as fallback
                    rounded_timestamp = math.ceil(timestamp)
                    image_data = extract_frame_from_recording(rounded_timestamp)

                if image_data:
                    model_image = self._model_image(
                        camera, "review_description", image_data
                    )

                    if model_image is None:
                        logger.warning(
                            "Not sending a recording frame for %s at timestamp %s "
                            "because it could not be transformed",
                            camera,
                            timestamp,
                        )
                        continue

                    frames.append((model_image, timestamp))
                else:
                    logger.warning(
                        f"No recording found for {camera} at timestamp {timestamp}"
                    )
            except Exception as e:
                logger.error(
                    f"Error extracting frame from recording for {camera} at {timestamp}: {e}"
                )
                continue

        return frames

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
        """Get preview frames and convert them to JPEG bytes.

        Args:
            camera: Camera name
            start_time: Start timestamp
            end_time: End timestamp
            thumb_path_fallback: Fallback thumbnail path if no preview frames found
            review_id: Review item ID for debug saving
            save_debug: Whether to save debug thumbnails

        Returns:
            List of (JPEG image bytes, capture timestamp) pairs
        """
        frame_paths = self.get_cache_frames(camera, start_time, end_time, frame_mode)
        if not frame_paths:
            frame_paths = [(thumb_path_fallback, start_time)]

        thumbs: list[tuple[bytes, float]] = []
        for idx, (thumb_path, timestamp) in enumerate(frame_paths):
            thumb_data = cv2.imread(thumb_path)

            if thumb_data is None:
                logger.warning(  # type: ignore[unreachable]
                    "Could not read preview frame at %s, skipping", thumb_path
                )
                continue

            model_frame = self._model_frame(camera, "review_description", thumb_data)

            if model_frame is None:
                logger.warning(
                    "Not sending the preview frame at %s because it could not be "
                    "transformed",
                    thumb_path,
                )
                continue

            ret, jpg = cv2.imencode(
                ".jpg",
                _limit_image_height(model_frame),
                [int(cv2.IMWRITE_JPEG_QUALITY), DESCRIPTION_JPEG_QUALITY],
            )
            if ret:
                thumbs.append((jpg.tobytes(), timestamp))

            if save_debug:
                Path(os.path.join(CLIPS_DIR, "genai-requests", review_id)).mkdir(
                    parents=True, exist_ok=True
                )
                shutil.copy(
                    thumb_path,
                    os.path.join(CLIPS_DIR, f"genai-requests/{review_id}/{idx}.webp"),
                )

        return thumbs

    def shutdown(self) -> None:
        """Stop review work, cancel fast triage timers, and release executors."""
        with self._fast_triage_lock:
            if self._description_shutdown:
                return

            self._description_shutdown = True
            self._fast_triage_shutdown = True
            timers = list(self._fast_triage_scheduled.values())
            self._fast_triage_scheduled.clear()

        # Cancel callbacks outside the lock. A callback may still be waiting to
        # acquire it, and the executor shutdown below may run done callbacks.
        for timer in timers:
            timer.cancel()

        fast_triage_executor = getattr(self, "_fast_triage_executor", None)
        if fast_triage_executor is not None:
            fast_triage_executor.shutdown(wait=True, timeout=5)

        executor = getattr(self, "_description_executor", None)
        if executor is not None:
            executor.shutdown(wait=True, timeout=5)


def get_recording_buffer_extension(duration: float) -> float:
    """Seconds of padding to add to each side of a review item when pulling
    recording frames, so brief items still carry enough context."""
    buffer_extension = min(5, duration * RECORDING_BUFFER_EXTENSION_PERCENT)

    # Ensure minimum total duration for short review items
    # This provides better context for brief events
    if duration + (2 * buffer_extension) < MIN_RECORDING_DURATION:
        # Expand buffer to reach minimum duration, still respecting max of 5s per side
        buffer_extension = min(5, (MIN_RECORDING_DURATION - duration) / 2)

    return buffer_extension


def sorted_classification_state_changes(
    review_data: dict[str, Any],
) -> list[dict[str, Any]]:
    """A review item's state classification changes in time order."""
    return sorted(
        review_data.get("classification_state_changes") or [],
        key=lambda change: change["timestamp"],
    )


def format_classification_state_changes(
    changes: list[dict[str, Any]], start_time: float, end_time: float
) -> list[str]:
    """Phrase state classification changes with their timing in the activity.

    Changes are attached while the review item is active, which runs past its
    end_time by the review cutoff, and a few seconds before its start.
    """
    lines = []

    for change in changes:
        if change["timestamp"] < start_time:
            when = "just before the activity started"
        elif change["timestamp"] > end_time:
            when = "after the activity ended"
        else:
            when = f"{round(change['timestamp'] - start_time)}s into the activity"

        lines.append(f"{describe_classification_change(change)}, {when}")

    return lines


def get_named_objects(
    detection_ids: list[str], attribute_labels: list[str]
) -> list[tuple[str, str]]:
    """Get the label and sub label of each named tracked object in a review item.

    Editing a sub label after a review item ends rebuilds the stored sub_labels
    without verified_objects, so the stored lists can't be paired by position.
    """
    events = (
        Event.select(Event.label, Event.sub_label)
        .where(Event.id.in_(detection_ids), Event.sub_label.is_null(False))
        .order_by(Event.start_time)
    )

    # attribute sub labels (eg, delivery logos) are not names, which matches
    # how the review maintainer records them
    return [
        (event.label, event.sub_label)
        for event in events
        if event.sub_label and event.sub_label not in attribute_labels
    ]


def run_analysis(
    requestor: InterProcessRequestor,
    genai_client: GenAIClient,
    review_inference_speed: InferenceSpeed,
    camera_config: CameraConfig,
    final_data: dict[str, Any],
    thumbs: list[bytes],
    frame_captions: list[str],
    genai_config: GenAIReviewConfig,
    labelmap_objects: list[str],
    attribute_labels: list[str],
    named_objects: list[tuple[str, str]] | None,
) -> None:
    start = datetime.datetime.now().timestamp()

    # Format zone names using zone config friendly names if available
    formatted_zones = []
    for zone_name in final_data["data"]["zones"]:
        if zone_name in camera_config.zones:
            formatted_zones.append(
                camera_config.zones[zone_name].get_formatted_name(zone_name)
            )

    analytics_data = {
        "id": final_data["id"],
        "camera": camera_config.get_formatted_name(),
        "zones": formatted_zones,
        "start": datetime.datetime.fromtimestamp(final_data["start_time"]).strftime(
            "%A, %I:%M %p"
        ),
        "duration": round(final_data["end_time"] - final_data["start_time"]),
    }

    unified_objects = []

    objects_list = final_data["data"]["objects"]

    if named_objects is None:
        # live review items record a sub label for every verified object
        named_objects = [
            (verified_label.replace("-verified", ""), sub_label)
            for verified_label, sub_label in zip(
                final_data["data"]["verified_objects"],
                final_data["data"]["sub_labels"],
            )
        ]

    for label, sub_label in named_objects:
        object_type = label.replace("_", " ")
        name = titlecase(sub_label.replace("_", " "))
        unified_objects.append(f"{name} ← {object_type}")

    for label in objects_list:
        if "-verified" in label:
            continue
        elif label in labelmap_objects:
            object_type = label.replace("_", " ")

            if label in attribute_labels:
                display_name = ATTRIBUTE_LABEL_DISPLAY_MAP.get(label, object_type)
                unified_objects.append(f"{display_name} (delivery/service)")
            else:
                unified_objects.append(object_type)

    analytics_data["unified_objects"] = unified_objects
    analytics_data["classification_state_changes"] = (
        format_classification_state_changes(
            sorted_classification_state_changes(final_data["data"]),
            final_data["start_time"],
            final_data["end_time"],
        )
    )

    activity_context = resolve_activity_context(
        genai_config.activity_context,
        genai_config.activity_context_templates,
    )

    if activity_context is None or not activity_context.prompt.strip():
        logger.error(
            "Unable to resolve activity context %s for camera %s",
            genai_config.activity_context,
            camera_config.name,
        )
        activity_context = ACTIVITY_CONTEXTS["generic"]

    concerns = genai_config.additional_concerns or list(activity_context.concerns)
    activity_context_prompt = (
        genai_config.activity_context_prompt or ""
    ).strip() or activity_context.prompt

    metadata = genai_client.generate_review_description(
        analytics_data,
        thumbs,
        concerns,
        genai_config.preferred_language,
        genai_config.debug_save_thumbnails,
        activity_context_prompt,
        genai_config.response_style,
        frame_captions,
    )
    review_inference_speed.update(datetime.datetime.now().timestamp() - start)

    if not metadata:
        return None

    prev_data = copy.deepcopy(final_data)
    final_data["data"]["metadata"] = metadata.model_dump()
    requestor.send_data(
        UPDATE_REVIEW_DESCRIPTION,
        {
            "type": "genai",
            "before": {k: v for k, v in prev_data.items()},
            "after": {k: v for k, v in final_data.items()},
        },
    )
