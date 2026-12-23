"""Bounded, process-local cache of references to messages this system sent.

Reply and react may only point at a message this system sent to the same
channel. Every successful send stores the platform message identifier the
channel returned, bucketed per channel and capped at the configured entry
count. A reference that was never stored, was dropped when its bucket filled
up, or belongs to another channel is rejected with a readable reason.

Nothing is persisted: after a restart every reference is unknown, which the
contract allows.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass

from myVision.notification_channels.errors import MessageReferenceError

# The token is "<channel>:<sequence>". The sequence is numeric, so splitting on
# the last separator keeps working for a channel name that contains one.
TOKEN_SEPARATOR = ":"


@dataclass(frozen=True)
class MessageReference:
    """A message this system sent to a channel.

    Attributes:
        token: Opaque token that names this reference in an action request.
        channel: Name of the channel instance the message was sent to.
        platform_message_id: Identifier the platform returned for the message.
        target: Destination inside the channel the message was sent to.
    """

    token: str
    channel: str
    platform_message_id: str
    target: str


class MessageReferenceCache:
    """Per-channel bounded cache of sent message references."""

    def __init__(self, max_entries: int) -> None:
        """Create a cache.

        Args:
            max_entries: Largest number of references kept per channel.

        Raises:
            ValueError: max_entries is smaller than one.
        """
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")

        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: dict[str, OrderedDict[str, MessageReference]] = {}
        self._sequence = 0

    @property
    def max_entries(self) -> int:
        return self._max_entries

    def add(self, channel: str, platform_message_id: str, target: str) -> str:
        """Store a reference to a message that was just sent.

        Args:
            channel: Name of the channel instance.
            platform_message_id: Identifier the platform returned.
            target: Destination the message was sent to.

        Returns:
            The token that names the stored reference.
        """
        with self._lock:
            self._sequence += 1
            token = f"{channel}{TOKEN_SEPARATOR}{self._sequence}"
            bucket = self._entries.setdefault(channel, OrderedDict())
            bucket[token] = MessageReference(
                token=token,
                channel=channel,
                platform_message_id=platform_message_id,
                target=target,
            )

            while len(bucket) > self._max_entries:
                bucket.popitem(last=False)

            return token

    def resolve(self, channel: str, token: str) -> MessageReference:
        """Return the reference a token names for a channel.

        Args:
            channel: Name of the channel instance that wants to use it.
            token: Token from an action request.

        Returns:
            The stored reference.

        Raises:
            MessageReferenceError: The token is empty, belongs to another
                channel, or is unknown or expired for this channel.
        """
        if not isinstance(token, str) or not token:
            raise MessageReferenceError(
                "reply and react require a message reference of a message this "
                "system sent"
            )

        owner, separator, _ = token.rpartition(TOKEN_SEPARATOR)

        if not separator:
            raise MessageReferenceError(
                f"message reference '{token}' is not a reference this system issued"
            )

        if owner != channel:
            raise MessageReferenceError(
                f"message reference '{token}' belongs to channel '{owner}', not to "
                f"channel '{channel}'; a reference may only be used on the channel "
                "that sent the message"
            )

        with self._lock:
            entries = self._entries.get(channel)
            reference = entries.get(token) if entries is not None else None

        if reference is None:
            raise MessageReferenceError(
                f"message reference '{token}' is unknown or expired for channel "
                f"'{channel}'; only messages this system sent and still remembers "
                f"(the newest {self._max_entries} per channel) can be referenced"
            )

        return reference

    def size(self, channel: str) -> int:
        """Return how many references are stored for a channel."""
        with self._lock:
            return len(self._entries.get(channel, {}))

    def clear(self) -> None:
        """Drop every stored reference."""
        with self._lock:
            self._entries.clear()
