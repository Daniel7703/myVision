"""Errors raised by the channel layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic_core import InitErrorDetails, PydanticCustomError, ValidationError


@dataclass(frozen=True)
class ChannelConfigProblem:
    """A single reason a channel configuration was rejected.

    Attributes:
        location: Config key path the problem belongs to.
        message: Readable reason. It never contains a credential value.
        summary: Sanitized description of the rejected input, used as the
            error payload so no credential value is echoed.
    """

    location: tuple[str, ...]
    message: str
    summary: dict[str, Any] = field(default_factory=dict)


class ChannelConfigError(Exception):
    """Channel configuration was rejected.

    Raised from config validation instead of a pydantic ``ValueError`` so the
    rejection never carries credential values into a pydantic error payload,
    which startup and the config write path print and log.
    """

    def __init__(self, problems: list[ChannelConfigProblem]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(problem.message for problem in self.problems))

    def as_validation_error(self, title: str = "FrigateConfig") -> ValidationError:
        """Return an equivalent pydantic error with sanitized input values."""
        return ValidationError.from_exception_data(
            title,
            [
                InitErrorDetails(
                    type=PydanticCustomError("value_error", problem.message),
                    loc=problem.location,
                    input=problem.summary,
                )
                for problem in self.problems
            ],
        )


class AttachmentError(Exception):
    """An attachment could not be sourced, allowed, or validated."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class MessageReferenceError(Exception):
    """A reply or react action referenced a message it may not reference.

    Attributes:
        reason: Readable reason the reference was rejected.
    """

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class ChannelSendError(Exception):
    """A channel backend failed to perform an action.

    Attributes:
        reason: Readable reason. Credential values are replaced before the
            reason is recorded or logged.
        permanent: Whether the platform reported the failure as permanent. Only
            used for readable text, every failure is retried up to the
            configured attempt limit.
    """

    def __init__(self, reason: str, *, permanent: bool = False) -> None:
        self.reason = reason
        self.permanent = permanent
        super().__init__(reason)
