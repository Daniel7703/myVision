"""Failure classification and credential scrubbing for brand camera providers.

Every provider failure is classified so the API can answer with a readable
reason, and every message is scrubbed before it leaves the provider layer, so a
URL userinfo, a password or a token never reaches a response or a log line.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from enum import Enum
from urllib.parse import quote

from myVision.const import REGEX_CREDENTIAL_QUERY_PARAM, REGEX_URL_USERINFO

logger = logging.getLogger(__name__)

# Placeholder written in place of a credential that was removed from a message.
REDACTED = "*"


class BrandCameraFailure(str, Enum):
    """Reason category of a failed brand camera operation."""

    authentication_failed = "authentication_failed"
    network_unreachable = "network_unreachable"
    no_devices = "no_devices"
    capability_unsupported = "capability_unsupported"
    constraint_unmet = "constraint_unmet"
    interface_unavailable = "interface_unavailable"
    resolution_failed = "resolution_failed"
    unknown_provider = "unknown_provider"
    unknown_account = "unknown_account"
    unknown_camera = "unknown_camera"
    name_conflict = "name_conflict"
    invalid_name = "invalid_name"
    shared_stream = "shared_stream"
    go2rtc_restart_failed = "go2rtc_restart_failed"
    config_invalid = "config_invalid"
    invalid_request = "invalid_request"
    internal = "internal"


# HTTP status each failure category answers with. A failed provider login is
# not an HTTP authentication problem, so it is not reported as 401.
FAILURE_STATUS_CODES: dict[BrandCameraFailure, int] = {
    BrandCameraFailure.authentication_failed: 400,
    BrandCameraFailure.network_unreachable: 504,
    BrandCameraFailure.no_devices: 404,
    BrandCameraFailure.capability_unsupported: 409,
    BrandCameraFailure.constraint_unmet: 409,
    BrandCameraFailure.interface_unavailable: 502,
    BrandCameraFailure.resolution_failed: 502,
    BrandCameraFailure.unknown_provider: 400,
    BrandCameraFailure.unknown_account: 404,
    BrandCameraFailure.unknown_camera: 404,
    BrandCameraFailure.name_conflict: 409,
    BrandCameraFailure.invalid_name: 400,
    BrandCameraFailure.shared_stream: 409,
    BrandCameraFailure.go2rtc_restart_failed: 503,
    BrandCameraFailure.config_invalid: 400,
    BrandCameraFailure.invalid_request: 400,
    BrandCameraFailure.internal: 500,
}


class BrandCameraError(Exception):
    """A brand camera operation failed for a classified, readable reason.

    Attributes:
        failure: Reason category of the failure.
        message: Readable reason. It never contains a credential.
        provider: Provider the failure belongs to, when known.
        account: Account the failure belongs to, when known.
        device_id: Device the failure belongs to, when known.
    """

    def __init__(
        self,
        failure: BrandCameraFailure,
        message: str,
        *,
        provider: str | None = None,
        account: str | None = None,
        device_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.failure = failure
        self.message = message
        self.provider = provider
        self.account = account
        self.device_id = device_id

    @property
    def code(self) -> str:
        """Return the stable failure code used in API responses."""
        return self.failure.value

    @property
    def status_code(self) -> int:
        """Return the HTTP status this failure answers with."""
        return FAILURE_STATUS_CODES.get(self.failure, 500)


class UnknownProviderError(ValueError):
    """A provider that the registry does not declare was requested."""


def scrub_message(message: str, secrets: Iterable[str] = ()) -> str:
    """Return a message with URL credentials and known secrets removed.

    Args:
        message: Text a provider or a transport produced.
        secrets: Credential values that must never appear in the result.

    Returns:
        The message with URL userinfo and credential query values replaced by a
        placeholder and with every known secret replaced by a placeholder.
    """
    text = re.sub(REGEX_URL_USERINFO, lambda match: f"://{match.group(2)}", message)
    text = re.sub(REGEX_CREDENTIAL_QUERY_PARAM, rf"\1{REDACTED}", text)

    for secret in secrets:
        if not secret:
            continue

        for candidate in (secret, quote(secret, safe=""), quote(secret)):
            if candidate:
                text = text.replace(candidate, REDACTED)

    return text.strip()


def provider_error(
    failure: BrandCameraFailure,
    message: str,
    *,
    secrets: Iterable[str] = (),
    provider: str | None = None,
    account: str | None = None,
    device_id: str | None = None,
) -> BrandCameraError:
    """Build a classified error whose message cannot carry a credential.

    Args:
        failure: Reason category of the failure.
        message: Readable reason before scrubbing.
        secrets: Credential values that must be removed from the message.
        provider: Provider the failure belongs to.
        account: Account the failure belongs to.
        device_id: Device the failure belongs to.

    Returns:
        The classified error with a scrubbed message.
    """
    return BrandCameraError(
        failure,
        scrub_message(message, secrets),
        provider=provider,
        account=account,
        device_id=device_id,
    )


__all__ = [
    "FAILURE_STATUS_CODES",
    "REDACTED",
    "BrandCameraError",
    "BrandCameraFailure",
    "UnknownProviderError",
    "provider_error",
    "scrub_message",
]
