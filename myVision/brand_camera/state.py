"""Brand camera state: which camera is bound to which account and device.

The bindings live in their own file next to the config, never in the config
itself: a binding changes without a config rewrite, and source identification
reads this file first so a brand camera is never mistaken for a custom one.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace

from myVision.const import CONFIG_DIR

logger = logging.getLogger(__name__)

STATE_PATH = os.path.join(CONFIG_DIR, ".brand_camera_state.json")

STATE_VERSION = 1


@dataclass(frozen=True)
class BrandCameraBinding:
    """The binding of one camera to a provider account and device.

    Attributes:
        camera: Name of the camera in the configuration.
        provider: Identifier of the registered provider.
        account: Identifier of the configured brand account.
        device_id: Stable identifier of the device inside the account.
        device_name: Display name the provider reported for the device.
        stream_name: go2rtc stream this camera consumes.
        created_at: Unix time the binding was created.
        updated_at: Unix time the binding last changed.
        last_error: Readable reason of the last failure, when there was one.
        last_error_code: Failure category of the last failure.
        last_error_at: Unix time of the last failure.
    """

    camera: str
    provider: str
    account: str
    device_id: str
    device_name: str
    stream_name: str
    created_at: float = 0.0
    updated_at: float = 0.0
    last_error: str | None = None
    last_error_code: str | None = None
    last_error_at: float | None = None

    def with_error(
        self, code: str | None, message: str | None, at: float
    ) -> BrandCameraBinding:
        """Return a copy that records, or clears, the last failure."""
        return replace(
            self,
            last_error=message,
            last_error_code=code,
            last_error_at=None if code is None else at,
        )


def _optional_str(raw: object) -> str | None:
    return raw if isinstance(raw, str) and raw else None


def _optional_number(raw: object) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None

    return float(raw)


def _required_str(raw: object) -> str | None:
    return raw if isinstance(raw, str) and raw else None


def _parse_binding(camera: str, raw: object) -> BrandCameraBinding | None:
    """Return a validated binding, or None when the stored shape is invalid."""
    if not isinstance(raw, dict):
        return None

    provider = _required_str(raw.get("provider"))
    account = _required_str(raw.get("account"))
    device_id = _required_str(raw.get("device_id"))
    stream_name = _required_str(raw.get("stream_name"))

    if provider is None or account is None or device_id is None or stream_name is None:
        return None

    device_name = raw.get("device_name")
    created_at = _optional_number(raw.get("created_at", 0.0)) or 0.0
    updated_at = _optional_number(raw.get("updated_at", 0.0)) or 0.0

    return BrandCameraBinding(
        camera=camera,
        provider=provider,
        account=account,
        device_id=device_id,
        device_name=device_name if isinstance(device_name, str) else "",
        stream_name=stream_name,
        created_at=created_at,
        updated_at=updated_at,
        last_error=_optional_str(raw.get("last_error")),
        last_error_code=_optional_str(raw.get("last_error_code")),
        last_error_at=_optional_number(raw.get("last_error_at")),
    )


class BrandCameraStateStore:
    """Read and write the brand camera bindings atomically under a lock."""

    def __init__(self, path: str = STATE_PATH) -> None:
        self._path = path
        self._lock = threading.RLock()

    @property
    def path(self) -> str:
        """Return the path of the state file."""
        return self._path

    def all(self) -> dict[str, BrandCameraBinding]:
        """Return every stored binding, keyed by camera name."""
        with self._lock:
            return self._read_locked()

    def get(self, camera: str) -> BrandCameraBinding | None:
        """Return one camera's binding, or None when it has no entry."""
        with self._lock:
            return self._read_locked().get(camera)

    def put(self, binding: BrandCameraBinding) -> None:
        """Store one binding, replacing any existing entry for its camera."""
        with self._lock:
            bindings = self._read_locked()
            bindings[binding.camera] = binding
            self._write_locked(bindings)

    def delete(self, camera: str) -> bool:
        """Remove one camera's binding, returning whether an entry existed."""
        with self._lock:
            bindings = self._read_locked()

            if camera not in bindings:
                return False

            del bindings[camera]
            self._write_locked(bindings)
            return True

    def update(
        self,
        camera: str,
        mutator: Callable[[BrandCameraBinding], BrandCameraBinding | None],
    ) -> BrandCameraBinding | None:
        """Atomically transform one camera's binding.

        The mutator runs while the lock is held. Returning None leaves the
        stored binding unchanged.
        """
        with self._lock:
            bindings = self._read_locked()
            current = bindings.get(camera)

            if current is None:
                return None

            updated = mutator(current)

            if updated is None or updated == current:
                return updated

            bindings[camera] = updated
            self._write_locked(bindings)
            return updated

    def cameras_for_account(self, account: str) -> list[str]:
        """Return the cameras bound to one account, in camera name order."""
        return sorted(
            camera
            for camera, binding in self.all().items()
            if binding.account == account
        )

    def camera_for_device(self, account: str, device_id: str) -> str | None:
        """Return the camera already bound to one device of an account.

        Args:
            account: Identifier of the configured account.
            device_id: Stable identifier of the device inside the account.

        Returns:
            The camera name, or None when the device is not bound yet.
        """
        for camera, binding in self.all().items():
            if binding.account == account and binding.device_id == device_id:
                return camera

        return None

    def stream_names(self) -> tuple[str, ...]:
        """Return the go2rtc stream names that belong to brand cameras."""
        return tuple(
            binding.stream_name
            for binding in self.all().values()
            if binding.stream_name
        )

    def _read_locked(self) -> dict[str, BrandCameraBinding]:
        """Load the state file while the lock is held."""
        try:
            with open(self._path) as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logger.warning("Ignoring unreadable brand camera state at %s", self._path)
            return {}

        if not isinstance(data, dict):
            logger.warning("Ignoring invalid brand camera state at %s", self._path)
            return {}

        cameras = data.get("cameras")

        if not isinstance(cameras, dict):
            logger.warning("Ignoring invalid brand camera state at %s", self._path)
            return {}

        parsed: dict[str, BrandCameraBinding] = {}

        for camera, raw in cameras.items():
            if not isinstance(camera, str) or not camera:
                continue

            binding = _parse_binding(camera, raw)

            if binding is None:
                logger.warning("Ignoring invalid brand camera state for %s", camera)
                continue

            parsed[camera] = binding

        return parsed

    def _write_locked(self, bindings: dict[str, BrandCameraBinding]) -> None:
        """Write the state file atomically while the lock is held."""
        payload = {
            "version": STATE_VERSION,
            "cameras": {
                camera: {
                    "provider": binding.provider,
                    "account": binding.account,
                    "device_id": binding.device_id,
                    "device_name": binding.device_name,
                    "stream_name": binding.stream_name,
                    "created_at": binding.created_at,
                    "updated_at": binding.updated_at,
                    "last_error": binding.last_error,
                    "last_error_code": binding.last_error_code,
                    "last_error_at": binding.last_error_at,
                }
                for camera, binding in bindings.items()
            },
        }

        directory = os.path.dirname(self._path) or "."
        os.makedirs(directory, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            mode="w",
            dir=directory,
            prefix=".brand_camera_state-",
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
    "STATE_PATH",
    "STATE_VERSION",
    "BrandCameraBinding",
    "BrandCameraStateStore",
]
