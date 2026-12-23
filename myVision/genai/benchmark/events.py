"""Progress events on standard output, human readable output on standard error.

Standard output carries one JSON object per line and nothing else, so a caller
can parse the stream line by line. Every explanation, failure reason and
progress note goes to standard error. A case that fails or times out still
produces its ``test_result`` event, and a run always ends with ``complete``.
"""

from __future__ import annotations

import json
import logging
from typing import Any, TextIO

from myVision.genai.benchmark.redaction import Redactor

logger = logging.getLogger(__name__)

EVENT_READY = "ready"
EVENT_SUITE_START = "suite_start"
EVENT_TEST_RESULT = "test_result"
EVENT_SUITE_END = "suite_end"
EVENT_COMPLETE = "complete"

EVENT_TYPES: tuple[str, ...] = (
    EVENT_READY,
    EVENT_SUITE_START,
    EVENT_TEST_RESULT,
    EVENT_SUITE_END,
    EVENT_COMPLETE,
)

HUMAN_PREFIX = "[genai-benchmark]"


class EventStream:
    """Write machine readable events and human readable notes to two streams."""

    def __init__(
        self, out: TextIO, err: TextIO, redactor: Redactor | None = None
    ) -> None:
        self._out = out
        self._err = err
        self._redactor = redactor or Redactor()

    def emit(self, event: str, **fields: Any) -> None:
        """Write one single line event to standard output.

        Args:
            event: One of :data:`EVENT_TYPES`.
            fields: Event payload fields.
        """
        if event not in EVENT_TYPES:
            raise ValueError(f"unknown benchmark event: {event}")

        payload: dict[str, Any] = {"event": event, **fields}
        line = json.dumps(self._redactor.value(payload), separators=(",", ":"))
        self._out.write(f"{line}\n")
        self._out.flush()

    def human(self, message: str) -> None:
        """Write one human readable line to standard error."""
        self._err.write(f"{HUMAN_PREFIX} {self._redactor.text(message)}\n")
        self._err.flush()

    def ready(self, **fields: Any) -> None:
        self.emit(EVENT_READY, **fields)

    def suite_start(self, **fields: Any) -> None:
        self.emit(EVENT_SUITE_START, **fields)

    def test_result(self, **fields: Any) -> None:
        self.emit(EVENT_TEST_RESULT, **fields)

    def suite_end(self, **fields: Any) -> None:
        self.emit(EVENT_SUITE_END, **fields)

    def complete(self, **fields: Any) -> None:
        self.emit(EVENT_COMPLETE, **fields)


class _RedactingFilter(logging.Filter):
    """Scrub credential values from every log record that reaches a handler."""

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._redactor.text(record.msg)

        if isinstance(record.args, tuple):
            record.args = tuple(self._redactor.value(item) for item in record.args)
        elif isinstance(record.args, dict):
            record.args = self._redactor.value(record.args)

        return True


def install_log_redaction(redactor: Redactor) -> None:
    """Scrub credentials from the root logger, its handlers and the fallback.

    Filters on a logger only see records logged through that logger, so the
    filter is attached to every root handler as well; that covers records
    propagated from provider plugins and third party libraries.
    """
    log_filter = _RedactingFilter(redactor)
    root = logging.getLogger()
    root.addFilter(log_filter)

    for handler in root.handlers:
        handler.addFilter(log_filter)

    if logging.lastResort is not None:
        logging.lastResort.addFilter(log_filter)
