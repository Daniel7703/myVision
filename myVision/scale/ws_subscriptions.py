"""Scoped WebSocket subscriptions with versioned snapshots and replay."""

from __future__ import annotations

import fnmatch
import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from myVision.config import FrigateConfig
from myVision.scale.bus import BusMessage, EventBus

logger = logging.getLogger(__name__)

_MAX_REPLAY_BATCH = 500
_LOCAL_HISTORY_SIZE = 2000
CONFIG_CHANGE_TOPIC = "config_changes"


class SubscriptionError(ValueError):
    """Raised when a subscription request is malformed or not authorized."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class SubscriptionScope:
    """Normalized camera, site, and topic scope for a subscription."""

    cameras: tuple[str, ...] = ()
    sites: tuple[str, ...] = ()
    topics: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, list[str]]:
        return {
            "cameras": list(self.cameras),
            "sites": list(self.sites),
            "topics": list(self.topics),
        }


@dataclass(slots=True)
class _Subscription:
    subscription_id: str
    ws: Any
    scope: SubscriptionScope
    allowed_cameras: frozenset[str] | None
    last_sent_sequence: int = -1


class WebSocketSubscriptionManager:
    """Track scoped subscriptions, send snapshots, and replay missed deltas."""

    def __init__(
        self,
        config: FrigateConfig,
        event_bus: EventBus | None = None,
        *,
        allowed_cameras_provider: Callable[[Any], frozenset[str] | set[str] | None]
        | None = None,
        topic_allowed_provider: Callable[[Any, str], bool] | None = None,
        snapshot_provider: Callable[
            [SubscriptionScope, frozenset[str] | None], Mapping[str, Any]
        ]
        | None = None,
        version_provider: Callable[[], int] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not callable(clock):
            raise SubscriptionError("invalid_configuration", "clock must be callable")
        self._config = config
        self._event_bus = event_bus
        self._allowed_cameras_provider = allowed_cameras_provider
        self._topic_allowed_provider = topic_allowed_provider
        self._snapshot_provider = snapshot_provider
        self._version_provider = version_provider
        self._clock = clock
        self._lock = threading.RLock()
        self._subscriptions: dict[tuple[int, str], _Subscription] = {}
        self._managed_ids: set[int] = set()
        self._closed = False
        self._local_sequence = 0
        self._local_history: deque[BusMessage] = deque(maxlen=_LOCAL_HISTORY_SIZE)

        self._camera_names = frozenset(config.cameras.keys())
        self._camera_sites: dict[str, str | None] = {}
        for camera_name, camera in config.cameras.items():
            site = getattr(camera, "site", None)
            self._camera_sites[camera_name] = (
                site if isinstance(site, str) and site else None
            )
        self._site_cameras: dict[str, set[str]] = {}
        sites = getattr(config, "sites", {})
        if isinstance(sites, Mapping):
            for site_id in sites:
                self._site_cameras.setdefault(str(site_id), set())
        for camera_name, site in self._camera_sites.items():
            if site is not None:
                self._site_cameras.setdefault(site, set()).add(camera_name)

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._subscriptions.clear()
            self._managed_ids.clear()

    def is_managed(self, ws: Any) -> bool:
        with self._lock:
            return id(ws) in self._managed_ids

    def active_subscription_count(self) -> int:
        with self._lock:
            return len(self._subscriptions)

    def handle_message(self, ws: Any, message: Mapping[str, Any]) -> bool:
        """Handle a subscription protocol message.

        Returns True when the message was handled as a subscription request and
        False when it should follow the legacy topic payload path.
        """
        if self._closed:
            return False
        message_type = message.get("type")
        if message_type == "unsubscribe":
            with self._lock:
                self._managed_ids.add(id(ws))
            subscription_id = message.get("subscription_id")
            if not isinstance(subscription_id, str) or not subscription_id.strip():
                self._send_error(
                    ws, None, "invalid_request", "subscription_id must be a string"
                )
                return True
            removed = self._remove_subscription(ws, subscription_id.strip())
            if not removed:
                self._send_error(
                    ws,
                    subscription_id.strip(),
                    "unknown_subscription",
                    "subscription does not exist",
                )
                return True
            self._send(
                ws,
                {
                    "type": "unsubscribed",
                    "subscription_id": subscription_id.strip(),
                    "cursor": self._latest_sequence(),
                },
            )
            return True
        if message_type != "subscribe":
            return False

        with self._lock:
            self._managed_ids.add(id(ws))
        raw_subscription_id = message.get("subscription_id")
        if not isinstance(raw_subscription_id, str) or not raw_subscription_id.strip():
            self._send_error(
                ws, None, "invalid_request", "subscription_id must be a string"
            )
            return True
        subscription_id = raw_subscription_id.strip()
        try:
            scope = self._parse_scope(message.get("scope"))
            cursor = self._parse_cursor(message.get("cursor"))
            allowed_cameras = self._allowed_cameras(ws)
            self._authorize_scope(scope, allowed_cameras)
        except SubscriptionError as err:
            self._send_error(ws, subscription_id, err.code, str(err))
            return True
        except Exception:
            logger.exception("Failed to validate websocket subscription")
            self._send_error(
                ws,
                subscription_id,
                "invalid_request",
                "unable to validate subscription",
            )
            return True
        self._subscribe(ws, subscription_id, scope, cursor, allowed_cameras)
        return True

    def _send_error(
        self,
        ws: Any,
        subscription_id: str | None,
        code: str,
        message: str,
    ) -> None:
        self._send(
            ws,
            {
                "type": "error",
                "subscription_id": subscription_id,
                "code": code,
                "message": message,
            },
        )

    def _send(self, ws: Any, message: Mapping[str, Any]) -> None:
        try:
            encoded = json.dumps(dict(message), separators=(",", ":"))
            ws.send(encoded)
        except Exception:
            logger.debug("Failed to send websocket subscription message", exc_info=True)

    def _parse_scope(self, raw_scope: Any) -> SubscriptionScope:
        if not isinstance(raw_scope, Mapping):
            raise SubscriptionError("invalid_scope", "scope must be an object")
        cameras = self._parse_string_list(raw_scope.get("cameras"), "cameras")
        sites = self._parse_string_list(raw_scope.get("sites"), "sites")
        topics = self._parse_string_list(raw_scope.get("topics"), "topics")
        unknown_cameras = sorted(
            camera for camera in cameras if camera not in self._camera_names
        )
        if unknown_cameras:
            raise SubscriptionError(
                "invalid_scope",
                f"unknown cameras: {', '.join(unknown_cameras)}",
            )
        unknown_sites = sorted(site for site in sites if site not in self._site_cameras)
        if unknown_sites:
            raise SubscriptionError(
                "invalid_scope",
                f"unknown sites: {', '.join(unknown_sites)}",
            )
        if not cameras and not sites and not topics:
            raise SubscriptionError(
                "invalid_scope",
                "scope must include cameras, sites, or topics",
            )
        return SubscriptionScope(
            cameras=tuple(sorted(cameras)),
            sites=tuple(sorted(sites)),
            topics=tuple(topics),
        )

    @staticmethod
    def _parse_string_list(value: Any, field_name: str) -> tuple[str, ...]:
        if value is None:
            return ()
        if not isinstance(value, (list, tuple, set, frozenset)):
            raise SubscriptionError(
                "invalid_scope", f"{field_name} must be a list of strings"
            )
        values: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise SubscriptionError(
                    "invalid_scope",
                    f"{field_name} must contain non-empty strings",
                )
            cleaned = item.strip()
            if cleaned not in values:
                values.append(cleaned)
        return tuple(values)

    @staticmethod
    def _parse_cursor(value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SubscriptionError(
                "invalid_request", "cursor must be a non-negative integer"
            )
        return value

    def _allowed_cameras(self, ws: Any) -> frozenset[str] | None:
        if self._allowed_cameras_provider is None:
            return None
        allowed = self._allowed_cameras_provider(ws)
        if allowed is None:
            return None
        return frozenset(str(camera) for camera in allowed)

    def _authorize_scope(
        self,
        scope: SubscriptionScope,
        allowed_cameras: frozenset[str] | None,
    ) -> None:
        if allowed_cameras is None:
            return
        unauthorized = sorted(
            camera for camera in scope.cameras if camera not in allowed_cameras
        )
        if unauthorized:
            raise SubscriptionError(
                "forbidden",
                f"not authorized for cameras: {', '.join(unauthorized)}",
            )
        for site in scope.sites:
            site_cameras = self._site_cameras.get(site, set())
            if not site_cameras.intersection(allowed_cameras):
                raise SubscriptionError(
                    "forbidden",
                    f"not authorized for site: {site}",
                )

    def _remove_subscription(self, ws: Any, subscription_id: str) -> bool:
        with self._lock:
            key = (id(ws), subscription_id)
            if key not in self._subscriptions:
                return False
            del self._subscriptions[key]
            return True

    def remove_connection(self, ws: Any) -> None:
        ws_id = id(ws)
        with self._lock:
            for key in [key for key in self._subscriptions if key[0] == ws_id]:
                del self._subscriptions[key]
            self._managed_ids.discard(ws_id)

    def _topic_allowed(self, ws: Any, topic: str) -> bool:
        if self._topic_allowed_provider is None:
            return True
        try:
            return bool(self._topic_allowed_provider(ws, topic))
        except Exception:
            logger.exception("Failed checking websocket subscription topic access")
            return False

    def _latest_sequence(self) -> int:
        if self._event_bus is not None:
            latest = getattr(self._event_bus, "latest_sequence", None)
            if callable(latest):
                try:
                    value = latest()
                except Exception:
                    logger.exception("Failed to read event bus latest sequence")
                else:
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        return max(0, int(value))
            return self._local_sequence
        return self._local_sequence

    def _oldest_sequence(self) -> int | None:
        if self._event_bus is not None:
            oldest = getattr(self._event_bus, "oldest_sequence", None)
            if callable(oldest):
                try:
                    value = oldest()
                except Exception:
                    logger.exception("Failed to read event bus oldest sequence")
                    return None
                if value is None:
                    return None
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return int(value)
            return self._local_history[0].sequence if self._local_history else None
        return self._local_history[0].sequence if self._local_history else None

    def _messages_after(self, sequence: int, limit: int) -> list[BusMessage]:
        if self._event_bus is not None:
            messages_after = getattr(self._event_bus, "messages_after", None)
            if callable(messages_after):
                try:
                    raw_messages = messages_after(sequence, limit=limit)
                except Exception:
                    logger.exception("Failed to read event bus replay messages")
                    return []
                if isinstance(raw_messages, (list, tuple)):
                    return [
                        message
                        for message in raw_messages
                        if isinstance(message, BusMessage)
                    ]
            return []
        return [
            message
            for message in list(self._local_history)
            if message.sequence > sequence
        ][:limit]

    def _replay_messages(
        self, client_cursor: int, snapshot_cursor: int
    ) -> list[BusMessage]:
        if client_cursor >= snapshot_cursor:
            return []
        messages: list[BusMessage] = []
        cursor = client_cursor
        while cursor < snapshot_cursor:
            batch = self._messages_after(cursor, _MAX_REPLAY_BATCH)
            if not batch:
                break
            progressed = False
            for message in batch:
                if message.sequence > snapshot_cursor:
                    return messages
                if message.sequence <= cursor:
                    continue
                messages.append(message)
                cursor = message.sequence
                progressed = True
            if not progressed or len(batch) < _MAX_REPLAY_BATCH:
                break
        return messages

    @staticmethod
    def _decode_value(value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped[:1] in "{[":
                try:
                    return json.loads(stripped)
                except ValueError:
                    return value
        return value

    @staticmethod
    def _actual_payload(raw_payload: Mapping[str, Any]) -> Any:
        if set(raw_payload.keys()) == {"payload"}:
            return raw_payload.get("payload")
        return dict(raw_payload)

    def _find_context(self, value: Any, depth: int) -> tuple[str | None, str | None]:
        if depth > 3:
            return (None, None)
        if isinstance(value, str):
            decoded = self._decode_value(value)
            if decoded is not value:
                return self._find_context(decoded, depth + 1)
            return (None, None)
        if isinstance(value, Mapping):
            camera: str | None = None
            site: str | None = None
            for key in ("camera", "camera_id", "cameraId"):
                candidate = value.get(key)
                if isinstance(candidate, str) and candidate:
                    camera = candidate
                    break
            for key in ("site", "site_id", "siteId"):
                candidate = value.get(key)
                if isinstance(candidate, str) and candidate:
                    site = candidate
                    break
            if camera is not None and site is not None:
                return (camera, site)
            for key in ("after", "before", "data", "payload", "event", "state"):
                nested = value.get(key)
                if isinstance(nested, (Mapping, list, str)):
                    nested_camera, nested_site = self._find_context(nested, depth + 1)
                    camera = camera or nested_camera
                    site = site or nested_site
                    if camera is not None and site is not None:
                        break
            return (camera, site)
        if isinstance(value, list):
            for item in value[:5]:
                camera, site = self._find_context(item, depth + 1)
                if camera is not None or site is not None:
                    return (camera, site)
        return (None, None)

    def _extract_context(
        self,
        topic: str,
        raw_payload: Mapping[str, Any],
        key: str | None,
    ) -> tuple[str | None, str | None]:
        camera: str | None = None
        site: str | None = None
        parts = topic.split("/")
        if parts and parts[0] in self._camera_names:
            camera = parts[0]
        actual_payload = self._actual_payload(raw_payload)
        payload_camera, payload_site = self._find_context(actual_payload, 0)
        camera = camera or payload_camera
        site = payload_site
        if camera is None and key in self._camera_names:
            camera = key
        if site is None and camera is not None:
            site = self._camera_sites.get(camera)
        return (camera, site)

    def _matches(self, subscription: _Subscription, message: BusMessage) -> bool:
        scope = subscription.scope
        if not self._topic_allowed(subscription.ws, message.topic):
            return False
        if scope.topics and not any(
            fnmatch.fnmatchcase(message.topic, pattern) for pattern in scope.topics
        ):
            return False
        camera, site = self._extract_context(
            message.topic, message.payload, message.key
        )
        allowed = subscription.allowed_cameras
        if allowed is not None:
            if camera is not None and camera not in allowed:
                return False
            if (
                camera is None
                and site is not None
                and not self._site_cameras.get(site, set()).intersection(allowed)
            ):
                return False
        if (
            scope.cameras
            and camera is None
            and site is not None
            and message.topic == CONFIG_CHANGE_TOPIC
        ):
            if not any(
                self._camera_sites.get(subscribed_camera) == site
                for subscribed_camera in scope.cameras
            ):
                return False
        elif scope.cameras and (camera is None or camera not in scope.cameras):
            if not (
                message.topic == CONFIG_CHANGE_TOPIC and camera is None and site is None
            ):
                return False
        if scope.sites:
            if site is None or site not in scope.sites:
                if not (
                    message.topic == CONFIG_CHANGE_TOPIC
                    and camera is None
                    and site is None
                ):
                    return False
        return True

    def _snapshot_data(
        self,
        scope: SubscriptionScope,
        allowed_cameras: frozenset[str] | None,
    ) -> dict[str, Any]:
        if self._snapshot_provider is not None:
            return dict(self._snapshot_provider(scope, allowed_cameras))
        candidates = set(self._camera_names)
        if allowed_cameras is not None:
            candidates.intersection_update(allowed_cameras)
        if scope.cameras:
            candidates.intersection_update(scope.cameras)
        if scope.sites:
            candidates = {
                camera
                for camera in candidates
                if self._camera_sites.get(camera) in scope.sites
            }
        if not scope.cameras and not scope.sites:
            camera_ids: list[str] = []
        else:
            camera_ids = sorted(candidates)
        if scope.sites:
            site_ids = sorted(scope.sites)
        elif scope.cameras:
            site_ids = sorted(
                {
                    site
                    for camera in camera_ids
                    if (site := self._camera_sites.get(camera)) is not None
                }
            )
        else:
            site_ids = []
        return {
            "cameras": {
                camera: {"site": self._camera_sites.get(camera)}
                for camera in camera_ids
            },
            "sites": site_ids,
        }

    def _build_delta(
        self,
        subscription: _Subscription,
        message: BusMessage,
        *,
        replayed: bool,
    ) -> dict[str, Any]:
        camera, site = self._extract_context(
            message.topic, message.payload, message.key
        )
        return {
            "type": "delta",
            "subscription_id": subscription.subscription_id,
            "topic": message.topic,
            "payload": self._actual_payload(message.payload),
            "sequence": message.sequence,
            "cursor": message.sequence,
            "camera_id": camera,
            "site_id": site,
            "replayed": replayed,
        }

    def _subscribe(
        self,
        ws: Any,
        subscription_id: str,
        scope: SubscriptionScope,
        client_cursor: int | None,
        allowed_cameras: frozenset[str] | None,
    ) -> None:
        with self._lock:
            key = (id(ws), subscription_id)
            self._subscriptions.pop(key, None)
            snapshot_cursor = self._latest_sequence()
            oldest_cursor = self._oldest_sequence()
            replay_gap = (
                client_cursor is not None
                and oldest_cursor is not None
                and oldest_cursor > 0
                and client_cursor < oldest_cursor - 1
            )
            version = (
                self._version_provider()
                if self._version_provider is not None
                else snapshot_cursor
            )
            subscription = _Subscription(
                subscription_id=subscription_id,
                ws=ws,
                scope=scope,
                allowed_cameras=allowed_cameras,
                last_sent_sequence=-1,
            )
            self._send(
                ws,
                {
                    "type": "snapshot",
                    "subscription_id": subscription_id,
                    "version": version,
                    "cursor": snapshot_cursor,
                    "scope": scope.as_dict(),
                    "data": self._snapshot_data(scope, allowed_cameras),
                    "replay_gap": replay_gap,
                },
            )
            if client_cursor is not None:
                for replay_message in self._replay_messages(
                    client_cursor, snapshot_cursor
                ):
                    if not self._matches(subscription, replay_message):
                        continue
                    self._send(
                        ws,
                        self._build_delta(subscription, replay_message, replayed=True),
                    )
            subscription.last_sent_sequence = max(
                snapshot_cursor,
                client_cursor if client_cursor is not None else -1,
            )
            self._subscriptions[key] = subscription

    def handle_bus_message(self, message: BusMessage) -> None:
        with self._lock:
            if self._closed:
                return
            for subscription in list(self._subscriptions.values()):
                if message.sequence <= subscription.last_sent_sequence:
                    continue
                if not self._matches(subscription, message):
                    continue
                subscription.last_sent_sequence = message.sequence
                self._send(
                    subscription.ws,
                    self._build_delta(subscription, message, replayed=False),
                )

    def handle_local_event(
        self,
        topic: str,
        payload: Any,
        *,
        key: str | None = None,
    ) -> BusMessage:
        if self._event_bus is not None:
            message = self._event_bus.publish(topic, {"payload": payload}, key=key)
            return message
        with self._lock:
            self._local_sequence += 1
            message = BusMessage(
                message_id=f"local-{self._local_sequence}",
                topic=topic,
                payload={"payload": payload},
                key=key,
                sequence=self._local_sequence,
            )
            self._local_history.append(message)
        self.handle_bus_message(message)
        return message
