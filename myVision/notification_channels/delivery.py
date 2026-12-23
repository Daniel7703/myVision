"""Per-channel delivery: a bounded queue, a worker thread and bounded retries.

Each enabled channel owns one worker thread and one bounded set of pending
deliveries. Submitting only enqueues and returns, so a slow or failing channel
never blocks the publisher, another channel, detection or recording. A failed
send is retried without blocking the worker: the delivery waits in a delayed
set until its backoff expires, and it enters the failed terminal state once the
configured attempt limit is used up.

Delivery state and failure reasons live in memory only. Nothing is persisted
and nothing is replayed after a restart.
"""

from __future__ import annotations

import heapq
import itertools
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from myVision.notification_channels.actions import (
    ChannelAction,
    ChannelActionRequest,
    ChannelActionResult,
    DeliveryState,
)
from myVision.notification_channels.errors import ChannelSendError
from myVision.notification_channels.redaction import CredentialRedactor
from myVision.notification_channels.references import MessageReferenceCache
from myVision.notification_channels.senders import (
    ChannelSender,
    OutgoingAction,
)

logger = logging.getLogger(__name__)

DEFAULT_HISTORY_SIZE = 50

# How many recent deliveries the status of a channel reports.
STATUS_HISTORY_SIZE = 10


class DeliveryIds:
    """Hands out readable delivery identifiers that are unique per process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counter = itertools.count(1)

    def next(self, channel: str) -> str:
        with self._lock:
            return f"{channel}-{next(self._counter)}"


@dataclass
class DeliveryRecord:
    """Readable state of a single delivery.

    Attributes:
        delivery_id: Identifier of the delivery.
        channel: Name of the channel instance.
        action: Action the delivery performs.
        state: Readable delivery state.
        attempts: Number of send attempts made so far.
        reason: Readable reason when the delivery was rejected or failed.
        target: Destination inside the channel.
        event_type: Notification topic the delivery was built from.
        origin: "pipeline" for notifications, "admin" for the admin entry.
        camera: Camera the notification came from.
        message_reference: Token that references the sent message.
        created_at: Wall clock time the delivery was created.
        updated_at: Wall clock time the state last changed.
    """

    delivery_id: str
    channel: str
    action: ChannelAction
    state: DeliveryState
    attempts: int = 0
    reason: str | None = None
    target: str = ""
    event_type: str | None = None
    origin: str = "pipeline"
    camera: str | None = None
    message_reference: str | None = None
    created_at: float = 0.0
    updated_at: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "delivery_id": self.delivery_id,
            "channel": self.channel,
            "action": self.action.value,
            "state": self.state.value,
            "attempts": self.attempts,
            "reason": self.reason,
            "target": self.target,
            "event_type": self.event_type,
            "origin": self.origin,
            "camera": self.camera,
            "message_reference": self.message_reference,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def delivery_status(
    history: deque[DeliveryRecord],
    *,
    pending: int,
    queue_size: int,
    max_attempts: int,
    retry_backoff_seconds: float,
    max_backoff_seconds: float,
) -> dict[str, Any]:
    """Return the readable queue and delivery state of a channel."""
    records = list(history)
    return {
        "pending": pending,
        "queue_size": queue_size,
        "max_attempts": max_attempts,
        "retry_backoff_seconds": retry_backoff_seconds,
        "max_backoff_seconds": max_backoff_seconds,
        "last_delivery": records[-1].as_dict() if records else None,
        "recent_deliveries": [
            record.as_dict() for record in records[-STATUS_HISTORY_SIZE:]
        ],
    }


class ChannelWorker:
    """Bounded queue and worker thread of a single channel."""

    def __init__(
        self,
        name: str,
        sender: ChannelSender,
        *,
        max_attempts: int,
        queue_size: int,
        retry_backoff_seconds: float,
        max_backoff_seconds: float,
        reference_cache: MessageReferenceCache,
        redactor: CredentialRedactor,
        history: deque[DeliveryRecord],
        delivery_ids: DeliveryIds,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the worker of one channel.

        Args:
            name: Name of the channel instance.
            sender: Sender that performs the actions.
            max_attempts: Largest number of send attempts for one delivery.
            queue_size: Largest number of pending deliveries.
            retry_backoff_seconds: Wait before the second attempt.
            max_backoff_seconds: Upper bound for the wait between attempts.
            reference_cache: Cache of sent message references.
            redactor: Redactor for reasons and log records of this channel.
            history: Bounded record history shared with the channel status.
            delivery_ids: Identifier factory shared with the channel layer.
            clock: Monotonic clock used for retry scheduling.
        """
        self._name = name
        self._sender = sender
        self._max_attempts = max_attempts
        self._queue_size = queue_size
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_backoff_seconds = max_backoff_seconds
        self._reference_cache = reference_cache
        self._redactor = redactor
        self._history = history
        self._delivery_ids = delivery_ids
        self._clock = clock
        self._condition = threading.Condition()
        self._ready: deque[tuple[DeliveryRecord, OutgoingAction]] = deque()
        self._delayed: list[
            tuple[float, int, tuple[DeliveryRecord, OutgoingAction]]
        ] = []
        self._in_flight = 0
        self._stopping = False
        self._thread: threading.Thread | None = None
        self._sequence = itertools.count(1)

    @property
    def name(self) -> str:
        return self._name

    def start(self) -> None:
        """Start the worker thread if it is not running yet."""
        with self._condition:
            if self._thread is not None or self._stopping:
                return

            self._thread = threading.Thread(
                target=self._run,
                name=f"notification-channel-{self._name}",
                daemon=True,
            )
            self._thread.start()

    def submit(
        self, request: ChannelActionRequest, outgoing: OutgoingAction
    ) -> ChannelActionResult:
        """Enqueue a delivery and return without waiting for the send.

        Args:
            request: The action request the delivery was built from.
            outgoing: The prepared action the sender performs.

        Returns:
            The result of the submission. A rejected delivery carries a
            readable reason and no send is attempted.
        """
        now = time.time()
        record = DeliveryRecord(
            delivery_id=self._delivery_ids.next(self._name),
            channel=self._name,
            action=request.action,
            state=DeliveryState.queued,
            target=outgoing.target,
            event_type=request.event_type,
            origin=request.origin,
            camera=request.camera,
            created_at=now,
            updated_at=now,
        )

        with self._condition:
            reason: str | None = None

            if self._stopping:
                reason = (
                    f"channel '{self._name}' is stopping, so the delivery was rejected"
                )
            elif self._pending_locked() >= self._queue_size:
                reason = (
                    f"channel '{self._name}' queue is full ({self._queue_size} pending "
                    "deliveries), so the delivery was rejected"
                )

            if reason is not None:
                record.state = DeliveryState.failed
                record.reason = reason
                self._history.append(record)
                logger.warning("Channel %s rejected a delivery: %s", self._name, reason)
                return ChannelActionResult(
                    accepted=False,
                    state=DeliveryState.failed,
                    reason=reason,
                    delivery_id=record.delivery_id,
                )

            self._history.append(record)
            self._ready.append((record, outgoing))
            self._condition.notify_all()

        return ChannelActionResult(
            accepted=True,
            state=DeliveryState.queued,
            delivery_id=record.delivery_id,
        )

    def stop(self, timeout: float | None = 5.0) -> None:
        """Stop the worker thread and release the sender.

        Args:
            timeout: Longest time to wait for the thread to finish.
        """
        with self._condition:
            self._stopping = True
            self._condition.notify_all()

        thread, self._thread = self._thread, None

        if thread is not None:
            thread.join(timeout)

        close = getattr(self._sender, "close", None)

        if callable(close):
            close()

    def wait_idle(self, timeout: float) -> bool:
        """Wait until no delivery of this channel is pending.

        Args:
            timeout: Longest time to wait in seconds.

        Returns:
            Whether the channel became idle within the timeout.
        """
        deadline = self._clock() + timeout

        with self._condition:
            while self._pending_locked() > 0:
                remaining = deadline - self._clock()

                if remaining <= 0:
                    return False

                self._condition.wait(timeout=remaining)

            return True

    def status(self) -> dict[str, Any]:
        """Return the readable queue and delivery state of this channel."""
        with self._condition:
            return delivery_status(
                self._history,
                pending=self._pending_locked(),
                queue_size=self._queue_size,
                max_attempts=self._max_attempts,
                retry_backoff_seconds=self._retry_backoff_seconds,
                max_backoff_seconds=self._max_backoff_seconds,
            )

    def _pending_locked(self) -> int:
        return len(self._ready) + len(self._delayed) + self._in_flight

    def _next_locked(self) -> tuple[DeliveryRecord, OutgoingAction] | None:
        while True:
            if self._stopping:
                return None

            if self._ready:
                return self._ready.popleft()

            if self._delayed:
                due = self._delayed[0][0]
                now = self._clock()

                if due <= now:
                    _, _, item = heapq.heappop(self._delayed)
                    return item

                self._condition.wait(timeout=due - now)
                continue

            self._condition.wait()

    def _run(self) -> None:
        while True:
            with self._condition:
                item = self._next_locked()

                if item is None:
                    return

                record, outgoing = item
                self._in_flight += 1

            try:
                self._attempt(record, outgoing)
            finally:
                with self._condition:
                    self._in_flight -= 1
                    self._condition.notify_all()

    def _attempt(self, record: DeliveryRecord, outgoing: OutgoingAction) -> None:
        with self._condition:
            record.attempts += 1
            attempts = record.attempts

        try:
            outcome = self._sender.perform(outgoing)
        except ChannelSendError as err:
            self._handle_failure(record, outgoing, err.reason, attempts)
            return
        except Exception as err:
            # a background task: a sender bug must not take the worker thread
            # down and must not leak the sender's own error text
            self._handle_failure(
                record,
                outgoing,
                f"unexpected sender error: {type(err).__name__}",
                attempts,
            )
            return

        token: str | None = None

        if outcome.platform_message_id:
            token = self._reference_cache.add(
                self._name, outcome.platform_message_id, outcome.target
            )

        with self._condition:
            record.state = DeliveryState.sent
            record.reason = None
            record.message_reference = token
            record.updated_at = time.time()

        logger.debug(
            "Channel %s sent delivery %s after %s attempt(s)",
            self._name,
            record.delivery_id,
            attempts,
        )

    def _handle_failure(
        self,
        record: DeliveryRecord,
        outgoing: OutgoingAction,
        reason: str,
        attempts: int,
    ) -> None:
        scrubbed = self._redactor.scrub(reason)
        exhausted = attempts >= self._max_attempts

        with self._condition:
            record.reason = scrubbed
            record.updated_at = time.time()

            if exhausted:
                record.state = DeliveryState.failed
            else:
                record.state = DeliveryState.retrying
                delay = min(
                    self._retry_backoff_seconds * (2 ** (attempts - 1)),
                    self._max_backoff_seconds,
                )
                heapq.heappush(
                    self._delayed,
                    (
                        self._clock() + delay,
                        next(self._sequence),
                        (record, outgoing),
                    ),
                )

            self._condition.notify_all()

        if exhausted:
            logger.warning(
                "Channel %s delivery %s failed after %s attempt(s): %s",
                self._name,
                record.delivery_id,
                attempts,
                scrubbed,
            )
        else:
            logger.debug(
                "Channel %s delivery %s will retry after attempt %s: %s",
                self._name,
                record.delivery_id,
                attempts,
                scrubbed,
            )
