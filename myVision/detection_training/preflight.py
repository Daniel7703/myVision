"""Preflight checks a fine-tune job must pass before it may run.

Every check reports its own diagnostic so an administrator can see exactly
which requirement is not met. A preflight never writes a file.
"""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from myVision.config.detection_finetune import DetectionFinetuneConfig
from myVision.detection_training.backend import (
    BackendUnavailableError,
    TrainingBackend,
    load_backend,
    module_available,
)
from myVision.detection_training.models import DEFAULT_DEVICE
from myVision.detection_training.storage import training_root

logger = logging.getLogger(__name__)

CHECK_DEPENDENCIES = "dependencies"
CHECK_DEVICE = "device"
CHECK_DEVICE_MEMORY = "device_memory"
CHECK_MEMORY = "memory"
CHECK_DISK = "disk"
CHECK_EXPORT_RUNTIME = "export_runtime"

EXPORT_RUNTIME_MODULES = {"onnx": "onnxruntime", "openvino": "openvino"}


@dataclass(frozen=True)
class PreflightCheck:
    """The result of one preflight check."""

    name: str
    ok: bool
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class PreflightResult:
    """Every check of one preflight run."""

    checks: tuple[PreflightCheck, ...]

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)

    def to_list(self) -> list[dict[str, Any]]:
        return [check.to_dict() for check in self.checks]

    def failures(self) -> list[str]:
        return [check.message for check in self.checks if not check.ok]


def _system_memory_free() -> int:
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        logger.debug("Unable to read the available memory from /proc/meminfo")

    try:
        return int(os.sysconf("SC_AVPHYS_PAGES")) * int(os.sysconf("SC_PAGE_SIZE"))
    except (AttributeError, OSError, ValueError):
        return 0


def _disk_free(path: str) -> int:
    candidate = os.path.abspath(path)

    while candidate and not os.path.exists(candidate):
        parent = os.path.dirname(candidate)

        if parent == candidate:
            break

        candidate = parent

    try:
        return int(shutil.disk_usage(candidate).free)
    except OSError:
        return 0


def _no_occupancy(device: str) -> str | None:
    return None


@dataclass
class PreflightProbes:
    """Injectable probes so the checks can be exercised without hardware."""

    backend_loader: Callable[[], TrainingBackend] = load_backend
    module_available: Callable[[str], bool] = module_available
    device_occupancy: Callable[[str], str | None] = _no_occupancy
    system_memory_free: Callable[[], int] = _system_memory_free
    disk_free: Callable[[str], int] = _disk_free


def _check_dependencies(
    probes: PreflightProbes,
) -> tuple[PreflightCheck, TrainingBackend | None]:
    try:
        backend = probes.backend_loader()
    except BackendUnavailableError as err:
        return (
            PreflightCheck(
                name=CHECK_DEPENDENCIES,
                ok=False,
                message=str(err),
                details={"missing_modules": []},
            ),
            None,
        )
    # A deployment provided backend can fail in any way while it is created.
    except Exception as err:  # noqa: BLE001 - plugin boundary
        logger.exception("The training backend could not be loaded")
        return (
            PreflightCheck(
                name=CHECK_DEPENDENCIES,
                ok=False,
                message=f"The training backend could not be loaded: {err}",
                details={"missing_modules": []},
            ),
            None,
        )

    try:
        info = backend.info()
    except Exception as err:  # noqa: BLE001 - plugin boundary
        logger.exception("The training backend did not report its capabilities")
        return (
            PreflightCheck(
                name=CHECK_DEPENDENCIES,
                ok=False,
                message=f"The training backend did not report its capabilities: {err}",
                details={"missing_modules": []},
            ),
            None,
        )

    missing = [name for name in info.dependencies if not probes.module_available(name)]

    if missing:
        return (
            PreflightCheck(
                name=CHECK_DEPENDENCIES,
                ok=False,
                message=(
                    "The training dependencies are not installed: "
                    f"{', '.join(missing)}."
                ),
                details={"missing_modules": missing, "backend": info.name},
            ),
            backend,
        )

    return (
        PreflightCheck(
            name=CHECK_DEPENDENCIES,
            ok=True,
            message=f"The training backend '{info.name}' and its dependencies are available.",
            details={"missing_modules": [], "backend": info.name},
        ),
        backend,
    )


def _check_device(
    device: str,
    config: DetectionFinetuneConfig,
    backend: TrainingBackend | None,
    probes: PreflightProbes,
) -> PreflightCheck:
    allowed = sorted({DEFAULT_DEVICE, *config.devices})

    if device not in allowed:
        return PreflightCheck(
            name=CHECK_DEVICE,
            ok=False,
            message=(
                f"Device '{device}' is not allowed. Allowed devices: "
                f"{', '.join(allowed)}."
            ),
            details={"device": device, "allowed_devices": allowed},
        )

    if backend is not None:
        try:
            supported = tuple(backend.info().devices)
        except Exception as err:  # noqa: BLE001 - plugin boundary
            logger.exception("The training backend did not report its devices")
            return PreflightCheck(
                name=CHECK_DEVICE,
                ok=False,
                message=f"The training backend did not report its devices: {err}",
                details={"device": device},
            )

        if supported and device not in supported:
            return PreflightCheck(
                name=CHECK_DEVICE,
                ok=False,
                message=(
                    f"Device '{device}' is not supported by the training backend. "
                    f"Supported devices: {', '.join(supported)}."
                ),
                details={"device": device, "supported_devices": list(supported)},
            )

    occupant = probes.device_occupancy(device)

    if occupant:
        return PreflightCheck(
            name=CHECK_DEVICE,
            ok=False,
            message=(
                f"Device '{device}' is in use by the running detection model "
                f"'{occupant}'. Stop that model or choose another device."
            ),
            details={"device": device, "occupied_by": occupant},
        )

    return PreflightCheck(
        name=CHECK_DEVICE,
        ok=True,
        message=f"Device '{device}' is available.",
        details={"device": device},
    )


def _check_device_memory(
    device: str,
    config: DetectionFinetuneConfig,
    backend: TrainingBackend | None,
    probes: PreflightProbes,
) -> PreflightCheck:
    required = config.min_free_device_memory_bytes

    if required <= 0:
        return PreflightCheck(
            name=CHECK_DEVICE_MEMORY,
            ok=True,
            message="No free device memory requirement is configured.",
            details={"device": device, "required_bytes": required},
        )

    free: int | None = None

    if device == DEFAULT_DEVICE:
        free = probes.system_memory_free()
    elif backend is not None:
        try:
            free = backend.device_memory_free(device)
        except Exception as err:  # noqa: BLE001 - plugin boundary
            logger.exception("The training backend could not report device memory")
            return PreflightCheck(
                name=CHECK_DEVICE_MEMORY,
                ok=False,
                message=(
                    f"The free memory of device '{device}' could not be "
                    f"determined: {err}"
                ),
                details={"device": device, "required_bytes": required},
            )

    if free is None:
        return PreflightCheck(
            name=CHECK_DEVICE_MEMORY,
            ok=False,
            message=(
                f"The free memory of device '{device}' could not be determined, "
                f"but {required} bytes are required."
            ),
            details={"device": device, "required_bytes": required},
        )

    return PreflightCheck(
        name=CHECK_DEVICE_MEMORY,
        ok=free >= required,
        message=(
            f"Device '{device}' has {free} bytes of free memory and "
            f"{required} bytes are required."
        ),
        details={"device": device, "required_bytes": required, "free_bytes": free},
    )


def _check_memory(
    config: DetectionFinetuneConfig, probes: PreflightProbes
) -> PreflightCheck:
    required = config.min_free_memory_bytes
    free = probes.system_memory_free()

    if required <= 0:
        return PreflightCheck(
            name=CHECK_MEMORY,
            ok=True,
            message="No free system memory requirement is configured.",
            details={"required_bytes": required, "free_bytes": free},
        )

    return PreflightCheck(
        name=CHECK_MEMORY,
        ok=free >= required,
        message=(
            f"The system has {free} bytes of free memory and {required} bytes "
            "are required."
        ),
        details={"required_bytes": required, "free_bytes": free},
    )


def _check_disk(
    config: DetectionFinetuneConfig, probes: PreflightProbes
) -> PreflightCheck:
    required = config.workspace_max_bytes
    free = probes.disk_free(training_root())

    return PreflightCheck(
        name=CHECK_DISK,
        ok=free >= required,
        message=(
            f"The training directory has {free} bytes of free space and "
            f"{required} bytes are required."
        ),
        details={"required_bytes": required, "free_bytes": free},
    )


def _check_export_runtime(probes: PreflightProbes) -> PreflightCheck:
    available = [
        model_format
        for model_format, module in EXPORT_RUNTIME_MODULES.items()
        if probes.module_available(module)
    ]

    if not available:
        return PreflightCheck(
            name=CHECK_EXPORT_RUNTIME,
            ok=False,
            message=(
                "No runtime for an exported model format is installed. Install "
                "onnxruntime or openvino so the artifact can be used."
            ),
            details={"available_formats": []},
        )

    return PreflightCheck(
        name=CHECK_EXPORT_RUNTIME,
        ok=True,
        message=f"Exported models can be used in these formats: {', '.join(available)}.",
        details={"available_formats": available},
    )


def run_preflight(
    *,
    device: str,
    config: DetectionFinetuneConfig,
    probes: PreflightProbes,
) -> PreflightResult:
    """Run every preflight check for one job.

    Args:
        device: The device the job requests
        config: The effective fine-tune configuration
        probes: The probes that answer the environment questions

    Returns:
        One diagnostic per check. The job may only start when every check
        passed.
    """
    dependencies, backend = _check_dependencies(probes)

    return PreflightResult(
        checks=(
            dependencies,
            _check_device(device, config, backend, probes),
            _check_device_memory(device, config, backend, probes),
            _check_memory(config, probes),
            _check_disk(config, probes),
            _check_export_runtime(probes),
        )
    )
