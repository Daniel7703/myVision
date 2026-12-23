"""Local camera state: the cameras this feature owns and their devices."""

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from myVision.const import CONFIG_DIR

logger = logging.getLogger(__name__)

STATE_PATH = os.path.join(CONFIG_DIR, ".local_camera_state.json")

LocalCameraKind = Literal["device", "browser"]


@dataclass(frozen=True)
class LocalCameraState:
    """State for one camera created by the local camera feature."""

    kind: LocalCameraKind
    version: int = 1
    device: str | None = None
    created_at: float = 0.0
    last_publish_at: float = 0.0


def _parse_state(raw: object) -> LocalCameraState | None:
    """Return a validated entry, or None when the stored shape is invalid."""
    if not isinstance(raw, dict):
        return None

    kind = raw.get("kind")
    if kind not in ("device", "browser"):
        return None

    version = raw.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        return None

    device = raw.get("device")
    if device is not None and (not isinstance(device, str) or not device):
        return None

    created_at = raw.get("created_at", 0.0)
    if isinstance(created_at, bool) or not isinstance(created_at, int | float):
        return None
    if created_at < 0:
        return None

    last_publish_at = raw.get("last_publish_at", 0.0)
    if isinstance(last_publish_at, bool) or not isinstance(
        last_publish_at, int | float
    ):
        return None
    if last_publish_at < 0:
        return None

    return LocalCameraState(
        kind=kind,
        version=version,
        device=device,
        created_at=float(created_at),
        last_publish_at=float(last_publish_at),
    )


class LocalCameraStateStore:
    """Read and write the local camera state atomically under a process lock."""

    def __init__(self, path: str = STATE_PATH) -> None:
        self._path = path
        self._lock = threading.RLock()

    def all(self) -> dict[str, LocalCameraState]:
        """Return every stored camera state, keyed by camera name."""
        with self._lock:
            return self._read_locked()

    def get(self, camera: str) -> LocalCameraState | None:
        """Return one camera's state, or None when it has no entry."""
        with self._lock:
            return self._read_locked().get(camera)

    def put(self, camera: str, state: LocalCameraState) -> None:
        """Store one camera's state, replacing any existing entry."""
        with self._lock:
            cameras = self._read_locked()
            cameras[camera] = state
            self._write_locked(cameras)

    def delete(self, camera: str) -> bool:
        """Remove one camera's state, returning whether an entry existed."""
        with self._lock:
            cameras = self._read_locked()
            if camera not in cameras:
                return False
            del cameras[camera]
            self._write_locked(cameras)
            return True

    def update(
        self,
        camera: str,
        mutator: Callable[[LocalCameraState], LocalCameraState | None],
    ) -> LocalCameraState | None:
        """Atomically transform one camera's state.

        The mutator runs while the lock is held. Returning None leaves the
        stored state unchanged.
        """
        with self._lock:
            cameras = self._read_locked()
            current = cameras.get(camera)
            if current is None:
                return None

            updated = mutator(current)
            if updated is None or updated == current:
                return updated

            cameras[camera] = updated
            self._write_locked(cameras)
            return updated

    def increment_version(self, camera: str) -> int | None:
        """Advance a camera's credential version and return the new version."""
        updated = self.update(
            camera, lambda current: replace(current, version=current.version + 1)
        )
        return None if updated is None else updated.version

    def owned_device(self, device: str) -> str | None:
        """Return the camera that owns a device, if any."""
        for camera, state in self.all().items():
            if state.kind == "device" and state.device == device:
                return camera

        return None

    def _read_locked(self) -> dict[str, LocalCameraState]:
        """Load the state file while the lock is held."""
        try:
            with open(self._path) as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logger.warning("Ignoring unreadable local camera state at %s", self._path)
            return {}

        if not isinstance(data, dict):
            logger.warning("Ignoring invalid local camera state at %s", self._path)
            return {}

        cameras = data.get("cameras")
        if not isinstance(cameras, dict):
            logger.warning("Ignoring invalid local camera state at %s", self._path)
            return {}

        parsed: dict[str, LocalCameraState] = {}
        for camera, raw in cameras.items():
            if not isinstance(camera, str) or not camera:
                continue

            state = _parse_state(raw)
            if state is None:
                logger.warning("Ignoring invalid local camera state for %s", camera)
                continue

            parsed[camera] = state

        return parsed

    def _write_locked(self, cameras: dict[str, LocalCameraState]) -> None:
        """Write the state file atomically while the lock is held."""
        payload = {
            "version": 1,
            "cameras": {
                camera: {
                    "kind": state.kind,
                    "version": state.version,
                    "device": state.device,
                    "created_at": state.created_at,
                    "last_publish_at": state.last_publish_at,
                }
                for camera, state in cameras.items()
            },
        }

        directory = os.path.dirname(self._path) or "."
        os.makedirs(directory, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            mode="w",
            dir=directory,
            prefix=".local_camera_state-",
            suffix=".json",
            delete=False,
        )

        try:
            with handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(handle.name, self._path)
        except OSError:
            try:
                os.unlink(handle.name)
            except OSError:
                pass
            raise


__all__ = [
    "LocalCameraKind",
    "LocalCameraState",
    "LocalCameraStateStore",
    "STATE_PATH",
]
