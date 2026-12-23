"""Keep configured credential values out of reasons, errors and logs.

The channel layer knows every credential value a channel was configured with,
so it can replace those values before a reason is stored, returned or written
to a log. Senders never log credentials and never put a request URL into the
reason they raise; this module is the second line of defense for everything
else that flows through the delivery chain.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable

CREDENTIAL_PLACEHOLDER = "<redacted credential>"

# Shorter values are too generic to replace safely: a one or two character
# credential would turn unrelated text into placeholders.
MIN_REDACTED_LENGTH = 4

PACKAGE_LOGGER_NAME = "myVision.notification_channels"


class CredentialRedactor:
    """Replace known credential values with a placeholder.

    A redactor is built from the credential values of one channel. Every
    reason, error text and log record of that channel passes through it before
    it is stored or written.
    """

    def __init__(self, values: Iterable[object] = ()) -> None:
        self._lock = threading.Lock()
        self._values: list[str] = []

        for value in values:
            self.add(value)

    def add(self, value: object) -> None:
        """Remember a credential value that must never appear in output."""
        if not isinstance(value, str):
            return

        text = value.strip()

        if len(text) < MIN_REDACTED_LENGTH:
            return

        with self._lock:
            if text in self._values:
                return

            self._values.append(text)
            # longest first, so a value that contains another value is replaced
            # as a whole instead of leaving a suffix behind
            self._values.sort(key=len, reverse=True)

    def scrub(self, text: str) -> str:
        """Return the text with every known credential value replaced."""
        if not text:
            return text

        with self._lock:
            values = list(self._values)

        for value in values:
            if value in text:
                text = text.replace(value, CREDENTIAL_PLACEHOLDER)

        return text

    def scrub_value(self, value: object) -> object:
        """Return a log argument with known credential values replaced."""
        if isinstance(value, str):
            return self.scrub(value)

        return value

    def scrub_reason(self, reason: str | None) -> str | None:
        """Return a readable reason with known credential values replaced."""
        if reason is None:
            return None

        return self.scrub(reason)


class CredentialRedactingFilter(logging.Filter):
    """Log filter that replaces known credential values in a record."""

    def __init__(self, redactor: CredentialRedactor) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._redactor.scrub(record.msg)

        if isinstance(record.args, dict):
            record.args = {
                key: self._redactor.scrub_value(value)
                for key, value in record.args.items()
            }
        elif isinstance(record.args, tuple):
            record.args = tuple(
                self._redactor.scrub_value(value) for value in record.args
            )

        return True


def install_log_redaction(
    redactor: CredentialRedactor,
) -> list[tuple[logging.Logger, CredentialRedactingFilter]]:
    """Attach a redacting filter to the channel layer loggers.

    Filters on a parent logger do not run for records logged by a child logger,
    so the filter is attached to the package logger and to every channel module
    logger that already exists.

    Args:
        redactor: Redactor holding every credential value in use.

    Returns:
        The logger and filter pairs, so the caller can remove them again.
    """
    installed: list[tuple[logging.Logger, CredentialRedactingFilter]] = []
    log_filter = CredentialRedactingFilter(redactor)
    names = [PACKAGE_LOGGER_NAME]

    for name in logging.Logger.manager.loggerDict:
        if name.startswith(f"{PACKAGE_LOGGER_NAME}."):
            names.append(name)

    for name in names:
        logger = logging.getLogger(name)
        logger.addFilter(log_filter)
        installed.append((logger, log_filter))

    return installed


def remove_log_redaction(
    installed: list[tuple[logging.Logger, CredentialRedactingFilter]],
) -> None:
    """Remove filters installed by install_log_redaction."""
    for logger, log_filter in installed:
        logger.removeFilter(log_filter)
