"""Pluggable training backend.

The training framework itself is deployment provided: this module only defines
the contract a backend has to satisfy and loads the one the deployment
installed. The preflight reports a missing backend as a diagnostic instead of
failing the request.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

from myVision.detection_training.models import DEFAULT_DEVICE

logger = logging.getLogger(__name__)

BACKEND_ENV_VAR = "DETECTION_TRAINING_BACKEND"
DEFAULT_BACKEND_ATTRIBUTE = "create_backend"


class BackendUnavailableError(RuntimeError):
    """Raised when no usable training backend is installed."""


@dataclass(frozen=True)
class BackendInfo:
    """What a training backend declares about itself."""

    name: str
    dependencies: tuple[str, ...] = ()
    devices: tuple[str, ...] = (DEFAULT_DEVICE,)


class TrainingBackend(Protocol):
    """The contract a deployment provided training backend satisfies."""

    def info(self) -> BackendInfo:
        """Return the name, required modules and supported devices."""

    def device_memory_free(self, device: str) -> int | None:
        """Return the free memory of a device in bytes, or None when unknown."""

    def train(
        self, spec: Mapping[str, Any], emit: Callable[[Mapping[str, Any]], None]
    ) -> None:
        """Train on the specification and emit progress and metric events."""

    def export(self, spec: Mapping[str, Any], artifact_dir: str) -> Sequence[str]:
        """Export the trained weights and return the produced file names."""


def module_available(name: str) -> bool:
    """Return whether a module can be imported without importing it."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def load_backend() -> TrainingBackend:
    """Load the training backend the deployment installed.

    Returns:
        The backend instance.

    Raises:
        BackendUnavailableError: If no backend is configured or it cannot be
            loaded.
    """
    reference = os.environ.get(BACKEND_ENV_VAR, "").strip()

    if not reference:
        raise BackendUnavailableError(
            "No training backend is installed. Set "
            f"{BACKEND_ENV_VAR} to the module that provides one."
        )

    module_name, _, attribute = reference.partition(":")
    factory_name = attribute or DEFAULT_BACKEND_ATTRIBUTE

    try:
        module = importlib.import_module(module_name)
    except ImportError as err:
        raise BackendUnavailableError(
            f"The training backend module '{module_name}' could not be imported: {err}"
        ) from err

    factory = getattr(module, factory_name, None)

    if factory is None:
        raise BackendUnavailableError(
            f"The training backend module '{module_name}' does not provide "
            f"'{factory_name}'."
        )

    try:
        backend = factory()
    except Exception as err:  # noqa: BLE001 - plugin boundary
        raise BackendUnavailableError(
            f"The training backend '{module_name}' could not be created: {err}"
        ) from err

    return cast(TrainingBackend, backend)
