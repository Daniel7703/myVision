"""Semantic search index lifecycle states and transition controller."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any


class SemanticIndexState(str, Enum):
    """Lifecycle states exposed by a semantic search index scope."""

    DISABLED = "disabled"
    BACKFILLING = "backfilling"
    READY = "ready"
    DEGRADED = "degraded"


class SemanticIndexError(ValueError):
    """Raised when semantic index status or state updates are invalid."""


class InvalidSemanticIndexStateError(SemanticIndexError):
    """Raised when a value is not a recognized semantic index state."""


class SemanticIndexTransitionError(SemanticIndexError):
    """Raised when a semantic index state transition is not allowed."""


class SemanticSearchDisabledError(SemanticIndexError):
    """Raised when a query targets a disabled semantic search scope."""


def _validate_timestamp(name: str, value: float | None) -> float | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise SemanticIndexError(f"{name} must be a finite number")
    return float(value)


def _validate_count(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SemanticIndexError(f"{name} must be a non-negative integer")
    return value


@dataclass(frozen=True, slots=True)
class SemanticIndexStatus:
    """Snapshot of index state, coverage, backfill progress, and freshness."""

    state: SemanticIndexState = SemanticIndexState.DISABLED
    coverage_start: float | None = None
    coverage_end: float | None = None
    backfill_completed: int = 0
    backfill_total: int = 0
    lag_seconds: float | None = None
    degraded_reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.state, SemanticIndexState):
            raise InvalidSemanticIndexStateError(
                f"Unknown semantic index state: {self.state!r}"
            )
        start = _validate_timestamp("coverage_start", self.coverage_start)
        end = _validate_timestamp("coverage_end", self.coverage_end)
        if start is not None and end is not None and start > end:
            raise SemanticIndexError("coverage_start must not exceed coverage_end")
        completed = _validate_count("backfill_completed", self.backfill_completed)
        total = _validate_count("backfill_total", self.backfill_total)
        if completed > total:
            raise SemanticIndexError(
                "backfill_completed must not exceed backfill_total"
            )
        _validate_timestamp("lag_seconds", self.lag_seconds)
        if self.degraded_reason is not None and (
            not isinstance(self.degraded_reason, str)
            or not self.degraded_reason.strip()
        ):
            raise SemanticIndexError("degraded_reason must be a non-empty string")
        if self.state is SemanticIndexState.DEGRADED and self.degraded_reason is None:
            raise SemanticIndexError("degraded state requires a degraded_reason")

    @property
    def queryable(self) -> bool:
        """Whether queries for this scope are allowed."""
        return self.state is not SemanticIndexState.DISABLED

    @property
    def incomplete(self) -> bool:
        """Whether query results may be incomplete for this scope."""
        return self.state in (
            SemanticIndexState.BACKFILLING,
            SemanticIndexState.DEGRADED,
        )

    @property
    def backfill_progress(self) -> float:
        """Return normalized backfill progress between 0.0 and 1.0."""
        if self.backfill_total <= 0:
            return 1.0 if self.state is SemanticIndexState.READY else 0.0
        return min(1.0, self.backfill_completed / self.backfill_total)

    @property
    def warning(self) -> str | None:
        """Return a human-readable completeness or freshness warning."""
        if self.state is SemanticIndexState.DISABLED:
            return "Semantic search is disabled for this index scope."
        if self.state is SemanticIndexState.BACKFILLING:
            return (
                "Semantic search results may be incomplete while the index is "
                f"backfilling ({self.backfill_completed} of "
                f"{self.backfill_total} units complete)."
            )
        if self.state is SemanticIndexState.DEGRADED:
            reason = self.degraded_reason or "unknown reason"
            return (
                "Semantic search results may be incomplete because the index is "
                f"degraded: {reason}."
            )
        if self.lag_seconds is not None and self.lag_seconds > 0:
            return (
                "Semantic search results may be incomplete because index data is "
                f"lagging by {self.lag_seconds:g} seconds."
            )
        return None

    def to_dict(self) -> dict[str, Any]:
        """Serialize status for query responses and diagnostics."""
        return {
            "state": self.state.value,
            "queryable": self.queryable,
            "incomplete": self.incomplete,
            "coverage_start": self.coverage_start,
            "coverage_end": self.coverage_end,
            "backfill_completed": self.backfill_completed,
            "backfill_total": self.backfill_total,
            "backfill_progress": self.backfill_progress,
            "lag_seconds": self.lag_seconds,
            "degraded_reason": self.degraded_reason,
            "warning": self.warning,
        }


def _coerce_state(state: SemanticIndexState | str) -> SemanticIndexState:
    if isinstance(state, SemanticIndexState):
        return state
    if isinstance(state, str):
        try:
            return SemanticIndexState(state)
        except ValueError as err:
            raise InvalidSemanticIndexStateError(
                f"Unknown semantic index state: {state!r}"
            ) from err
    raise InvalidSemanticIndexStateError(f"Unknown semantic index state: {state!r}")


class SemanticSearchIndexStateMachine:
    """Thread-safe lifecycle controller for one semantic search index scope.

    Disabling a scope stops queryability without clearing coverage metadata or
    stored vectors. Re-enabling starts an incremental backfill from the last
    recorded progress, or can mark an already complete scope ready.
    """

    def __init__(
        self,
        initial_status: SemanticIndexStatus | None = None,
    ) -> None:
        if initial_status is not None and not isinstance(
            initial_status, SemanticIndexStatus
        ):
            raise InvalidSemanticIndexStateError(
                "initial_status must be a SemanticIndexStatus"
            )
        self._lock = threading.RLock()
        self._status = initial_status or SemanticIndexStatus()

    @property
    def state(self) -> SemanticIndexState:
        with self._lock:
            return self._status.state

    def status(self) -> SemanticIndexStatus:
        """Return an immutable snapshot of the current index status."""
        with self._lock:
            return self._status

    def is_transition_allowed(self, target: SemanticIndexState | str) -> bool:
        """Return whether the current state may transition to target."""
        target_state = _coerce_state(target)
        if target_state is SemanticIndexState.DEGRADED:
            with self._lock:
                return self._status.state is not SemanticIndexState.DISABLED
        return True

    def _transition_locked(
        self,
        target: SemanticIndexState,
        *,
        allow_same: bool = True,
    ) -> SemanticIndexStatus:
        current = self._status.state
        if target is current:
            if allow_same:
                return self._status
            raise SemanticIndexTransitionError(
                f"Semantic index is already in state {target.value}"
            )
        if not self.is_transition_allowed(target):
            raise SemanticIndexTransitionError(
                f"Cannot transition semantic index from {current.value} "
                f"to {target.value}"
            )
        return self._status

    def disable(self) -> SemanticIndexStatus:
        """Disable the scope while preserving coverage and backfill metadata."""
        with self._lock:
            self._status = replace(
                self._status,
                state=SemanticIndexState.DISABLED,
                lag_seconds=None,
                degraded_reason=None,
            )
            return self._status

    def start_backfill(
        self,
        total_units: int,
        completed_units: int = 0,
        coverage_start: float | None = None,
        coverage_end: float | None = None,
        lag_seconds: float | None = None,
    ) -> SemanticIndexStatus:
        """Enter or restart backfilling with explicit progress and coverage."""
        total = _validate_count("total_units", total_units)
        completed = _validate_count("completed_units", completed_units)
        start = _validate_timestamp("coverage_start", coverage_start)
        end = _validate_timestamp("coverage_end", coverage_end)
        lag = _validate_timestamp("lag_seconds", lag_seconds)
        with self._lock:
            self._transition_locked(SemanticIndexState.BACKFILLING)
            current = self._status
            updated = replace(
                current,
                state=SemanticIndexState.BACKFILLING,
                coverage_start=(current.coverage_start if start is None else start),
                coverage_end=current.coverage_end if end is None else end,
                backfill_completed=completed,
                backfill_total=total,
                lag_seconds=lag,
                degraded_reason=None,
            )
            self._status = SemanticIndexStatus(
                state=updated.state,
                coverage_start=updated.coverage_start,
                coverage_end=updated.coverage_end,
                backfill_completed=updated.backfill_completed,
                backfill_total=updated.backfill_total,
                lag_seconds=updated.lag_seconds,
                degraded_reason=updated.degraded_reason,
            )
            return self._status

    def update_backfill(
        self,
        completed_units: int,
        total_units: int | None = None,
        coverage_start: float | None = None,
        coverage_end: float | None = None,
        lag_seconds: float | None = None,
    ) -> SemanticIndexStatus:
        """Update incremental backfill progress while backfilling."""
        completed = _validate_count("completed_units", completed_units)
        total = (
            None if total_units is None else _validate_count("total_units", total_units)
        )
        start = _validate_timestamp("coverage_start", coverage_start)
        end = _validate_timestamp("coverage_end", coverage_end)
        lag = _validate_timestamp("lag_seconds", lag_seconds)
        with self._lock:
            if self._status.state is not SemanticIndexState.BACKFILLING:
                raise SemanticIndexTransitionError(
                    "update_backfill requires the backfilling state"
                )
            current = self._status
            effective_total = current.backfill_total if total is None else total
            self._status = SemanticIndexStatus(
                state=SemanticIndexState.BACKFILLING,
                coverage_start=(current.coverage_start if start is None else start),
                coverage_end=current.coverage_end if end is None else end,
                backfill_completed=completed,
                backfill_total=effective_total,
                lag_seconds=(current.lag_seconds if lag is None else lag),
                degraded_reason=current.degraded_reason,
            )
            return self._status

    def mark_ready(
        self,
        coverage_start: float | None = None,
        coverage_end: float | None = None,
        lag_seconds: float | None = None,
    ) -> SemanticIndexStatus:
        """Mark the scope ready and complete any in-progress backfill."""
        start = _validate_timestamp("coverage_start", coverage_start)
        end = _validate_timestamp("coverage_end", coverage_end)
        lag = _validate_timestamp("lag_seconds", lag_seconds)
        with self._lock:
            self._transition_locked(SemanticIndexState.READY)
            current = self._status
            self._status = SemanticIndexStatus(
                state=SemanticIndexState.READY,
                coverage_start=(current.coverage_start if start is None else start),
                coverage_end=current.coverage_end if end is None else end,
                backfill_completed=current.backfill_total,
                backfill_total=current.backfill_total,
                lag_seconds=lag,
                degraded_reason=None,
            )
            return self._status

    def mark_degraded(
        self,
        reason: str,
        lag_seconds: float | None = None,
    ) -> SemanticIndexStatus:
        """Mark a queryable scope degraded with an explicit reason."""
        if not isinstance(reason, str) or not reason.strip():
            raise SemanticIndexError("degraded reason must be a non-empty string")
        lag = _validate_timestamp("lag_seconds", lag_seconds)
        with self._lock:
            if self._status.state is SemanticIndexState.DISABLED:
                raise SemanticIndexTransitionError(
                    "Cannot mark a disabled semantic index scope degraded"
                )
            current = self._status
            self._status = SemanticIndexStatus(
                state=SemanticIndexState.DEGRADED,
                coverage_start=current.coverage_start,
                coverage_end=current.coverage_end,
                backfill_completed=current.backfill_completed,
                backfill_total=current.backfill_total,
                lag_seconds=current.lag_seconds if lag is None else lag,
                degraded_reason=reason,
            )
            return self._status

    def ensure_queryable(self) -> SemanticIndexStatus:
        """Return status or raise when this scope cannot accept queries."""
        with self._lock:
            status = self._status
        if status.state is SemanticIndexState.DISABLED:
            raise SemanticSearchDisabledError(
                "Semantic search is disabled for this index scope"
            )
        return status

    def query_metadata(self) -> dict[str, Any]:
        """Return query coverage and completeness metadata for this scope."""
        return self.ensure_queryable().to_dict()


def aggregate_semantic_index_status(
    statuses: list[SemanticIndexStatus],
) -> SemanticIndexStatus:
    """Aggregate index status across multiple cameras for query metadata."""
    if not statuses:
        return SemanticIndexStatus(state=SemanticIndexState.READY)
    if len(statuses) == 1:
        return statuses[0]
    active = [status for status in statuses if status.queryable]
    if not active:
        return SemanticIndexStatus(
            state=SemanticIndexState.DISABLED,
            coverage_start=min(
                (s.coverage_start for s in statuses if s.coverage_start is not None),
                default=None,
            ),
            coverage_end=max(
                (s.coverage_end for s in statuses if s.coverage_end is not None),
                default=None,
            ),
        )
    coverage_starts = [
        status.coverage_start for status in active if status.coverage_start is not None
    ]
    coverage_ends = [
        status.coverage_end for status in active if status.coverage_end is not None
    ]
    coverage_start = min(coverage_starts) if coverage_starts else None
    coverage_end = max(coverage_ends) if coverage_ends else None
    backfill_completed = sum(status.backfill_completed for status in active)
    backfill_total = sum(status.backfill_total for status in active)
    lag_values = [
        status.lag_seconds for status in active if status.lag_seconds is not None
    ]
    lag_seconds = max(lag_values) if lag_values else None
    degraded = [
        status.degraded_reason
        for status in active
        if status.state is SemanticIndexState.DEGRADED
    ]
    backfilling = any(
        status.state is SemanticIndexState.BACKFILLING for status in active
    )
    if degraded:
        reasons = sorted({reason for reason in degraded if reason})
        return SemanticIndexStatus(
            state=SemanticIndexState.DEGRADED,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            backfill_completed=backfill_completed,
            backfill_total=backfill_total,
            lag_seconds=lag_seconds,
            degraded_reason="; ".join(reasons) or "component degraded",
        )
    if backfilling:
        return SemanticIndexStatus(
            state=SemanticIndexState.BACKFILLING,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            backfill_completed=backfill_completed,
            backfill_total=backfill_total,
            lag_seconds=lag_seconds,
        )
    return SemanticIndexStatus(
        state=SemanticIndexState.READY,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        backfill_completed=backfill_completed,
        backfill_total=backfill_total,
        lag_seconds=lag_seconds,
    )


class SemanticIndexScopeRegistry:
    """Thread-safe registry of semantic index status per scope key.

    Runtime components can register a live state machine per camera, site, or
    global scope. API query handlers resolve the narrowest registered scope and
    aggregate statuses when a query spans multiple cameras. A default ready
    status keeps existing enabled configurations queryable until a component
    reports explicit lifecycle state.
    """

    def __init__(
        self,
        default_status: SemanticIndexStatus | None = None,
    ) -> None:
        if default_status is not None and not isinstance(
            default_status, SemanticIndexStatus
        ):
            raise InvalidSemanticIndexStateError(
                "default_status must be a SemanticIndexStatus"
            )
        self._lock = threading.RLock()
        self._default_status = default_status or SemanticIndexStatus(
            state=SemanticIndexState.READY
        )
        self._machines: dict[str, SemanticSearchIndexStateMachine] = {}

    @staticmethod
    def _validate_scope(scope: str) -> str:
        if not isinstance(scope, str) or not scope.strip():
            raise SemanticIndexError("scope must be a non-empty string")
        return scope

    @property
    def default_status(self) -> SemanticIndexStatus:
        with self._lock:
            return self._default_status

    def has_scope(self, scope: str) -> bool:
        key = self._validate_scope(scope)
        with self._lock:
            return key in self._machines

    def register_machine(
        self,
        scope: str,
        machine: SemanticSearchIndexStateMachine,
    ) -> SemanticSearchIndexStateMachine:
        key = self._validate_scope(scope)
        if not isinstance(machine, SemanticSearchIndexStateMachine):
            raise InvalidSemanticIndexStateError(
                "machine must be a SemanticSearchIndexStateMachine"
            )
        with self._lock:
            self._machines[key] = machine
            return machine

    def machine(
        self,
        scope: str,
        initial_status: SemanticIndexStatus | None = None,
    ) -> SemanticSearchIndexStateMachine:
        key = self._validate_scope(scope)
        with self._lock:
            existing = self._machines.get(key)
            if existing is not None:
                return existing
            created = SemanticSearchIndexStateMachine(
                initial_status or self._default_status
            )
            self._machines[key] = created
            return created

    def status(self, scope: str) -> SemanticIndexStatus:
        key = self._validate_scope(scope)
        with self._lock:
            machine = self._machines.get(key)
            if machine is not None:
                return machine.status()
            return self._default_status

    def set_status(
        self,
        scope: str,
        status: SemanticIndexStatus,
    ) -> SemanticIndexStatus:
        key = self._validate_scope(scope)
        if not isinstance(status, SemanticIndexStatus):
            raise InvalidSemanticIndexStateError("status must be a SemanticIndexStatus")
        with self._lock:
            self._machines[key] = SemanticSearchIndexStateMachine(status)
            return status

    def resolve(
        self,
        scopes: list[str],
    ) -> SemanticIndexStatus:
        """Return the first registered status from ordered scope keys."""
        for scope in scopes:
            key = self._validate_scope(scope)
            with self._lock:
                machine = self._machines.get(key)
                if machine is not None:
                    return machine.status()
        return self.default_status
