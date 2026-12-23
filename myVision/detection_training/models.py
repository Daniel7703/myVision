"""State model of a detection fine-tune job."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

STATE_QUEUED = "queued"
STATE_RUNNING = "running"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"

TRAINING_STATES = (
    STATE_QUEUED,
    STATE_RUNNING,
    STATE_COMPLETED,
    STATE_FAILED,
    STATE_CANCELLED,
)

TERMINAL_STATES = frozenset({STATE_COMPLETED, STATE_FAILED, STATE_CANCELLED})
ACTIVE_STATES = frozenset({STATE_QUEUED, STATE_RUNNING})

# A job only moves forward. A queued job reaches a terminal state without ever
# running in exactly two situations: the service restarted before the job was
# started, and the training process could not be launched at all. A preflight
# failure never ends a job, it keeps the job queued and not running.
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    STATE_QUEUED: frozenset({STATE_RUNNING, STATE_FAILED, STATE_CANCELLED}),
    STATE_RUNNING: frozenset({STATE_COMPLETED, STATE_FAILED, STATE_CANCELLED}),
    STATE_COMPLETED: frozenset(),
    STATE_FAILED: frozenset(),
    STATE_CANCELLED: frozenset(),
}

DEFAULT_DEVICE = "cpu"


def utc_now() -> str:
    """Return the current UTC time as an ISO 8601 string."""
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    """Return a new opaque identifier."""
    return uuid.uuid4().hex


def can_transition(current: str, target: str) -> bool:
    """Return whether a job may move from one state to another."""
    return target in ALLOWED_TRANSITIONS.get(current, frozenset())


@dataclass
class TrainingJob:
    """One fine-tune job with its recorded parameters and outcome."""

    job_id: str = field(default_factory=new_id)
    dataset_id: str = ""
    version_id: str = ""
    version_name: str = ""
    base_model: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    device: str = DEFAULT_DEVICE
    state: str = STATE_QUEUED
    submitted_at: str = field(default_factory=utc_now)
    submitted_by: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    end_reason: str | None = None
    queue_reason: str | None = None
    blocked: bool = False
    preflight: list[dict[str, Any]] = field(default_factory=list)
    preflight_passed: bool | None = None
    pid: int | None = None
    artifact: dict[str, Any] | None = None
    artifact_deleted_at: str | None = None
    final_metrics: dict[str, Any] | None = None
    export_format: str | None = None
    cancelled_at: str | None = None
    cancelled_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "dataset_id": self.dataset_id,
            "version_id": self.version_id,
            "version_name": self.version_name,
            "base_model": dict(self.base_model),
            "params": dict(self.params),
            "device": self.device,
            "state": self.state,
            "submitted_at": self.submitted_at,
            "submitted_by": self.submitted_by,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "end_reason": self.end_reason,
            "queue_reason": self.queue_reason,
            "blocked": self.blocked,
            "preflight": [dict(check) for check in self.preflight],
            "preflight_passed": self.preflight_passed,
            "pid": self.pid,
            "artifact": dict(self.artifact) if self.artifact else None,
            "artifact_deleted_at": self.artifact_deleted_at,
            "final_metrics": dict(self.final_metrics) if self.final_metrics else None,
            "export_format": self.export_format,
            "cancelled_at": self.cancelled_at,
            "cancelled_by": self.cancelled_by,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> TrainingJob:
        """Build a job from its stored record, degrading unusable values."""
        if not isinstance(raw, dict):
            raise ValueError("A training job record must be an object.")

        state = raw.get("state")
        params = raw.get("params")
        base_model = raw.get("base_model")
        preflight = raw.get("preflight")
        artifact = raw.get("artifact")
        final_metrics = raw.get("final_metrics")

        return cls(
            job_id=str(raw.get("job_id") or new_id()),
            dataset_id=str(raw.get("dataset_id") or ""),
            version_id=str(raw.get("version_id") or ""),
            version_name=str(raw.get("version_name") or ""),
            base_model=dict(base_model) if isinstance(base_model, dict) else {},
            params=dict(params) if isinstance(params, dict) else {},
            device=str(raw.get("device") or DEFAULT_DEVICE),
            state=state if state in TRAINING_STATES else STATE_FAILED,
            submitted_at=str(raw.get("submitted_at") or utc_now()),
            submitted_by=(
                str(raw["submitted_by"])
                if isinstance(raw.get("submitted_by"), str)
                else None
            ),
            started_at=(
                str(raw["started_at"])
                if isinstance(raw.get("started_at"), str)
                else None
            ),
            ended_at=(
                str(raw["ended_at"]) if isinstance(raw.get("ended_at"), str) else None
            ),
            end_reason=(
                str(raw["end_reason"])
                if isinstance(raw.get("end_reason"), str)
                else None
            ),
            queue_reason=(
                str(raw["queue_reason"])
                if isinstance(raw.get("queue_reason"), str)
                else None
            ),
            blocked=bool(raw.get("blocked", False)),
            preflight=[dict(check) for check in preflight if isinstance(check, dict)]
            if isinstance(preflight, list)
            else [],
            preflight_passed=(
                bool(raw["preflight_passed"])
                if isinstance(raw.get("preflight_passed"), bool)
                else None
            ),
            pid=int(raw["pid"]) if isinstance(raw.get("pid"), int) else None,
            artifact=dict(artifact) if isinstance(artifact, dict) else None,
            artifact_deleted_at=(
                str(raw["artifact_deleted_at"])
                if isinstance(raw.get("artifact_deleted_at"), str)
                else None
            ),
            final_metrics=(
                dict(final_metrics) if isinstance(final_metrics, dict) else None
            ),
            export_format=(
                str(raw["export_format"])
                if isinstance(raw.get("export_format"), str)
                else None
            ),
            cancelled_at=(
                str(raw["cancelled_at"])
                if isinstance(raw.get("cancelled_at"), str)
                else None
            ),
            cancelled_by=(
                str(raw["cancelled_by"])
                if isinstance(raw.get("cancelled_by"), str)
                else None
            ),
        )
