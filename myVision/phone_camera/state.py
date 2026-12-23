"""The phone camera pairing and publish state kept under /config."""

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace

from myVision.const import CONFIG_DIR

logger = logging.getLogger(__name__)

STATE_PATH = os.path.join(CONFIG_DIR, ".phone_camera_state.json")


@dataclass(frozen=True)
class PhoneCameraState:
    """State for one phone camera.

    The pairing code itself is never stored. Only its hash is kept, so a leaked
    state file cannot be used to pair a new device.
    """

    version: int = 1
    pairing_code_hash: str | None = None
    pairing_expires_at: float = 0.0
    pairing_used: bool = False
    last_publish_at: float = 0.0


def _parse_state(raw: object) -> PhoneCameraState | None:
    """Return a validated entry, or None when the stored shape is invalid."""
    if not isinstance(raw, dict):
        return None

    version = raw.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        return None

    pairing_code_hash = raw.get("pairing_code_hash")
    if pairing_code_hash is not None and not isinstance(pairing_code_hash, str):
        return None

    pairing_expires_at = raw.get("pairing_expires_at", 0.0)
    if isinstance(pairing_expires_at, bool) or not isinstance(
        pairing_expires_at, int | float
    ):
        return None
    if pairing_expires_at < 0:
        return None

    pairing_used = raw.get("pairing_used", False)
    if not isinstance(pairing_used, bool):
        return None

    last_publish_at = raw.get("last_publish_at", 0.0)
    if isinstance(last_publish_at, bool) or not isinstance(
        last_publish_at, int | float
    ):
        return None
    if last_publish_at < 0:
        return None

    return PhoneCameraState(
        version=version,
        pairing_code_hash=pairing_code_hash,
        pairing_expires_at=float(pairing_expires_at),
        pairing_used=pairing_used,
        last_publish_at=float(last_publish_at),
    )


class PhoneCameraStateStore:
    """Read and write the phone camera state atomically under a process lock."""

    def __init__(self, path: str = STATE_PATH) -> None:
        self._path = path
        self._lock = threading.RLock()

    def all(self) -> dict[str, PhoneCameraState]:
        """Return every stored camera state, keyed by camera name."""
        with self._lock:
            return self._read_locked()

    def get(self, camera: str) -> PhoneCameraState | None:
        """Return one camera's state, or None when it has no entry."""
        with self._lock:
            return self._read_locked().get(camera)

    def put(self, camera: str, state: PhoneCameraState) -> None:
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
        mutator: Callable[[PhoneCameraState], PhoneCameraState | None],
    ) -> PhoneCameraState | None:
        """Atomically transform one camera's state.

        The mutator runs while the lock is held. Returning None leaves the
        stored state unchanged, which lets callers reject a pairing code or a
        publish attempt without a separate read followed by a write.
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
        """Advance a camera's credential version and return the new version.

        Publishing tokens carry the version they were issued with. Incrementing
        it therefore revokes every token issued before this call.
        """
        updated = self.update(
            camera, lambda current: replace(current, version=current.version + 1)
        )
        return None if updated is None else updated.version

    def _read_locked(self) -> dict[str, PhoneCameraState]:
        """Load the state file while the lock is held.

        A missing, unreadable, or corrupt file is treated as empty state so a
        later write can repair it.
        """
        try:
            with open(self._path) as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logger.warning("Ignoring unreadable phone camera state at %s", self._path)
            return {}

        if not isinstance(data, dict):
            logger.warning("Ignoring invalid phone camera state at %s", self._path)
            return {}

        cameras = data.get("cameras")
        if not isinstance(cameras, dict):
            logger.warning("Ignoring invalid phone camera state at %s", self._path)
            return {}

        parsed: dict[str, PhoneCameraState] = {}
        for camera, raw in cameras.items():
            if not isinstance(camera, str) or not camera:
                continue

            state = _parse_state(raw)
            if state is None:
                logger.warning(
                    "Ignoring invalid phone camera state for camera %s", camera
                )
                continue

            parsed[camera] = state

        return parsed

    def _write_locked(self, cameras: dict[str, PhoneCameraState]) -> None:
        """Write the state file atomically while the lock is held."""
        payload = {
            "cameras": {
                camera: {
                    "version": state.version,
                    "pairing_code_hash": state.pairing_code_hash,
                    "pairing_expires_at": state.pairing_expires_at,
                    "pairing_used": state.pairing_used,
                    "last_publish_at": state.last_publish_at,
                }
                for camera, state in cameras.items()
            }
        }

        directory = os.path.dirname(self._path) or "."
        fd, temp_path = tempfile.mkstemp(
            prefix=f".{os.path.basename(self._path)}.",
            suffix=".tmp",
            dir=directory,
        )

        try:
            with os.fdopen(fd, "w") as f:
                json.dump(payload, f, indent=2, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())

            os.replace(temp_path, self._path)
        except OSError:
            try:
                os.unlink(temp_path)
            except OSError:
                pass

            raise
