"""Errors raised by the detection fine-tune training package."""

from __future__ import annotations

from typing import Any


class TrainingError(ValueError):
    """A training error that can be shown to the user."""

    status_code = 400

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)

        if status_code is not None:
            self.status_code = status_code

        self.details = details or {}


class TrainingValidationError(TrainingError):
    """A submitted value is missing, unusable or outside its allowed range."""


class TrainingNotFound(TrainingError):
    """The requested job or artifact does not exist."""

    status_code = 404


class TrainingConflict(TrainingError):
    """The requested action conflicts with the current job state."""

    status_code = 409


class TrainingQuotaExceeded(TrainingError):
    """The action would exceed a configured resource limit."""

    status_code = 413
