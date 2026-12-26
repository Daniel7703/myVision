"""Channel manager: a communicator that routes the existing notification topics.

The manager implements the existing `Communicator` interface and reads the
existing notification topics. The dispatcher is not modified: it keeps
publishing every topic to every communicator and the manager decides in its own
`publish()` whether a channel is selected.

The pre-gates are the ones the existing notification path already applies:
the camera notification switch, the camera suspension state and the trigger
notification action. Routing then selects the channels for the event type, with
a camera rule list replacing the global rule list. A camera that selects the
channels it accepts narrows the routed channels further, so the delivery is the
intersection of the camera selection and the routing rules.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

from titlecase import titlecase

from myVision.comms.base_communicator import Communicator
from myVision.config import FrigateConfig
from myVision.config.notification_channels import (
    ChannelRouteRule,
    resolve_route_rules,
)
from myVision.notification_channels.actions import (
    ATTACHMENT_KIND_EVENT,
    ATTACHMENT_KIND_REVIEW_PATH,
    AttachmentRequest,
    ChannelAction,
    ChannelActionRequest,
)
from myVision.notification_channels.events import NOTIFICATION_EVENT_TYPES
from myVision.notification_channels.senders import SenderFactory, default_sender_factory
from myVision.notification_channels.service import ChannelService

logger = logging.getLogger(__name__)

MONITORING_TEXT_LIMIT = 200


class NotificationChannelManager(Communicator):
    """Routes the existing notification topics to the configured channels."""

    def __init__(
        self,
        config: FrigateConfig,
        stop_event: MpEvent | None = None,
        *,
        sender_factory: SenderFactory = default_sender_factory,
        channel_service: ChannelService | None = None,
    ) -> None:
        """Create the manager.

        Args:
            config: The running Frigate config.
            stop_event: Stop event of the Frigate process, kept for interface
                parity with the other communicators.
            sender_factory: Builds the sender of a channel kind. Injectable for
                tests.
            channel_service: Ready channel layer. Injectable for tests.
        """
        self.config = config
        self.stop_event = stop_event
        self._dispatcher: Any = None
        self.channel_service = channel_service or ChannelService(
            config, sender_factory=sender_factory, start_workers=False
        )

    def attach_dispatcher(self, dispatcher: Any) -> None:
        """Remember the dispatcher so the existing suspension state can be read."""
        self._dispatcher = dispatcher

    def subscribe(self, receiver: Callable) -> None:
        """The manager receives no commands."""
        return None

    def start(self) -> None:
        """Start the channel workers."""
        self.channel_service.start()

    def stop(self) -> None:
        """Stop the channel workers."""
        logger.info("Closing notification channels")
        self.channel_service.stop()

    def publish(self, topic: str, payload: Any, retain: bool = False) -> None:
        """Route one published notification topic to the selected channels."""
        if topic not in NOTIFICATION_EVENT_TYPES:
            return

        if not self.channel_service.channel_names:
            return

        if topic == "notification_test":
            if not self._test_gate_open():
                logger.debug(
                    "No cameras have notifications enabled, test notification not sent"
                )
                return

            self._route(
                topic,
                None,
                _plain_text(payload) or "Test notification",
                None,
            )
            return

        decoded = _decode(payload)

        if decoded is None:
            logger.debug("Channel manager could not decode the %s payload", topic)
            return

        camera_name = decoded.get("camera")

        if topic == "reviews":
            after = decoded.get("after") or {}
            before = decoded.get("before") or {}
            camera_name = after.get("camera") or before.get("camera")

        if not isinstance(camera_name, str) or not camera_name:
            return

        if not self._camera_allows_notifications(camera_name):
            return

        if topic == "triggers" and not self._trigger_allows(decoded, camera_name):
            return

        camera_config = self.config.cameras[camera_name]
        text = self._text_for(topic, decoded, camera_name)
        attachment = self._attachment_for(topic, decoded, camera_name)
        self._route(topic, camera_config, text, attachment, camera_name)

    def _test_gate_open(self) -> bool:
        if self.config.notifications.enabled:
            return True

        return any(
            camera.notifications.enabled for camera in self.config.cameras.values()
        )

    def _camera_allows_notifications(self, camera_name: str) -> bool:
        camera_config = self.config.cameras.get(camera_name)

        if camera_config is None or not camera_config.notifications.enabled:
            return False

        if self._is_suspended(camera_name):
            logger.debug("Notifications for %s are currently suspended", camera_name)
            return False

        return True

    def _is_suspended(self, camera_name: str) -> bool:
        """Read the suspension state the existing notification path maintains."""
        client = getattr(self._dispatcher, "web_push_client", None)

        if client is None:
            return False

        is_suspended = getattr(client, "is_camera_suspended", None)
        return bool(is_suspended(camera_name)) if callable(is_suspended) else False

    def _trigger_allows(self, decoded: dict[str, Any], camera_name: str) -> bool:
        camera_config = self.config.cameras[camera_name]
        name = decoded.get("name")
        triggers = getattr(camera_config.semantic_search, "triggers", None) or {}
        trigger = triggers.get(name) if isinstance(name, str) else None

        if trigger is None:
            return False

        return "notification" in (getattr(trigger, "actions", None) or [])

    def _route(
        self,
        topic: str,
        camera_config: Any,
        text: str,
        attachment: AttachmentRequest | None,
        camera_name: str | None = None,
    ) -> None:
        camera_routes = getattr(camera_config, "notification_routes", None)
        rules: list[ChannelRouteRule] = resolve_route_rules(
            topic, camera_routes, self.config.notification_channels.routes
        )
        selection = _camera_selection(camera_config)

        if selection is not None:
            rules = [rule for rule in rules if rule.channel in selection]

        for rule in rules:
            request = ChannelActionRequest(
                channel=rule.channel,
                action=rule.action,
                target=rule.target,
                text=text,
                attachment_request=(
                    attachment if rule.action is ChannelAction.send_attachment else None
                ),
                origin="pipeline",
                camera=camera_name,
                event_type=topic,
            )
            self.channel_service.submit(request)

    def _camera_label(self, camera_name: str) -> str:
        camera_config = self.config.cameras.get(camera_name)
        friendly_name = getattr(camera_config, "friendly_name", None)

        if isinstance(friendly_name, str) and friendly_name:
            return friendly_name

        return str(titlecase(camera_name.replace("_", " ")))

    def _text_for(self, topic: str, decoded: dict[str, Any], camera_name: str) -> str:
        label = self._camera_label(camera_name)

        if topic == "reviews":
            return _review_text(decoded, label)

        if topic == "triggers":
            name = str(decoded.get("name", "")).replace("_", " ")
            trigger_type = decoded.get("type")
            score = decoded.get("score")
            text = f"{name} triggered on {label}"

            if trigger_type:
                text = f"{text} ({titlecase(str(trigger_type))})"

            if isinstance(score, (int, float)):
                text = f"{text} with score {score:.2f}"

            return text

        if topic == "watchlist_hit":
            target_name = decoded.get("target_name", "Tracked target")
            kind = decoded.get("kind", "match")
            value = decoded.get("value", "")
            score = decoded.get("score")
            text = f"{target_name} detected on {label}: {titlecase(str(kind))} match {value}"

            if isinstance(score, (int, float)):
                text = f"{text} ({score:.2f})"

            return text

        if topic == "camera_monitoring":
            text = str(decoded.get("message") or decoded.get("reasoning") or "")
            condition = decoded.get("condition")
            prefix = f"{label}: Monitoring Alert"

            if condition:
                prefix = f"{prefix} ({condition})"

            if len(text) > MONITORING_TEXT_LIMIT:
                text = text[: MONITORING_TEXT_LIMIT - 3] + "..."

            return f"{prefix}: {text}" if text else prefix

        return _plain_text(decoded) or topic

    def _attachment_for(
        self, topic: str, decoded: dict[str, Any], camera_name: str
    ) -> AttachmentRequest | None:
        if topic == "reviews":
            after = decoded.get("after") or {}
            thumb_path = after.get("thumb_path")

            if isinstance(thumb_path, str) and thumb_path:
                return AttachmentRequest(
                    kind=ATTACHMENT_KIND_REVIEW_PATH,
                    camera=camera_name,
                    review_thumb_path=thumb_path,
                )

            return None

        if topic in ("triggers", "watchlist_hit"):
            event_id = decoded.get("event_id")

            if isinstance(event_id, str) and event_id:
                return AttachmentRequest(
                    kind=ATTACHMENT_KIND_EVENT,
                    camera=camera_name,
                    event_id=event_id,
                )

        return None


def _decode(payload: Any) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        return payload

    if not isinstance(payload, (str, bytes, bytearray)):
        return None

    try:
        decoded = json.loads(payload)
    except (TypeError, ValueError):
        return None

    return decoded if isinstance(decoded, dict) else None


def _camera_selection(camera_config: Any) -> list[str] | None:
    """Return the channels a camera accepts, or None when it accepts all.

    A notification without a camera context, such as a test notification, is
    never filtered.
    """
    if camera_config is None:
        return None

    notifications = getattr(camera_config, "notifications", None)
    channels = getattr(notifications, "channels", None)
    return list(channels) if channels is not None else None


def _plain_text(payload: Any) -> str:
    if isinstance(payload, str):
        return payload

    if isinstance(payload, (bytes, bytearray)):
        return payload.decode("utf-8", errors="replace")

    return ""


def _review_text(decoded: dict[str, Any], label: str) -> str:
    after: dict[str, Any] = decoded.get("after") or {}
    raw_data = after.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
    objects = [
        obj for obj in (data.get("objects") or []) if "-verified" not in str(obj)
    ]
    labels = sorted(
        {str(obj) for obj in objects}
        | {str(obj) for obj in (data.get("sub_labels") or [])}
        | {str(obj) for obj in (data.get("audio") or [])}
    )
    subject = (
        ", ".join(titlecase(name.replace("_", " ")) for name in labels) or "Activity"
    )
    text = f"{subject} detected on {label}"
    zones = [str(zone) for zone in (data.get("zones") or [])]

    if zones:
        text = f"{text} in {', '.join(titlecase(zone.replace('_', ' ')) for zone in zones)}"

    severity = after.get("severity")

    if severity:
        text = f"{text} ({severity})"

    return text
