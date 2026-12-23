"""Tracked target matching client."""

import json
import logging
from typing import Any

from myVision.comms.base_communicator import Communicator
from myVision.comms.detections_updater import DetectionPublisher, DetectionTypeEnum
from myVision.config import FrigateConfig
from myVision.watchlist.matcher import TrackedTargetMatcher

logger = logging.getLogger(__name__)


class WatchlistClient(Communicator):
    """Matches tracked targets against realtime recognition updates."""

    def __init__(self, config: FrigateConfig, stop_event: Any) -> None:
        self.config = config
        self.stop_event = stop_event
        self.dispatcher: Any = None
        self.detection_publisher = DetectionPublisher(DetectionTypeEnum.watchlist.value)
        self.matcher = TrackedTargetMatcher(
            config,
            publish=self._publish,
            publish_detection=self._publish_detection,
        )

    def attach_dispatcher(self, dispatcher: Any) -> None:
        self.dispatcher = dispatcher

    def publish(self, topic: str, payload: Any, retain: bool = False) -> None:
        if topic != "tracked_object_update":
            return

        try:
            if isinstance(payload, str):
                payload = json.loads(payload)
        except (TypeError, ValueError):
            logger.warning("Ignoring malformed tracked object update")
            return

        try:
            self.matcher.handle_tracked_object_update(payload)
        except Exception:
            logger.exception("Failed to process tracked object update")

    def _publish(self, topic: str, payload: Any, retain: bool) -> None:
        if self.dispatcher is None:
            return

        self.dispatcher.publish(topic, payload, retain)

    def _publish_detection(self, hit: dict[str, Any]) -> None:
        self.detection_publisher.publish(hit)

    def subscribe(self, receiver: Any) -> None:
        pass

    def stop(self) -> None:
        self.detection_publisher.stop()
