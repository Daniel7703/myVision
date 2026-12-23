"""The process-wide adaptation runtime: the switch, the status channel, tunables."""

import logging
from dataclasses import dataclass
from typing import Any

from myVision.detectors.adaptation.artifacts import DEFAULT_LOCK_TIMEOUT_SECONDS
from myVision.detectors.adaptation.capabilities import DEFAULT_EXPORT_TIMEOUT_SECONDS
from myVision.detectors.adaptation.status import OptimizationStatus, StatusChannel

logger = logging.getLogger(__name__)

# A detector started through the model lifecycle has to become ready inside the
# lifecycle start timeout, so an export on the load path gives up before that
# deadline instead of being killed with the process and taking the model down.
DETECTOR_EXPORT_TIMEOUT_SECONDS = 90.0


@dataclass
class AdaptationRuntime:
    """What one detector process needs to adapt a model.

    Attributes:
        auto_optimize: Whether optimized artifacts may be exported and loaded
        channel: The shared buffer this process writes its status into
        export_timeout: Seconds an export may run before the chain falls back
        lock_timeout: Seconds to wait for another process's export lock
        last_status: The most recent status this process reported
    """

    auto_optimize: bool = True
    channel: StatusChannel | None = None
    export_timeout: float = DEFAULT_EXPORT_TIMEOUT_SECONDS
    lock_timeout: int = DEFAULT_LOCK_TIMEOUT_SECONDS
    last_status: OptimizationStatus | None = None


_runtime: AdaptationRuntime | None = None


def install_runtime(runtime: AdaptationRuntime) -> None:
    """Make a runtime the one this process uses."""
    global _runtime
    _runtime = runtime


def get_runtime() -> AdaptationRuntime:
    """The runtime of this process, installing the default when none was set."""
    global _runtime

    if _runtime is None:
        _runtime = AdaptationRuntime()

    return _runtime


def reset_runtime() -> None:
    """Forget the installed runtime, which tests use between cases."""
    global _runtime
    _runtime = None


def report(status: OptimizationStatus) -> None:
    """Record a status in this process and write it to the shared channel."""
    runtime = get_runtime()
    runtime.last_status = status

    if runtime.channel is None:
        return

    try:
        runtime.channel.write(status)
    except (OSError, ValueError, TypeError, AttributeError):
        logger.debug("Unable to write the optimization status", exc_info=True)


def auto_optimize_enabled(config: Any) -> bool:
    """Whether the configuration leaves automatic optimization enabled."""
    section = getattr(config, "detector_optimization", None)

    if section is None:
        return True

    return bool(getattr(section, "auto_optimize", True))


def install_process_runtime(
    config: Any, status_buffer: Any | None, export_timeout: float | None = None
) -> AdaptationRuntime:
    """Install the runtime a detector process needs before it loads a model.

    Args:
        config: The Frigate configuration, read for the auto-optimization switch
        status_buffer: The shared buffer this process reports its status into
        export_timeout: Seconds an export on the load path may run, which
            defaults to the budget a detector start leaves for it

    Returns:
        The installed runtime
    """
    runtime = AdaptationRuntime(
        auto_optimize=auto_optimize_enabled(config),
        channel=StatusChannel(status_buffer) if status_buffer is not None else None,
        export_timeout=(
            DETECTOR_EXPORT_TIMEOUT_SECONDS
            if export_timeout is None
            else export_timeout
        ),
    )
    install_runtime(runtime)
    return runtime
