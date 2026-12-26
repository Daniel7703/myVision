"""Shared fakes for the notification channel tests.

Nothing here touches the network: a fake sender records the actions it was
asked to perform and answers with a canned outcome, and a fake polling session
answers the inbound receiver from a script. Worker threads are always stopped by
the tests that start them.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import Any

from myVision.config.notification_channels import NotificationChannelsConfig
from myVision.notification_channels.actions import ChannelAction
from myVision.notification_channels.errors import ChannelSendError
from myVision.notification_channels.senders import OutgoingAction, SendOutcome
from myVision.notification_channels.service import ChannelService

DEFAULT_PLATFORM_MESSAGE_ID = "1000"

# Seconds a fake poll waits when the script holds nothing, so a receiver that
# polls an empty script does not spin.
IDLE_POLL_SECONDS = 0.02


class FakeSender:
    """Sender that records actions instead of talking to a platform."""

    def __init__(
        self, kind_name: str = "fake", credentials: Mapping[str, Any] = ()
    ) -> None:
        self.kind_name = kind_name
        self.credentials = dict(credentials)
        self.calls: list[OutgoingAction] = []
        self.failures_remaining = 0
        self.failure_reason = "fake platform failure"
        self.failure_permanent = False
        self.unexpected_error: Exception | None = None
        self.platform_message_id = DEFAULT_PLATFORM_MESSAGE_ID
        self.block: threading.Event | None = None
        self.entered: threading.Event = threading.Event()
        self.closed = False
        self._lock = threading.Lock()

    def perform(self, action: OutgoingAction) -> SendOutcome:
        with self._lock:
            self.calls.append(action)
            failures_remaining = self.failures_remaining

            if failures_remaining > 0:
                self.failures_remaining -= 1

        self.entered.set()

        if self.block is not None:
            self.block.wait(timeout=10)

        if self.unexpected_error is not None:
            raise self.unexpected_error

        if failures_remaining > 0:
            raise ChannelSendError(
                self.failure_reason, permanent=self.failure_permanent
            )

        return SendOutcome(
            platform_message_id=self.platform_message_id,
            target=action.target or "default-target",
        )

    def close(self) -> None:
        self.closed = True

    @property
    def call_count(self) -> int:
        with self._lock:
            return len(self.calls)

    @property
    def actions(self) -> list[ChannelAction]:
        with self._lock:
            return [call.action for call in self.calls]

    def release(self) -> None:
        """Let a blocked send finish."""
        if self.block is not None:
            self.block.set()


class FakeSenderFactory:
    """Builds fake senders and keeps them reachable by channel kind."""

    def __init__(self, senders: Mapping[str, FakeSender] | None = None) -> None:
        self.senders: dict[str, FakeSender] = dict(senders or {})
        self.created: list[FakeSender] = []

    def __call__(self, kind: Any, credentials: Mapping[str, Any]) -> FakeSender:
        sender = self.senders.get(kind.name)

        if sender is None:
            sender = FakeSender(kind.name, credentials)
            self.senders[kind.name] = sender

        self.created.append(sender)
        return sender

    def for_kind(self, kind_name: str) -> FakeSender:
        return self.senders[kind_name]


class FakePollResponse:
    """Response of a fake getUpdates call.

    Attributes:
        status_code: Status the platform answers with.
        payload: Body the response returns, or an exception its ``json()``
            raises.
    """

    def __init__(self, status_code: int = 200, payload: Any = None) -> None:
        self.status_code = status_code
        self.payload = {"ok": True, "result": []} if payload is None else payload

    def json(self) -> Any:
        if isinstance(self.payload, Exception):
            raise self.payload

        return self.payload


class FakePollSession:
    """Session that answers an inbound poll from a script instead of a network.

    Attributes:
        calls: Every request the receiver made, with its parameters.
        timestamps: Monotonic time of every request.
        responses: Scripted answers, each a response or an exception to raise.
        failure: Exception every unscripted poll raises, None for an empty poll.
    """

    def __init__(self, failure: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.timestamps: list[float] = []
        self.responses: list[Any] = []
        self.failure = failure
        self.closed = False
        self._lock = threading.Lock()

    def script(self, *responses: Any) -> None:
        """Queue answers, each a response or an exception the poll raises."""
        with self._lock:
            self.responses.extend(responses)

    def request(self, method: str, url: str, **kwargs: Any) -> FakePollResponse:
        with self._lock:
            self.calls.append({"method": method, "url": url, **kwargs})
            self.timestamps.append(time.monotonic())
            scripted = self.responses.pop(0) if self.responses else None

        if scripted is None:
            if self.failure is not None:
                raise self.failure

            # an empty long poll, so an idle receiver does not spin
            time.sleep(IDLE_POLL_SECONDS)
            return FakePollResponse()

        if isinstance(scripted, Exception):
            raise scripted

        return scripted

    def close(self) -> None:
        self.closed = True

    @property
    def offsets(self) -> list[int]:
        with self._lock:
            return [call["params"]["offset"] for call in self.calls]


class FakePollSessionFactory:
    """Builds fake polling sessions and keeps them reachable."""

    def __init__(self, session: FakePollSession | None = None) -> None:
        self.session = session or FakePollSession()
        self.created: list[FakePollSession] = []

    def __call__(self) -> FakePollSession:
        self.created.append(self.session)
        return self.session


def build_channels_config(
    channels: Mapping[str, Any], routes: Mapping[str, Any] | None = None
) -> NotificationChannelsConfig:
    """Build a notification_channels section from plain mappings."""
    return NotificationChannelsConfig(
        **{"channels": dict(channels), "routes": dict(routes or {})}
    )


def build_config(
    channels: Mapping[str, Any] | None = None,
    routes: Mapping[str, Any] | None = None,
) -> SimpleNamespace:
    """Build a minimal config stand-in for the channel layer."""
    return SimpleNamespace(
        notification_channels=build_channels_config(channels or {}, routes)
    )


def build_service(
    channels: Mapping[str, Any],
    routes: Mapping[str, Any] | None = None,
    *,
    sender_factory: FakeSenderFactory | None = None,
    config: Any = None,
    **kwargs: Any,
) -> tuple[ChannelService, FakeSenderFactory]:
    """Build a channel service with fake senders.

    Returns:
        The service and the factory holding the fake senders.
    """
    factory = sender_factory or FakeSenderFactory()
    service = ChannelService(
        config or build_config(channels, routes),
        sender_factory=factory,
        **kwargs,
    )
    return service, factory


def wait_for(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    """Wait until a predicate holds.

    Args:
        predicate: Condition to poll.
        timeout: Longest time to wait in seconds.

    Returns:
        Whether the predicate held within the timeout.
    """
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if predicate():
            return True

        time.sleep(0.01)

    return predicate()
