"""Optimization status of a model and the cross-process channel that carries it.

A detector process decides how a model is loaded and writes the outcome into a
small shared buffer. The stats snapshot and the model manager only read that
buffer, so every model has exactly one writer and no configuration path is
involved in reporting.
"""

import json
import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from multiprocessing import Array
from typing import Any

logger = logging.getLogger(__name__)

# Bytes of the shared buffer one model's status may use. Probe diagnostics for
# every candidate fit comfortably; the writer shrinks them if a status ever
# grows past this.
STATUS_CAPACITY = 16384

# Reported by the API and the model manager when no detector has written a
# status yet, which is different from a model that is not optimized.
UNKNOWN_STATE = "unknown"


class OptimizationState(StrEnum):
    """The four states a model's optimization can be in."""

    not_optimized = "not_optimized"
    optimizing = "optimizing"
    optimized = "optimized"
    failed = "failed"


class ArtifactSource(StrEnum):
    """Where the artifact that is running came from."""

    auto_export = "auto_export"
    cache = "cache"


class LoadLevel(StrEnum):
    """Which level of the fixed load order produced the runner."""

    cache = "cache"
    export = "export"
    original = "original"
    cpu = "cpu"


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class OptimizationStatus:
    """Everything the model manager shows about one model's optimization."""

    state: OptimizationState
    backend: str | None = None
    backend_label: str | None = None
    artifact_format: str | None = None
    source: ArtifactSource | None = None
    reason: str = ""
    load_level: LoadLevel | None = None
    device: str | None = None
    fingerprint: str | None = None
    verification: dict[str, Any] | None = None
    probes: tuple[dict[str, Any], ...] = ()
    updated_at: str = field(default_factory=_now)

    def to_dict(self) -> dict[str, Any]:
        """The JSON friendly form written to the channel and read by stats."""
        return {
            "state": self.state.value,
            "backend": self.backend,
            "backend_label": self.backend_label,
            "artifact_format": self.artifact_format,
            "source": self.source.value if self.source else None,
            "reason": self.reason,
            "load_level": self.load_level.value if self.load_level else None,
            "device": self.device,
            "fingerprint": self.fingerprint,
            "verification": dict(self.verification) if self.verification else None,
            "probes": [dict(probe) for probe in self.probes],
            "updated_at": self.updated_at,
        }

    def changed(self, **changes: Any) -> "OptimizationStatus":
        """A copy with the given fields replaced and a fresh timestamp."""
        return replace(self, updated_at=_now(), **changes)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "OptimizationStatus | None":
        """Read a status written by another process, or None when unusable."""
        state = payload.get("state")

        try:
            parsed_state = OptimizationState(state)
        except ValueError:
            logger.debug("Ignoring an optimization status with state %r", state)
            return None

        def optional(enum_class: Any, value: Any) -> Any:
            if value is None:
                return None

            try:
                return enum_class(value)
            except ValueError:
                return None

        probes = payload.get("probes")

        return cls(
            state=parsed_state,
            backend=payload.get("backend"),
            backend_label=payload.get("backend_label"),
            artifact_format=payload.get("artifact_format"),
            source=optional(ArtifactSource, payload.get("source")),
            reason=str(payload.get("reason") or ""),
            load_level=optional(LoadLevel, payload.get("load_level")),
            device=payload.get("device"),
            fingerprint=payload.get("fingerprint"),
            verification=payload.get("verification"),
            probes=tuple(probe for probe in probes if isinstance(probe, dict))
            if isinstance(probes, list)
            else (),
            updated_at=str(payload.get("updated_at") or _now()),
        )


def unknown_optimization() -> dict[str, Any]:
    """The explicit unknown status shown when no detector has reported yet."""
    return {
        "state": UNKNOWN_STATE,
        "backend": None,
        "backend_label": None,
        "artifact_format": None,
        "source": None,
        "reason": "",
        "load_level": None,
        "device": None,
        "fingerprint": None,
        "verification": None,
        "probes": [],
        "updated_at": None,
    }


def _encode(status: OptimizationStatus, capacity: int) -> bytes:
    """Serialize a status so it always fits the shared buffer."""
    payload = status.to_dict()
    encoded = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")

    if len(encoded) < capacity:
        return encoded

    # Diagnostics are the only part that can grow without bound, so they are
    # reduced before anything the model manager needs is dropped.
    payload["verification"] = None

    for probe in payload["probes"]:
        probe.pop("details", None)

    encoded = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")

    if len(encoded) < capacity:
        return encoded

    dropped = len(payload["probes"])
    payload["probes"] = []
    payload["reason"] = (
        f"{payload['reason']}; diagnostics for {dropped} candidates did not fit "
        "in the status channel"
    ).strip("; ")
    encoded = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")

    if len(encoded) < capacity:
        return encoded

    minimal = {
        "state": payload["state"],
        "backend": payload["backend"],
        "reason": str(payload["reason"])[:512],
        "updated_at": payload["updated_at"],
    }
    return json.dumps(minimal, separators=(",", ":"), default=str).encode("utf-8")


def create_status_buffer(capacity: int = STATUS_CAPACITY) -> Any:
    """A shared buffer one detector process writes its status into."""
    return Array("c", capacity)


class StatusChannel:
    """Reads and writes one model's status in a shared buffer."""

    def __init__(self, buffer: Any) -> None:
        self._buffer = buffer
        self._capacity = len(buffer)

    def write(self, status: OptimizationStatus) -> None:
        """Replace the buffered status with a newer one."""
        encoded = _encode(status, self._capacity)

        with self._buffer.get_lock():
            self._buffer.value = encoded

    def read(self) -> OptimizationStatus | None:
        """The buffered status, or None when nothing was ever written."""
        with self._buffer.get_lock():
            raw = self._buffer.value

        if not raw:
            return None

        try:
            payload = json.loads(bytes(raw).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            logger.debug("Ignoring an unreadable optimization status buffer")
            return None

        if not isinstance(payload, dict):
            return None

        return OptimizationStatus.from_dict(payload)

    def clear(self) -> None:
        """Forget the buffered status, which reports as unknown again."""
        with self._buffer.get_lock():
            self._buffer.value = b""


def read_status(buffer: Any | None) -> OptimizationStatus | None:
    """Read a status buffer without creating one, for readers in other processes."""
    if buffer is None:
        return None

    try:
        return StatusChannel(buffer).read()
    except (OSError, ValueError, TypeError, AttributeError):
        logger.debug("Unable to read an optimization status buffer", exc_info=True)
        return None


def clear_status(buffer: Any | None) -> None:
    """Forget a status buffer's content, so a model without a detector reads unknown."""
    if buffer is None:
        return

    try:
        StatusChannel(buffer).clear()
    except (OSError, ValueError, TypeError, AttributeError):
        logger.debug("Unable to clear an optimization status buffer", exc_info=True)
