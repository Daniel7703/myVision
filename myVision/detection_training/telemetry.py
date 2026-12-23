"""Progress and metric events of a training job."""

from __future__ import annotations

import json
import logging
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

EVENT_PROGRESS = "progress"
EVENT_METRIC = "metric"

TELEMETRY_EVENT_TYPES = frozenset({EVENT_PROGRESS, EVENT_METRIC})


@dataclass(frozen=True)
class TelemetryEvent:
    """One progress or metric event of a job."""

    job_id: str
    sequence: int
    type: str
    epoch: int
    total_epochs: int | None
    loss: float | None
    metrics: dict[str, Any] = field(default_factory=dict)
    timestamp: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "sequence": self.sequence,
            "type": self.type,
            "epoch": self.epoch,
            "total_epochs": self.total_epochs,
            "loss": self.loss,
            "metrics": dict(self.metrics),
            "timestamp": self.timestamp,
        }


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None

    if not math.isfinite(float(value)) or float(value) != int(value):
        return None

    number = int(value)

    return number if number >= 1 else None


def _real_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None

    if not math.isfinite(float(value)):
        return None

    return float(value)


def normalize_event(
    job_id: str,
    sequence: int,
    raw: Mapping[str, Any],
    *,
    timestamp: str,
    default_total_epochs: int | None = None,
) -> TelemetryEvent | None:
    """Turn one runner event into a stored telemetry event.

    Args:
        job_id: The job the event belongs to
        sequence: Position of the event inside the history of the job
        raw: The event the training subprocess emitted
        timestamp: Time the event was received
        default_total_epochs: Total epochs of the job, used when the backend
            does not repeat it in every event

    Returns:
        The normalized event, or None when the event is unusable.
    """
    event_type = raw.get("type")

    if event_type not in TELEMETRY_EVENT_TYPES:
        return None

    epoch = _positive_int(raw.get("epoch"))

    if epoch is None:
        return None

    reported_total = _positive_int(raw.get("total_epochs"))
    total_epochs = (
        reported_total if reported_total is not None else default_total_epochs
    )

    if event_type == EVENT_PROGRESS:
        if total_epochs is None or total_epochs < epoch:
            return None

        return TelemetryEvent(
            job_id=job_id,
            sequence=sequence,
            type=EVENT_PROGRESS,
            epoch=epoch,
            total_epochs=total_epochs,
            loss=_real_number(raw.get("loss")),
            metrics={},
            timestamp=timestamp,
        )

    loss = _real_number(raw.get("loss"))
    metrics = raw.get("metrics")

    if loss is None or not isinstance(metrics, dict) or not metrics:
        return None

    return TelemetryEvent(
        job_id=job_id,
        sequence=sequence,
        type=EVENT_METRIC,
        epoch=epoch,
        total_epochs=total_epochs if total_epochs and total_epochs >= epoch else None,
        loss=loss,
        metrics=dict(metrics),
        timestamp=timestamp,
    )


def append_event(path: str, event: TelemetryEvent) -> None:
    """Append one event to the history file of a job."""
    parent = os.path.dirname(path)

    try:
        os.makedirs(parent, exist_ok=True)
    except OSError as err:
        raise OSError("Unable to create the telemetry directory") from err

    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(event.to_dict(), sort_keys=True) + "\n")
        handle.flush()


def read_history(path: str) -> list[TelemetryEvent]:
    """Return the stored history of a job in the order it was produced."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except FileNotFoundError:
        return []
    except OSError:
        logger.warning("Unable to read the training telemetry history at %s", path)
        return []

    events: list[TelemetryEvent] = []

    for line in lines:
        text = line.strip()

        if not text:
            continue

        try:
            raw = json.loads(text)
        except ValueError:
            logger.debug("Ignoring an unreadable telemetry line in %s", path)
            continue

        if not isinstance(raw, dict):
            continue

        job_id = raw.get("job_id")
        sequence = raw.get("sequence")
        event_type = raw.get("type")
        epoch = raw.get("epoch")

        if (
            not isinstance(job_id, str)
            or not isinstance(sequence, int)
            or event_type not in TELEMETRY_EVENT_TYPES
            or not isinstance(epoch, int)
        ):
            continue

        total_epochs = raw.get("total_epochs")
        loss = raw.get("loss")
        metrics = raw.get("metrics")

        events.append(
            TelemetryEvent(
                job_id=job_id,
                sequence=sequence,
                type=event_type,
                epoch=epoch,
                total_epochs=total_epochs if isinstance(total_epochs, int) else None,
                loss=float(loss) if isinstance(loss, (int, float)) else None,
                metrics=dict(metrics) if isinstance(metrics, dict) else {},
                timestamp=str(raw.get("timestamp") or ""),
            )
        )

    events.sort(key=lambda event: event.sequence)
    return events
