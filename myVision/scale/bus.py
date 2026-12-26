"""Internal event bus contract for local and cluster transports."""

from __future__ import annotations

import fnmatch
import json
import logging
import math
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

logger = logging.getLogger(__name__)


class EventBusError(RuntimeError):
    """Raised when an event bus operation fails."""


class EventBusClosedError(EventBusError):
    """Raised when publishing or subscribing on a closed event bus."""


@dataclass(frozen=True, slots=True)
class BusMessage:
    message_id: str
    topic: str
    payload: Mapping[str, Any]
    key: str | None = None
    sequence: int = 0


class EventBusSubscription(Protocol):
    def close(self) -> None: ...


class EventBus(Protocol):
    """Publish and subscribe boundary using fnmatch-style topic patterns."""

    def publish(
        self,
        topic: str,
        payload: Mapping[str, Any],
        *,
        key: str | None = None,
    ) -> BusMessage: ...

    def subscribe(
        self,
        topic_pattern: str,
        handler: Callable[[BusMessage], None],
    ) -> EventBusSubscription: ...

    def close(self) -> None: ...


_EVENT_BUS_SCHEMA = """
CREATE TABLE IF NOT EXISTS scale_event_bus_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL UNIQUE,
    topic TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    key TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS scale_event_bus_topic_id
    ON scale_event_bus_messages (topic, id);
"""


class _SqliteSubscription:
    def __init__(
        self,
        bus: SqliteEventBus,
        pattern: str,
        handler: Callable[[BusMessage], None],
    ) -> None:
        self._bus = bus
        self._pattern = pattern
        self._handler = handler
        self._stop_event = threading.Event()
        self._closed = False
        self._lock = threading.Lock()
        with bus._lock:
            row = cast(
                sqlite3.Row | None,
                bus._connection.execute(
                    "SELECT COALESCE(MAX(id), 0) AS max_id FROM scale_event_bus_messages"
                ).fetchone(),
            )
            self._last_seen = int(row["max_id"]) if row is not None else 0
        self._thread = threading.Thread(
            target=self._poll_loop,
            name="scale-event-bus-subscriber",
            daemon=True,
        )
        self._thread.start()

    def _poll_loop(self) -> None:
        while not self._stop_event.wait(self._bus.poll_interval):
            try:
                self._deliver_new()
            except sqlite3.Error:
                if not self._stop_event.is_set():
                    logger.exception("SQLite event bus poll failed")

    def _deliver_new(self) -> None:
        with self._bus._lock:
            if self._bus.closed or self._closed:
                return
            rows = cast(
                list[sqlite3.Row],
                self._bus._connection.execute(
                    """
                    SELECT id, message_id, topic, payload_json, key, created_at
                    FROM scale_event_bus_messages
                    WHERE id > ?
                    ORDER BY id
                    """,
                    (self._last_seen,),
                ).fetchall(),
            )
            if not rows:
                return
            self._last_seen = int(rows[-1]["id"])
        for row in rows:
            topic = str(row["topic"])
            if not fnmatch.fnmatchcase(topic, self._pattern):
                continue
            try:
                payload = json.loads(str(row["payload_json"]))
            except ValueError:
                logger.warning("Skipping malformed event bus payload for %s", topic)
                continue
            if not isinstance(payload, Mapping):
                continue
            message = BusMessage(
                message_id=str(row["message_id"]),
                topic=topic,
                payload=payload,
                key=cast(str | None, row["key"]),
                sequence=int(row["id"]),
            )
            try:
                self._handler(message)
            except Exception:
                logger.exception("Event bus handler failed for topic %s", topic)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop_event.set()
        self._bus._remove_subscription(self)
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout=1.0)


class SqliteEventBus:
    """Persistent SQLite event log with cross-replica topic subscriptions.

    The bus stores published events in a shared SQLite file so API and
    WebSocket gateway replicas can observe the same stream without an external
    broker. Topic patterns use ``fnmatch`` shell wildcards.
    """

    def __init__(
        self,
        path: str | Path = ":memory:",
        *,
        clock: Callable[[], float] = time.time,
        poll_interval: float = 0.05,
        max_messages: int = 2000,
    ) -> None:
        if not callable(clock):
            raise EventBusError("clock must be callable")
        if (
            isinstance(poll_interval, bool)
            or not isinstance(poll_interval, (int, float))
            or not math.isfinite(float(poll_interval))
            or float(poll_interval) <= 0
        ):
            raise EventBusError("poll_interval must be finite and positive")
        if (
            isinstance(max_messages, bool)
            or not isinstance(max_messages, int)
            or max_messages < 1
        ):
            raise EventBusError("max_messages must be a positive integer")
        resolved = str(path)
        if resolved != ":memory:" and not resolved.startswith("file:"):
            Path(resolved).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
        self._path = resolved
        self._clock = clock
        self.poll_interval = float(poll_interval)
        self.max_messages = max_messages
        self._lock = threading.RLock()
        self._closed = False
        self._subscriptions: set[_SqliteSubscription] = set()
        self._connection = sqlite3.connect(
            resolved, check_same_thread=False, timeout=5.0, isolation_level=None
        )
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA busy_timeout = 5000")
            self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.execute("PRAGMA synchronous = NORMAL")
            self._connection.executescript(_EVENT_BUS_SCHEMA)

    @property
    def closed(self) -> bool:
        return self._closed

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise EventBusClosedError("event bus is closed")

    def _remove_subscription(self, subscription: _SqliteSubscription) -> None:
        with self._lock:
            self._subscriptions.discard(subscription)

    def publish(
        self,
        topic: str,
        payload: Mapping[str, Any],
        *,
        key: str | None = None,
    ) -> BusMessage:
        if not isinstance(topic, str) or not topic.strip():
            raise EventBusError("topic must be a non-empty string")
        if not isinstance(payload, Mapping):
            raise EventBusError("payload must be a mapping")
        if key is not None and not isinstance(key, str):
            raise EventBusError("key must be a string or None")
        try:
            payload_json = json.dumps(
                dict(payload), separators=(",", ":"), sort_keys=True, allow_nan=False
            )
        except (TypeError, ValueError) as err:
            raise EventBusError("payload must be JSON serializable") from err
        message_id = f"msg-{uuid.uuid4().hex}"
        created_at = float(self._clock())
        with self._lock:
            self._ensure_open_locked()
            cursor = self._connection.execute(
                """
                INSERT INTO scale_event_bus_messages (
                    message_id, topic, payload_json, key, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (message_id, topic, payload_json, key, created_at),
            )
            sequence = int(cursor.lastrowid or 0)
            self._connection.execute(
                "DELETE FROM scale_event_bus_messages WHERE id <= ?",
                (sequence - self.max_messages,),
            )
        return BusMessage(
            message_id=message_id,
            topic=topic,
            payload=json.loads(payload_json),
            key=key,
            sequence=sequence,
        )

    def latest_sequence(self) -> int:
        with self._lock:
            self._ensure_open_locked()
            row = cast(
                sqlite3.Row | None,
                self._connection.execute(
                    "SELECT COALESCE(MAX(id), 0) AS max_id FROM scale_event_bus_messages"
                ).fetchone(),
            )
            return int(row["max_id"]) if row is not None else 0

    def oldest_sequence(self) -> int | None:
        with self._lock:
            self._ensure_open_locked()
            row = cast(
                sqlite3.Row | None,
                self._connection.execute(
                    "SELECT MIN(id) AS min_id FROM scale_event_bus_messages"
                ).fetchone(),
            )
            if row is None or row["min_id"] is None:
                return None
            return int(row["min_id"])

    def messages_after(self, sequence: int, *, limit: int = 1000) -> list[BusMessage]:
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise EventBusError("sequence must be a non-negative integer")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise EventBusError("limit must be a positive integer")
        with self._lock:
            self._ensure_open_locked()
            rows = cast(
                list[sqlite3.Row],
                self._connection.execute(
                    """
                    SELECT id, message_id, topic, payload_json, key
                    FROM scale_event_bus_messages
                    WHERE id > ?
                    ORDER BY id
                    LIMIT ?
                    """,
                    (sequence, limit),
                ).fetchall(),
            )
        messages: list[BusMessage] = []
        for row in rows:
            try:
                payload = json.loads(str(row["payload_json"]))
            except ValueError:
                continue
            if not isinstance(payload, Mapping):
                continue
            messages.append(
                BusMessage(
                    message_id=str(row["message_id"]),
                    topic=str(row["topic"]),
                    payload=payload,
                    key=cast(str | None, row["key"]),
                    sequence=int(row["id"]),
                )
            )
        return messages

    def subscribe(
        self,
        topic_pattern: str,
        handler: Callable[[BusMessage], None],
    ) -> EventBusSubscription:
        if not isinstance(topic_pattern, str) or not topic_pattern:
            raise EventBusError("topic_pattern must be a non-empty string")
        if not callable(handler):
            raise EventBusError("handler must be callable")
        with self._lock:
            self._ensure_open_locked()
            subscription = _SqliteSubscription(self, topic_pattern, handler)
            self._subscriptions.add(subscription)
            return subscription

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            subscriptions = list(self._subscriptions)
            self._subscriptions.clear()
        for subscription in subscriptions:
            subscription.close()
        with self._lock:
            self._connection.close()
