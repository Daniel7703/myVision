"""Credential and payload scrubbing for benchmark artifacts and logs.

Nothing the runner writes (results, report, stderr, log records) may contain a
configured credential, an authorization header, or a URL that embeds one. The
scrubber works on the resolved credential values collected while parsing the
explicit configuration, plus generic authorization patterns, so a provider that
echoes a key into an error message cannot leak it into an artifact.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

REDACTED = "[redacted]"

_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(authorization|proxy-authorization)\s*[:=]\s*(?:bearer\s+)?[^\s,;\"']+"
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")
_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|secret|password)"
    r"\s*[:=]\s*[\"']?[^\s,;\"']+"
)
_URL_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^\s/:@]+):([^\s/@]+)@")


def sanitize_endpoint(url: str | None) -> str | None:
    """Return an endpoint safe to record: no userinfo, no query, no fragment.

    A base URL can carry a credential in its userinfo or in a query parameter,
    so only scheme, host, port and path survive.
    """
    if not url:
        return None

    try:
        parts = urlsplit(url)
    except ValueError:
        return None

    if not parts.scheme or not parts.netloc:
        return None

    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"

    return urlunsplit((parts.scheme, host, parts.path, "", ""))


class Redactor:
    """Replace known credential values and authorization patterns."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: list[str] = []

        for secret in secrets:
            self.add(secret)

    def add(self, secret: str | None) -> None:
        """Register one credential value that must never be written out."""
        if not secret:
            return

        value = str(secret)
        if value in self._secrets:
            return

        self._secrets.append(value)
        # Longest first, so a credential that contains another one is replaced
        # as a whole instead of leaving a fragment behind.
        self._secrets.sort(key=len, reverse=True)

    @property
    def secrets(self) -> tuple[str, ...]:
        """The registered credential values, longest first."""
        return tuple(self._secrets)

    def text(self, value: str) -> str:
        """Return ``value`` with every known credential and header removed."""
        out = value

        for secret in self._secrets:
            if secret in out:
                out = out.replace(secret, REDACTED)

        out = _URL_USERINFO_RE.sub(
            lambda match: f"{match.group(1)}{match.group(2)}:{REDACTED}@", out
        )
        out = _AUTH_HEADER_RE.sub(lambda match: f"{match.group(1)}: {REDACTED}", out)
        out = _BEARER_RE.sub(f"Bearer {REDACTED}", out)
        out = _ASSIGNMENT_RE.sub(lambda match: f"{match.group(1)}={REDACTED}", out)
        return out

    def value(self, obj: Any) -> Any:
        """Return a copy of ``obj`` with every string inside it scrubbed."""
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, dict):
            return {key: self.value(item) for key, item in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.value(item) for item in obj]
        return obj
