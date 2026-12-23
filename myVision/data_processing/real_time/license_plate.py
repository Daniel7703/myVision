"""Handle processing images for face detection and recognition."""

import base64
import logging
import secrets
from typing import Any, cast

import cv2
import numpy as np

from myVision.comms.embeddings_updater import EmbeddingsRequestEnum
from myVision.comms.event_metadata_updater import EventMetadataPublisher
from myVision.comms.inter_process import InterProcessRequestor
from myVision.config import FrigateConfig
from myVision.data_processing.common.license_plate.mixin import (
    LicensePlateProcessingMixin,
)
from myVision.data_processing.common.license_plate.model import (
    LicensePlateModelRunner,
)

from ..types import DataProcessorMetrics
from .api import RealTimeProcessorApi

logger = logging.getLogger(__name__)


class LicensePlateRealTimeProcessor(LicensePlateProcessingMixin, RealTimeProcessorApi):
    def __init__(
        self,
        config: FrigateConfig,
        requestor: InterProcessRequestor,
        sub_label_publisher: EventMetadataPublisher,
        metrics: DataProcessorMetrics,
        model_runner: LicensePlateModelRunner,
        detected_license_plates: dict[str, dict[str, Any]],
    ):
        self.requestor = requestor
        self.detected_license_plates = detected_license_plates
        self.model_runner = model_runner
        self.lpr_config = config.lpr
        self.config = config
        self.sub_label_publisher = sub_label_publisher
        self.camera_current_cars: dict[str, list[str]] = {}
        super().__init__(config, metrics)

    CONFIG_UPDATE_TOPIC = "config/lpr"

    def update_config(self, topic: str, payload: Any) -> None:
        """Update LPR config at runtime."""
        if topic != self.CONFIG_UPDATE_TOPIC:
            return

        previous_min_area = self.config.lpr.min_area
        self.config.lpr = payload
        self.lpr_config = payload

        for camera_config in self.config.cameras.values():
            if camera_config.lpr.min_area == previous_min_area:
                camera_config.lpr.min_area = payload.min_area

        logger.debug("LPR config updated dynamically")

    def process_frame(
        self,
        obj_data: dict[str, Any],
        frame: np.ndarray,
        dedicated_lpr: bool = False,
    ) -> None:
        """Look for license plates in image."""
        self.lpr_process(obj_data, frame, dedicated_lpr)

    def handle_request(
        self, topic: str, request_data: dict[str, Any]
    ) -> dict[str, Any] | None:
        if topic == EmbeddingsRequestEnum.recognize_plate.value:
            return self._recognize_plate_crop(request_data)

        return None

    def detect_plate_boxes(
        self, image: np.ndarray
    ) -> tuple[list[np.ndarray], list[float]]:
        """Detect every license plate in a pause frame for target selection."""
        return self._detect_with_scores(image, 0)

    def _recognize_plate_crop(self, request_data: dict[str, Any]) -> dict[str, Any]:
        """Run OCR on a license plate crop selected in the review page."""
        encoded = request_data.get("image")

        if not encoded:
            return {"success": False, "message": "No image provided."}

        try:
            image = cv2.imdecode(
                np.frombuffer(base64.b64decode(encoded), dtype=np.uint8),
                cv2.IMREAD_COLOR,
            )
        except (TypeError, ValueError) as err:
            logger.warning("Unable to decode license plate crop: %s", err)
            return {"success": False, "message": "Invalid image data."}

        if image is None:
            return {  # type: ignore[unreachable]
                "success": False,
                "message": "Invalid image data.",
            }

        camera = request_data.get("camera")

        if camera not in self.config.cameras:
            camera = next(iter(self.config.cameras), "")

        if not camera:
            return {"success": False, "message": "No cameras configured."}

        crop_id = f"crop-{secrets.token_hex(4)}"
        plates, confidences, areas = self._process_license_plate(
            camera, crop_id, image, 0
        )

        camera_config = self.config.cameras[camera]
        min_area = camera_config.lpr.min_area
        source_dimensions = self._manual_source_dimensions(request_data)
        area_scale: float | None = None

        if source_dimensions is not None:
            source_width, source_height = source_dimensions
            detect_width = camera_config.detect.width
            detect_height = camera_config.detect.height

            if (
                detect_width is not None
                and detect_height is not None
                and detect_width > 0
                and detect_height > 0
            ):
                area_scale = (detect_width / source_width) * (
                    detect_height / source_height
                )

        area_approximate = area_scale is None

        rejection_reasons: list[str] = []
        rejected_areas: dict[str, int] = {}

        for index, plate in enumerate(plates):
            raw_area = int(areas[index]) if index < len(areas) else 0

            if area_scale is None:
                area = raw_area
            else:
                area = int(round(raw_area * area_scale))

            reason = self._get_plate_filter_reason(camera, plate)

            if reason is not None:
                logger.debug(
                    "Manual plate rejected camera=%s reason=%s area=%s approximate=%s",
                    camera,
                    reason,
                    area,
                    area_approximate,
                )
                rejection_reasons.append(reason)
                rejected_areas.setdefault(reason, area)
                continue

            if area < min_area:
                logger.debug(
                    "Manual plate rejected camera=%s reason=too_small area=%s min_area=%s approximate=%s",
                    camera,
                    area,
                    min_area,
                    area_approximate,
                )
                rejection_reasons.append("too_small")
                rejected_areas.setdefault("too_small", area)
                continue

            scores = confidences[index] if index < len(confidences) else []
            confidence = sum(scores) / len(scores) if scores else 0.0
            return {
                "success": True,
                "plate": plate,
                "confidence": confidence,
                "reason": None,
                "verification": "manual_unverified",
                "area": area,
                "min_area": min_area,
                "area_approximate": area_approximate,
            }

        if not rejection_reasons:
            return {
                "success": False,
                "message": "No license plate detected in the selected region.",
                "reason": "no_detection",
                "verification": None,
                "area": None,
                "min_area": min_area,
                "area_approximate": area_approximate,
            }

        text_reason = next(
            (reason for reason in rejection_reasons if reason in {"format", "length"}),
            None,
        )
        reason = text_reason or "too_small"

        return {
            "success": False,
            "message": "License plate did not pass validation filters.",
            "reason": reason,
            "verification": None,
            "area": rejected_areas.get(reason),
            "min_area": min_area,
            "area_approximate": area_approximate,
        }

    @staticmethod
    def _manual_source_dimensions(
        request_data: dict[str, Any],
    ) -> tuple[int, int] | None:
        """Return valid source image dimensions from a manual request."""
        source_width = request_data.get("source_width")
        source_height = request_data.get("source_height")

        for value in (source_width, source_height):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None

            if value <= 0:
                return None

        return int(cast(int | float, source_width)), int(
            cast(int | float, source_height)
        )

    def expire_object(self, object_id: str, camera: str) -> None:
        """Expire lpr objects."""
        self.lpr_expire(object_id, camera)
