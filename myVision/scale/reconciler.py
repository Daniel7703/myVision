"""Local incremental reconciler for edge desired state and camera pipelines."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from myVision.scale.desired_state import StaleDesiredStateError
from myVision.scale.local_state import LocalStateStore


class ReconcilerError(RuntimeError):
    """Base error for edge reconciler operations."""


class ReconcilerClosedError(ReconcilerError):
    """Raised when using a closed reconciler."""


class InvalidReconcilerConfigError(ReconcilerError, ValueError):
    """Raised when reconciler configuration itself is invalid."""


class InvalidReconcilePayloadError(ReconcilerError, ValueError):
    """Raised when desired state or a camera config is invalid and rejected."""

    def __init__(
        self,
        message: str,
        *,
        camera_id: str | None = None,
        errors: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.camera_id = camera_id
        self.errors = tuple(errors) if errors else (message,)


class ReconcileApplyError(ReconcilerError):
    """Raised when a camera lifecycle callback fails during reconciliation."""

    def __init__(self, message: str, *, camera_id: str | None = None) -> None:
        super().__init__(message)
        self.camera_id = camera_id


class CameraActionKind(str, Enum):
    ADD = "add"
    UPDATE = "update"
    REMOVE = "remove"


class ReconcileOutcome(str, Enum):
    APPLIED = "applied"
    NOOP = "noop"
    RESTORED = "restored"


@dataclass(frozen=True, slots=True)
class CameraSpec:
    """Normalized desired camera configuration and policies."""

    camera_id: str
    site_id: str | None
    config: dict[str, Any]
    policies: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "site_id": self.site_id,
            "config": copy.deepcopy(self.config),
            "policies": copy.deepcopy(self.policies),
        }


@dataclass(frozen=True, slots=True)
class CameraReconcileAction:
    """One camera lifecycle change produced by a reconciliation plan."""

    camera_id: str
    action: CameraActionKind
    previous: CameraSpec | None
    current: CameraSpec | None
    changed_paths: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "action": self.action.value,
            "previous": None if self.previous is None else self.previous.to_dict(),
            "current": None if self.current is None else self.current.to_dict(),
            "changed_paths": list(self.changed_paths),
        }


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    """Outcome of applying one desired state or restoring persisted state."""

    outcome: ReconcileOutcome
    desired_version: int
    applied_version: int
    config_version: int
    etag: str
    actions: tuple[CameraReconcileAction, ...]
    unchanged_cameras: tuple[str, ...]
    node_changed: bool
    changed_paths: tuple[str, ...]
    persisted: bool
    reconciled_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome.value,
            "desired_version": self.desired_version,
            "applied_version": self.applied_version,
            "config_version": self.config_version,
            "etag": self.etag,
            "actions": [action.to_dict() for action in self.actions],
            "unchanged_cameras": list(self.unchanged_cameras),
            "node_changed": self.node_changed,
            "changed_paths": list(self.changed_paths),
            "persisted": self.persisted,
            "reconciled_at": self.reconciled_at,
        }


@dataclass(frozen=True, slots=True)
class ReconcilerStatus:
    """Observable local reconciler state."""

    node_id: str
    applied_version: int
    desired_version: int
    config_version: int | None
    etag: str | None
    running_cameras: tuple[str, ...]
    last_error: str | None
    last_rejected_version: int | None
    reconciled_at: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "applied_version": self.applied_version,
            "desired_version": self.desired_version,
            "config_version": self.config_version,
            "etag": self.etag,
            "running_cameras": list(self.running_cameras),
            "last_error": self.last_error,
            "last_rejected_version": self.last_rejected_version,
            "reconciled_at": self.reconciled_at,
        }


AddCameraCallback = Callable[[CameraSpec], None]
UpdateCameraCallback = Callable[[CameraSpec, CameraSpec], None]
RemoveCameraCallback = Callable[[CameraSpec], None]
ValidateCameraCallback = Callable[[str, Mapping[str, Any]], None]


@dataclass(frozen=True, slots=True)
class _DesiredSnapshot:
    payload: dict[str, Any]
    desired_version: int
    config_version: int
    etag: str
    site_id: str | None
    node: dict[str, Any]
    cameras: dict[str, CameraSpec]
    fingerprint: str


def _validate_node_id(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidReconcilerConfigError("node_id must be a string")
    if not value or value != value.strip():
        raise InvalidReconcilerConfigError(
            "node_id must be non-empty without surrounding whitespace"
        )
    if len(value) > 128:
        raise InvalidReconcilerConfigError("node_id is too long")
    if any(character.isspace() or character in "/\\" for character in value):
        raise InvalidReconcilerConfigError("node_id contains invalid characters")
    return value


def _validate_clock(clock: Callable[[], float]) -> None:
    if not callable(clock):
        raise InvalidReconcilerConfigError("clock must be callable")


def _validate_optional_callback(
    value: object,
    name: str,
) -> None:
    if value is not None and not callable(value):
        raise InvalidReconcilerConfigError(f"{name} must be callable or null")


def _positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidReconcilePayloadError(f"{name} must be a positive integer")
    return value


def _diff_paths(
    old: object,
    new: object,
    prefix: str = "",
) -> list[str]:
    paths: list[str] = []
    if isinstance(old, Mapping) and isinstance(new, Mapping):
        keys = sorted(set(old) | set(new), key=str)
        for key in keys:
            key_name = str(key)
            child_prefix = f"{prefix}.{key_name}" if prefix else key_name
            if key not in old or key not in new:
                paths.append(child_prefix)
                continue
            paths.extend(_diff_paths(old[key], new[key], child_prefix))
        return paths
    if (
        isinstance(old, Sequence)
        and not isinstance(old, (str, bytes))
        and isinstance(new, Sequence)
        and not isinstance(new, (str, bytes))
    ):
        if list(old) != list(new):
            paths.append(prefix or "$")
        return paths
    if old != new:
        paths.append(prefix or "$")
    return paths


def _fingerprint_snapshot(
    *,
    node_id: str,
    site_id: str | None,
    node: Mapping[str, Any],
    cameras: Mapping[str, CameraSpec],
) -> str:
    content = {
        "node_id": node_id,
        "site_id": site_id,
        "node": node,
        "cameras": [
            {
                "camera_id": camera_id,
                "site_id": cameras[camera_id].site_id,
                "config": cameras[camera_id].config,
                "policies": cameras[camera_id].policies,
            }
            for camera_id in sorted(cameras)
        ],
    }
    encoded = json.dumps(
        content,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _parse_snapshot(
    payload: Mapping[str, Any],
    *,
    expected_node_id: str,
    validator: ValidateCameraCallback | None,
) -> _DesiredSnapshot:
    if not isinstance(payload, Mapping):
        raise InvalidReconcilePayloadError("desired state must be a mapping")
    raw = copy.deepcopy(dict(payload))
    node_id = raw.get("node_id")
    if node_id != expected_node_id:
        raise InvalidReconcilePayloadError(
            f"desired state targets {node_id!r}, not {expected_node_id!r}"
        )
    desired_version = _positive_int(raw.get("desired_version"), "desired_version")
    config_version = _positive_int(raw.get("config_version"), "config_version")
    etag = raw.get("etag")
    if not isinstance(etag, str) or not etag.strip():
        raise InvalidReconcilePayloadError("etag must be a non-empty string")
    site_id = raw.get("site_id")
    if site_id is not None and (not isinstance(site_id, str) or not site_id.strip()):
        raise InvalidReconcilePayloadError("site_id must be a non-empty string or null")
    node = raw.get("node")
    if not isinstance(node, Mapping):
        raise InvalidReconcilePayloadError("desired state node must be a mapping")
    cameras_raw = raw.get("cameras")
    if not isinstance(cameras_raw, list):
        raise InvalidReconcilePayloadError("desired state cameras must be a list")

    cameras: dict[str, CameraSpec] = {}
    validation_errors: list[str] = []
    invalid_camera_id: str | None = None
    for index, entry in enumerate(cameras_raw):
        if not isinstance(entry, Mapping):
            raise InvalidReconcilePayloadError(
                f"camera entry at index {index} must be a mapping",
                errors=[f"camera entry at index {index} must be a mapping"],
            )
        camera_id = entry.get("camera_id")
        if (
            not isinstance(camera_id, str)
            or not camera_id.strip()
            or camera_id != camera_id.strip()
        ):
            raise InvalidReconcilePayloadError(
                f"camera entry at index {index} has an invalid camera_id",
                errors=[f"camera entry at index {index} has an invalid camera_id"],
            )
        if camera_id in cameras:
            raise InvalidReconcilePayloadError(
                f"duplicate camera allocation: {camera_id}",
                camera_id=camera_id,
                errors=[f"duplicate camera allocation: {camera_id}"],
            )
        config = entry.get("config")
        if not isinstance(config, Mapping):
            raise InvalidReconcilePayloadError(
                f"camera {camera_id!r} config must be a mapping",
                camera_id=camera_id,
                errors=[f"camera {camera_id!r} config must be a mapping"],
            )
        policies = entry.get("policies", {})
        if not isinstance(policies, Mapping):
            raise InvalidReconcilePayloadError(
                f"camera {camera_id!r} policies must be a mapping",
                camera_id=camera_id,
                errors=[f"camera {camera_id!r} policies must be a mapping"],
            )
        camera_site = entry.get("site_id", site_id)
        if camera_site is not None and (
            not isinstance(camera_site, str) or not camera_site.strip()
        ):
            raise InvalidReconcilePayloadError(
                f"camera {camera_id!r} site_id must be a non-empty string or null",
                camera_id=camera_id,
                errors=[
                    f"camera {camera_id!r} site_id must be a non-empty string or null"
                ],
            )
        cameras[camera_id] = CameraSpec(
            camera_id=camera_id,
            site_id=None if camera_site is None else str(camera_site),
            config=copy.deepcopy(dict(config)),
            policies=copy.deepcopy(dict(policies)),
        )

    if validator is not None:
        for camera_id in sorted(cameras):
            try:
                validator(camera_id, copy.deepcopy(cameras[camera_id].config))
            except Exception as err:
                if invalid_camera_id is None:
                    invalid_camera_id = camera_id
                validation_errors.append(f"camera {camera_id!r}: {err}")
    if validation_errors:
        raise InvalidReconcilePayloadError(
            "; ".join(validation_errors),
            camera_id=invalid_camera_id,
            errors=validation_errors,
        )

    fingerprint = _fingerprint_snapshot(
        node_id=expected_node_id,
        site_id=None if site_id is None else str(site_id),
        node=dict(node),
        cameras=cameras,
    )
    return _DesiredSnapshot(
        payload=raw,
        desired_version=desired_version,
        config_version=config_version,
        etag=etag,
        site_id=None if site_id is None else str(site_id),
        node=copy.deepcopy(dict(node)),
        cameras=cameras,
        fingerprint=fingerprint,
    )


class LocalReconciler:
    """Compare desired state with running cameras and apply incremental changes.

    Only changed cameras invoke lifecycle callbacks. Invalid desired state is
    rejected atomically before callbacks run, leaving the last valid config
    and running cameras untouched. The latest valid desired state is persisted
    through ``LocalStateStore`` so an offline restart can restore it.
    """

    def __init__(
        self,
        node_id: str,
        *,
        state_store: LocalStateStore | None = None,
        add_camera: AddCameraCallback | None = None,
        update_camera: UpdateCameraCallback | None = None,
        remove_camera: RemoveCameraCallback | None = None,
        validate_camera: ValidateCameraCallback | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._node_id = _validate_node_id(node_id)
        _validate_clock(clock)
        _validate_optional_callback(add_camera, "add_camera")
        _validate_optional_callback(update_camera, "update_camera")
        _validate_optional_callback(remove_camera, "remove_camera")
        _validate_optional_callback(validate_camera, "validate_camera")
        self._state_store = state_store
        self._add_camera = add_camera
        self._update_camera = update_camera
        self._remove_camera = remove_camera
        self._validate_camera = validate_camera
        self._clock = clock
        self._lock = threading.RLock()
        self._closed = False
        self._state: _DesiredSnapshot | None = None
        self._running: dict[str, CameraSpec] = {}
        self._last_error: str | None = None
        self._last_rejected_version: int | None = None
        self._reconciled_at: float | None = None
        with self._lock:
            self._load_persisted_locked()

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def applied_version(self) -> int:
        with self._lock:
            self._ensure_open_locked()
            return 0 if self._state is None else self._state.desired_version

    @property
    def running_cameras(self) -> tuple[str, ...]:
        with self._lock:
            self._ensure_open_locked()
            return tuple(sorted(self._running))

    @property
    def current_state(self) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open_locked()
            if self._state is None:
                return None
            return copy.deepcopy(self._state.payload)

    def status(self) -> ReconcilerStatus:
        with self._lock:
            self._ensure_open_locked()
            state = self._state
            return ReconcilerStatus(
                node_id=self._node_id,
                applied_version=0 if state is None else state.desired_version,
                desired_version=0 if state is None else state.desired_version,
                config_version=None if state is None else state.config_version,
                etag=None if state is None else state.etag,
                running_cameras=tuple(sorted(self._running)),
                last_error=self._last_error,
                last_rejected_version=self._last_rejected_version,
                reconciled_at=self._reconciled_at,
            )

    def reconcile(self, desired_state: Mapping[str, Any]) -> ReconcileResult:
        """Validate and incrementally apply one versioned desired state."""
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp()
            try:
                snapshot = _parse_snapshot(
                    desired_state,
                    expected_node_id=self._node_id,
                    validator=self._validate_camera,
                )
            except InvalidReconcilePayloadError as err:
                rejected_version = _payload_version(desired_state)
                self._record_rejection_locked(err, rejected_version)
                raise

            state = self._state
            if state is not None:
                if snapshot.desired_version < state.desired_version:
                    error = StaleDesiredStateError(
                        f"desired state version {snapshot.desired_version} is older "
                        f"than applied version {state.desired_version}",
                        received_version=snapshot.desired_version,
                        applied_version=state.desired_version,
                    )
                    self._record_rejection_locked(error, snapshot.desired_version)
                    raise error
                if snapshot.desired_version == state.desired_version:
                    if snapshot.fingerprint != state.fingerprint:
                        conflict_error = InvalidReconcilePayloadError(
                            f"desired state version {snapshot.desired_version} "
                            "conflicts with already applied content",
                            errors=[
                                "desired state version conflicts with applied content"
                            ],
                        )
                        self._record_rejection_locked(
                            conflict_error, snapshot.desired_version
                        )
                        raise conflict_error

            result = self._apply_snapshot_locked(
                snapshot,
                timestamp=timestamp,
                outcome_if_applied=ReconcileOutcome.APPLIED,
                persist=True,
            )
            self._last_error = None
            self._last_rejected_version = None
            self._reconciled_at = timestamp
            return result

    def restore_persisted(self) -> ReconcileResult | None:
        """Restore and start cameras from the latest persisted valid state."""
        with self._lock:
            self._ensure_open_locked()
            if self._state is None:
                self._load_persisted_locked()
            if self._state is None:
                return None
            timestamp = self._timestamp()
            result = self._apply_snapshot_locked(
                self._state,
                timestamp=timestamp,
                outcome_if_applied=ReconcileOutcome.RESTORED,
                persist=False,
            )
            self._last_error = None
            self._reconciled_at = timestamp
            return result

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def __enter__(self) -> LocalReconciler:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _apply_snapshot_locked(
        self,
        snapshot: _DesiredSnapshot,
        *,
        timestamp: float,
        outcome_if_applied: ReconcileOutcome,
        persist: bool,
    ) -> ReconcileResult:
        previous_state = self._state
        actions = self._plan_actions_locked(snapshot)
        unchanged_cameras = tuple(
            camera_id
            for camera_id in sorted(snapshot.cameras)
            if camera_id not in {action.camera_id for action in actions}
            and camera_id in self._running
        )
        node_changed = self._node_changed(previous_state, snapshot)
        changed_paths: list[str] = []
        if node_changed:
            old_node = {} if previous_state is None else previous_state.node
            changed_paths.extend(_diff_paths(old_node, snapshot.node, "node"))
            old_site = None if previous_state is None else previous_state.site_id
            if old_site != snapshot.site_id:
                changed_paths.append("site_id")
        for action in actions:
            changed_paths.extend(action.changed_paths)

        try:
            for action in actions:
                if action.action is CameraActionKind.REMOVE:
                    if self._remove_camera is not None and action.previous is not None:
                        self._remove_camera(copy.deepcopy(action.previous))
                    self._running.pop(action.camera_id, None)
                elif action.action is CameraActionKind.UPDATE:
                    if (
                        self._update_camera is not None
                        and action.current is not None
                        and action.previous is not None
                    ):
                        self._update_camera(
                            copy.deepcopy(action.current),
                            copy.deepcopy(action.previous),
                        )
                    if action.current is not None:
                        self._running[action.camera_id] = copy.deepcopy(action.current)
                elif action.action is CameraActionKind.ADD:
                    if self._add_camera is not None and action.current is not None:
                        self._add_camera(copy.deepcopy(action.current))
                    if action.current is not None:
                        self._running[action.camera_id] = copy.deepcopy(action.current)
        except Exception as err:
            message = f"camera lifecycle callback failed: {err}"
            self._last_error = message
            raise ReconcileApplyError(message, camera_id=action.camera_id) from err

        persisted = False
        if persist and self._state_store is not None:
            if (
                previous_state is None
                or snapshot.desired_version > previous_state.desired_version
            ):
                try:
                    self._state_store.save_config(
                        snapshot.payload,
                        version=snapshot.desired_version,
                        etag=snapshot.etag,
                        node_id=self._node_id,
                    )
                except Exception as err:
                    message = f"failed to persist last valid desired state: {err}"
                    self._last_error = message
                    raise ReconcilerError(message) from err
                persisted = True

        self._state = copy.deepcopy(snapshot)
        applied = bool(actions) or node_changed or previous_state is None
        if not applied:
            outcome = ReconcileOutcome.NOOP
        elif outcome_if_applied is ReconcileOutcome.RESTORED:
            outcome = ReconcileOutcome.RESTORED
        elif (
            previous_state is not None
            and snapshot.fingerprint == previous_state.fingerprint
        ):
            outcome = ReconcileOutcome.APPLIED
        else:
            outcome = outcome_if_applied
        return ReconcileResult(
            outcome=outcome,
            desired_version=snapshot.desired_version,
            applied_version=snapshot.desired_version,
            config_version=snapshot.config_version,
            etag=snapshot.etag,
            actions=tuple(actions),
            unchanged_cameras=unchanged_cameras,
            node_changed=node_changed,
            changed_paths=tuple(dict.fromkeys(changed_paths)),
            persisted=persisted,
            reconciled_at=timestamp,
        )

    def _plan_actions_locked(
        self,
        snapshot: _DesiredSnapshot,
    ) -> list[CameraReconcileAction]:
        actions: list[CameraReconcileAction] = []
        camera_ids = sorted(set(snapshot.cameras) | set(self._running))
        for camera_id in camera_ids:
            desired = snapshot.cameras.get(camera_id)
            running = self._running.get(camera_id)
            if desired is None and running is not None:
                actions.append(
                    CameraReconcileAction(
                        camera_id=camera_id,
                        action=CameraActionKind.REMOVE,
                        previous=copy.deepcopy(running),
                        current=None,
                        changed_paths=(f"cameras.{camera_id}",),
                    )
                )
            elif desired is not None and running is None:
                actions.append(
                    CameraReconcileAction(
                        camera_id=camera_id,
                        action=CameraActionKind.ADD,
                        previous=None,
                        current=copy.deepcopy(desired),
                        changed_paths=(f"cameras.{camera_id}",),
                    )
                )
            elif desired is not None and running is not None and (desired != running):
                paths = self._camera_changed_paths(running, desired)
                actions.append(
                    CameraReconcileAction(
                        camera_id=camera_id,
                        action=CameraActionKind.UPDATE,
                        previous=copy.deepcopy(running),
                        current=copy.deepcopy(desired),
                        changed_paths=tuple(paths),
                    )
                )
        return actions

    @staticmethod
    def _camera_changed_paths(
        previous: CameraSpec,
        current: CameraSpec,
    ) -> list[str]:
        prefix = f"cameras.{current.camera_id}"
        old_payload = {
            "site_id": previous.site_id,
            "config": previous.config,
            "policies": previous.policies,
        }
        new_payload = {
            "site_id": current.site_id,
            "config": current.config,
            "policies": current.policies,
        }
        paths = _diff_paths(old_payload, new_payload, prefix)
        return paths or [prefix]

    @staticmethod
    def _node_changed(
        previous: _DesiredSnapshot | None,
        current: _DesiredSnapshot,
    ) -> bool:
        if previous is None:
            return True
        return previous.node != current.node or previous.site_id != current.site_id

    def _load_persisted_locked(self) -> None:
        if self._state_store is None:
            return
        persisted = self._state_store.load_config(node_id=self._node_id)
        if persisted is None:
            return
        snapshot_payload = copy.deepcopy(persisted.snapshot)
        snapshot_payload.setdefault("desired_version", persisted.version)
        snapshot_payload.setdefault("etag", persisted.etag)
        snapshot_payload.setdefault("node_id", self._node_id)
        try:
            snapshot = _parse_snapshot(
                snapshot_payload,
                expected_node_id=self._node_id,
                validator=None,
            )
        except InvalidReconcilePayloadError as err:
            self._last_error = f"persisted desired state is invalid: {err}"
            self._last_rejected_version = persisted.version
            return
        self._state = snapshot

    def _record_rejection_locked(
        self,
        error: Exception,
        rejected_version: int | None,
    ) -> None:
        self._last_error = str(error)
        if rejected_version is not None:
            self._last_rejected_version = rejected_version

    def _timestamp(self) -> float:
        value = self._clock()
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InvalidReconcilerConfigError("timestamp must be a number")
        timestamp = float(value)
        if not math.isfinite(timestamp) or timestamp < 0.0:
            raise InvalidReconcilerConfigError(
                "timestamp must be finite and non-negative"
            )
        return timestamp

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise ReconcilerClosedError("local reconciler is closed")


def _payload_version(payload: object) -> int | None:
    if not isinstance(payload, Mapping):
        return None
    version = payload.get("desired_version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        return None
    return version
