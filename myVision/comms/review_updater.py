"""Facilitates communication between processes."""

import logging

from .zmq_proxy import Publisher, Subscriber

logger = logging.getLogger(__name__)


class ReviewDataPublisher(
    Publisher
):  # update when typing improvement is added Publisher[tuple[str, float]]
    """Publishes review item data."""

    topic_base = "review/"

    def __init__(self, topic: str) -> None:
        super().__init__(topic)

    def publish(self, payload: tuple[str, float], sub_topic: str = "") -> None:
        super().publish(payload, sub_topic)


class ReviewDataSubscriber(Subscriber):
    """Receives review item data."""

    topic_base = "review/"

    def __init__(self, topic: str) -> None:
        super().__init__(topic)


class ReviewResetPublisher(Publisher):
    """Publishes review reset events to the review maintainer."""

    topic_base = "review_reset/"

    def __init__(self) -> None:
        super().__init__()

    def publish(self, payload: dict[str, list[str]], sub_topic: str = "") -> None:
        super().publish(payload, sub_topic)

    def stop(self) -> None:
        """Flush the reset message before closing the socket."""
        self.socket.close(linger=1000)
        self.context.destroy(linger=1000)


class ReviewResetSubscriber(Subscriber):
    """Receives review reset events."""

    topic_base = "review_reset/"

    def __init__(self) -> None:
        super().__init__()


_review_reset_publisher: ReviewResetPublisher | None = None


def get_review_reset_publisher() -> ReviewResetPublisher:
    """Return the process-wide reset publisher.

    The publisher must connect before a reset is published, otherwise ZMQ can
    drop the message while the subscription handshake is still pending.
    """
    global _review_reset_publisher

    if _review_reset_publisher is None:
        _review_reset_publisher = ReviewResetPublisher()

    return _review_reset_publisher


def stop_review_reset_publisher() -> None:
    """Stop the process-wide reset publisher if it was created."""
    global _review_reset_publisher

    if _review_reset_publisher is not None:
        _review_reset_publisher.stop()
        _review_reset_publisher = None


class FastTriageDataPublisher(Publisher):
    """Publishes fast behavior triage results to the review maintainer."""

    topic_base = "fast_triage/"

    def __init__(self) -> None:
        super().__init__()


class FastTriageDataSubscriber(Subscriber):
    """Receives fast behavior triage results."""

    topic_base = "fast_triage/"

    def __init__(self) -> None:
        super().__init__()
