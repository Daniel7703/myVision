"""Create, refresh and remove brand camera configuration entries.

A brand camera is a normal camera that consumes a go2rtc restream of a stream
source the provider resolved. Only a non restricted source is ever written, and
every write goes through the shared validated config writer, so a rejected
configuration never reaches disk and go2rtc never loads an arbitrary source.

A provider failure never touches the configuration: it is recorded on the
binding of the affected camera only, so every other camera keeps streaming,
detecting and recording.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import ruamel.yaml
from fastapi import Request
from ruamel.yaml.error import YAMLError

from myVision.brand_camera.errors import BrandCameraError, BrandCameraFailure
from myVision.brand_camera.providers import get_adapter
from myVision.brand_camera.providers.base import (
    BrandAccountCredentials,
    BrandDevice,
    BrandStream,
)
from myVision.brand_camera.registry import (
    BrandCapability,
    known_provider_ids,
    unsupported_capability_reason,
)
from myVision.brand_camera.state import BrandCameraBinding, BrandCameraStateStore
from myVision.const import REGEX_CAMERA_NAME
from myVision.local_camera.config import (
    DEFAULT_DETECT_FPS,
    LocalCameraGo2rtcError,
    restart_go2rtc,
)
from myVision.util.live_streams import is_valid_go2rtc_stream_name
from myVision.util.services import is_restricted_go2rtc_api_source

logger = logging.getLogger(__name__)

CAMERA_NAME_MAX_LENGTH = 64
DEFAULT_DETECT_WIDTH = 1280
DEFAULT_DETECT_HEIGHT = 720
RESTREAM_INPUT_ARGS = "preset-rtsp-restream"
LIVE_STREAM_LABEL = "Stream 1"

_RESTREAM_PATH = re.compile(
    r"^rtsps?://(?:127\.0\.0\.1|localhost)(?::8554)?/([^/?#]+)", re.IGNORECASE
)


class SharedStreamError(BrandCameraError):
    """A go2rtc stream that more than one camera consumes cannot be rebound.

    Attributes:
        stream_name: The shared go2rtc stream.
        cameras: Every camera that consumes the stream.
    """

    def __init__(self, stream_name: str, cameras: list[str]) -> None:
        super().__init__(
            BrandCameraFailure.shared_stream,
            f"go2rtc stream '{stream_name}' is shared by {', '.join(cameras)}; "
            "unbind the other cameras first",
        )
        self.stream_name = stream_name
        self.cameras = cameras


def valid_camera_name(name: str) -> bool:
    """Return whether a name can be used for a brand camera and its stream."""
    return (
        bool(name)
        and len(name) <= CAMERA_NAME_MAX_LENGTH
        and re.fullmatch(REGEX_CAMERA_NAME, name) is not None
        and is_valid_go2rtc_stream_name(name)
    )


def camera_entry(name: str, width: int | None, height: int | None) -> dict[str, Any]:
    """Return the camera configuration that consumes a brand restream.

    Args:
        name: Camera name, which is also the go2rtc stream name.
        width: Stream width the provider reported, when it reported one.
        height: Stream height the provider reported, when it reported one.

    Returns:
        The camera entry to write to the configuration.
    """
    return {
        "enabled": True,
        "ffmpeg": {
            "inputs": [
                {
                    "path": f"rtsp://127.0.0.1:8554/{name}",
                    "input_args": RESTREAM_INPUT_ARGS,
                    "roles": ["detect", "record"],
                }
            ]
        },
        "detect": {
            "enabled": True,
            "width": width or DEFAULT_DETECT_WIDTH,
            "height": height or DEFAULT_DETECT_HEIGHT,
            "fps": DEFAULT_DETECT_FPS,
        },
        "record": {"enabled": True},
        "live": {"streams": {LIVE_STREAM_LABEL: name}},
    }


def validate_stream_source(source: str) -> None:
    """Refuse a resolved source go2rtc must not load from the API.

    Args:
        source: The stream source a provider resolved.

    Raises:
        BrandCameraError: The source is restricted, holds an undeclared
            variable expansion, or is not a plain string.
    """
    if not isinstance(source, str) or not source.strip():
        raise BrandCameraError(
            BrandCameraFailure.resolution_failed,
            "The provider returned no usable stream source",
        )

    if is_restricted_go2rtc_api_source(source) or "${" in source:
        raise BrandCameraError(
            BrandCameraFailure.resolution_failed,
            "The provider returned a restricted stream source that cannot be written",
        )


def ensure_provider(provider_id: str) -> str:
    """Return a registered provider identifier.

    Args:
        provider_id: Identifier read from an account.

    Returns:
        The identifier.

    Raises:
        BrandCameraError: The provider is not registered.
    """
    if provider_id not in known_provider_ids():
        supported = ", ".join(known_provider_ids()) or "none"
        raise BrandCameraError(
            BrandCameraFailure.unknown_provider,
            f"Brand '{provider_id}' is not supported; supported brands: {supported}",
            provider=provider_id,
        )

    return provider_id


def ensure_capability(provider_id: str, capability: BrandCapability) -> None:
    """Require a capability the provider declares.

    Args:
        provider_id: Identifier of a registered provider.
        capability: Capability the caller wants to use.

    Raises:
        BrandCameraError: The provider does not declare the capability.
    """
    reason = unsupported_capability_reason(provider_id, capability)

    if reason is not None:
        raise BrandCameraError(
            BrandCameraFailure.capability_unsupported,
            reason,
            provider=provider_id,
        )


def account_credentials(config: Any, account_id: str) -> BrandAccountCredentials:
    """Return the saved credentials of one configured account.

    Args:
        config: The running configuration.
        account_id: Identifier of the account.

    Returns:
        The credentials of the account.

    Raises:
        BrandCameraError: The account is not configured.
    """
    accounts = getattr(getattr(config, "brand_cameras", None), "accounts", {}) or {}
    account = accounts.get(account_id)

    if account is None:
        raise BrandCameraError(
            BrandCameraFailure.unknown_account,
            f"Brand account '{account_id}' is not configured",
            account=account_id,
        )

    return BrandAccountCredentials(
        account_id=account_id,
        provider=account.provider,
        values=account.credential_values(),
    )


def account_provider(config: Any, account_id: str) -> str:
    """Return the provider identifier of one configured account."""
    return account_credentials(config, account_id).provider


def resolve_stream(config: Any, account_id: str, device_id: str) -> BrandStream:
    """Resolve the live stream source of one device of an account.

    Args:
        config: The running configuration.
        account_id: Identifier of the configured account.
        device_id: Stable identifier of the device inside the account.

    Returns:
        The resolved stream.

    Raises:
        BrandCameraError: The account, the capability or the provider call
            failed for a classified reason.
    """
    credentials = account_credentials(config, account_id)
    ensure_provider(credentials.provider)
    ensure_capability(credentials.provider, BrandCapability.live_stream)

    stream = get_adapter(credentials.provider).resolve_stream(credentials, device_id)
    validate_stream_source(stream.source)

    return stream


def discover_devices(config: Any, account_id: str) -> list[BrandDevice]:
    """Return the devices one account exposes.

    Args:
        config: The running configuration.
        account_id: Identifier of the configured account.

    Returns:
        The discovered devices.

    Raises:
        BrandCameraError: The account, the capability or the provider call
            failed for a classified reason.
    """
    credentials = account_credentials(config, account_id)
    ensure_provider(credentials.provider)
    ensure_capability(credentials.provider, BrandCapability.discovery)

    devices = get_adapter(credentials.provider).discover(credentials)

    if not devices:
        raise BrandCameraError(
            BrandCameraFailure.no_devices,
            f"Brand account '{account_id}' has no cameras",
            provider=credentials.provider,
            account=account_id,
        )

    return devices


def _running_streams(config: Any) -> dict[str, Any]:
    """Return the go2rtc streams of a running configuration.

    Args:
        config: The running configuration.

    Returns:
        The stream mapping, which is empty when go2rtc declares no stream.
    """
    return getattr(getattr(config, "go2rtc", None), "streams", None) or {}


def go2rtc_stream_names(config: Any) -> set[str]:
    """Return the go2rtc stream names of a running configuration."""
    return {str(name) for name in _running_streams(config)}


def cameras_referencing_stream(config: Any, stream_name: str) -> list[str]:
    """Return the cameras that consume one go2rtc stream.

    A camera consumes a stream when it names it in live.streams or when one of
    its inputs is the restream of that stream.

    Args:
        config: The running configuration.
        stream_name: Name of the go2rtc stream.

    Returns:
        The names of the cameras that consume the stream.
    """
    cameras: list[str] = []

    for camera_name, camera in (getattr(config, "cameras", {}) or {}).items():
        live_streams = getattr(getattr(camera, "live", None), "streams", {}) or {}

        if stream_name in set(live_streams.values()):
            cameras.append(camera_name)
            continue

        for camera_input in (
            getattr(getattr(camera, "ffmpeg", None), "inputs", []) or []
        ):
            match = _RESTREAM_PATH.match(getattr(camera_input, "path", "") or "")

            if match is not None and match.group(1) == stream_name:
                cameras.append(camera_name)
                break

    return sorted(cameras)


def _saved_config_value(*path: str) -> Any | None:
    """Return one value of the saved configuration file.

    A rollback has to restore what was really written before the change, not an
    approximation of it, so the previous camera entry and stream source are read
    from the saved file. Reading never replaces the shared writer: only
    ``apply_config_set`` writes.

    Args:
        path: Keys to walk, in order, from the root of the saved configuration.

    Returns:
        The saved value, or None when the file or the path cannot be read.
    """
    from myVision.api import app as app_module

    find_config_file: Callable[[], str] = getattr(app_module, "find_config_file")

    try:
        with open(find_config_file()) as handle:
            data = ruamel.yaml.YAML(typ="safe").load(handle)
    except (OSError, ValueError, YAMLError):
        logger.warning("Could not read the saved configuration of a brand camera")
        return None

    for key in path:
        if not isinstance(data, dict) or key not in data:
            return None

        data = data[key]

    return data


def _apply_config(
    request: Request, updates: dict[str, Any], *, requires_restart: int = 1
) -> None:
    """Write config updates through the shared validated writer.

    Args:
        request: The request the change belongs to.
        updates: The nested configuration update.
        requires_restart: 1 keeps the change for the next restart, 0 swaps it
            into the running configuration.

    Raises:
        BrandCameraError: The configuration was rejected or could not be
            written. Nothing stays on disk in that case.
    """
    from myVision.api.config_write import apply_config_set
    from myVision.api.defs.request.app_body import AppConfigSetBody

    response = apply_config_set(
        request,
        AppConfigSetBody(
            requires_restart=requires_restart,
            config_data=updates,
        ),
    )

    if response.status_code == 200:
        return

    message = "The configuration could not be updated"

    try:
        payload = json.loads(bytes(response.body).decode())
    except (ValueError, UnicodeDecodeError):
        payload = None

    if isinstance(payload, dict) and isinstance(payload.get("message"), str):
        message = payload["message"]

    failure = (
        BrandCameraFailure.internal
        if response.status_code >= 500
        else BrandCameraFailure.config_invalid
    )
    raise BrandCameraError(failure, message)


def _restart_go2rtc(camera: str) -> None:
    """Restart go2rtc so the written streams are loaded.

    Args:
        camera: Camera the restart belongs to, for the log line.

    Raises:
        BrandCameraError: go2rtc could not be restarted.
    """
    try:
        restart_go2rtc()
    except LocalCameraGo2rtcError as error:
        logger.error("go2rtc did not restart for brand camera %s", camera)
        raise BrandCameraError(
            BrandCameraFailure.go2rtc_restart_failed,
            "go2rtc could not be restarted; the camera was not connected",
        ) from error


def _best_effort_restart(camera: str) -> None:
    """Restart go2rtc after a rollback, without raising."""
    try:
        restart_go2rtc()
    except LocalCameraGo2rtcError:
        logger.warning("go2rtc did not restart while rolling back %s", camera)


def _rollback(
    request: Request,
    updates: dict[str, Any],
    camera: str,
    *,
    requires_restart: int = 1,
) -> None:
    """Undo a configuration change and restore the previous service state."""
    try:
        _apply_config(request, updates, requires_restart=requires_restart)
    except BrandCameraError:
        logger.exception("Failed to roll back the configuration of %s", camera)

    _best_effort_restart(camera)


def record_failure(
    store: BrandCameraStateStore, binding: BrandCameraBinding, error: BrandCameraError
) -> BrandCameraBinding:
    """Record a provider failure on the binding of the affected camera only.

    Args:
        store: The binding store.
        binding: Binding the failure belongs to.
        error: The classified failure.

    Returns:
        The updated binding.
    """
    updated = binding.with_error(error.code, error.message, time.time())

    try:
        store.put(updated)
    except OSError:
        logger.warning(
            "Could not record the failure of brand camera %s", binding.camera
        )

    return updated


def clear_failure(
    store: BrandCameraStateStore, binding: BrandCameraBinding
) -> BrandCameraBinding:
    """Clear the recorded failure of a binding."""
    updated = replace(
        binding,
        last_error=None,
        last_error_code=None,
        last_error_at=None,
        updated_at=time.time(),
    )

    try:
        store.put(updated)
    except OSError:
        logger.warning("Could not clear the failure of brand camera %s", binding.camera)

    return updated


def create_brand_camera(
    request: Request,
    store: BrandCameraStateStore,
    name: str,
    account_id: str,
    device_id: str,
) -> BrandCameraBinding:
    """Create a brand camera, its go2rtc stream and its binding.

    Args:
        request: The request the change belongs to.
        store: The binding store.
        name: Name of the new camera, which is also its go2rtc stream name.
        account_id: Identifier of the configured account.
        device_id: Stable identifier of the device inside the account.

    Returns:
        The stored binding.

    Raises:
        BrandCameraError: The name, the account, the device or the write failed.
            Nothing stays written in that case.
    """
    if not valid_camera_name(name):
        raise BrandCameraError(
            BrandCameraFailure.invalid_name,
            "Camera names must be 1-64 characters and contain only letters, "
            "numbers, underscores, and hyphens",
        )

    config = request.app.frigate_config

    if (
        store.get(name) is not None
        or name in (getattr(config, "cameras", {}) or {})
        or name in go2rtc_stream_names(config)
    ):
        raise BrandCameraError(
            BrandCameraFailure.name_conflict,
            f"A camera or go2rtc stream named {name} already exists",
        )

    credentials = account_credentials(config, account_id)
    stream = resolve_stream(config, account_id, device_id)
    now = time.time()
    binding = BrandCameraBinding(
        camera=name,
        provider=credentials.provider,
        account=account_id,
        device_id=stream.device_id,
        device_name=stream.device_name,
        stream_name=name,
        created_at=now,
        updated_at=now,
    )
    removal = {
        "cameras": {name: None},
        "go2rtc": {"streams": {name: None}},
    }

    _apply_config(
        request,
        {
            "cameras": {name: camera_entry(name, stream.width, stream.height)},
            "go2rtc": {"streams": {name: stream.source}},
        },
    )

    try:
        store.put(binding)
    except OSError as error:
        _rollback(request, removal, name)
        raise BrandCameraError(
            BrandCameraFailure.internal,
            "The camera binding could not be stored",
        ) from error

    try:
        _restart_go2rtc(name)
    except BrandCameraError:
        store.delete(name)
        _rollback(request, removal, name)
        raise

    return binding


def delete_brand_camera(
    request: Request, store: BrandCameraStateStore, camera: str
) -> BrandCameraBinding:
    """Remove a brand camera, its go2rtc stream and its binding.

    Args:
        request: The request the change belongs to.
        store: The binding store.
        camera: Name of the camera to remove.

    Returns:
        The binding that was removed.

    Raises:
        BrandCameraError: The camera is not a brand camera, or the removal
            failed. The configuration is restored in that case.
    """
    binding = store.get(camera)

    if binding is None:
        raise BrandCameraError(
            BrandCameraFailure.unknown_camera,
            f"Camera '{camera}' is not a brand camera",
        )

    config = request.app.frigate_config
    others = [
        name
        for name in cameras_referencing_stream(config, binding.stream_name)
        if name != camera
    ]
    removal: dict[str, Any] = {"cameras": {camera: None}}

    if not others:
        removal["go2rtc"] = {"streams": {binding.stream_name: None}}

    previous_camera = _saved_config_value("cameras", camera)
    restore: dict[str, Any] = {
        "cameras": {
            camera: previous_camera
            if isinstance(previous_camera, dict)
            else camera_entry(camera, None, None)
        },
    }

    if not others:
        current = _saved_config_value("go2rtc", "streams", binding.stream_name)

        if current is None:
            current = _running_streams(config).get(binding.stream_name)

        if current is not None:
            restore["go2rtc"] = {"streams": {binding.stream_name: current}}

    _apply_config(request, removal)

    try:
        _restart_go2rtc(camera)
    except BrandCameraError:
        _rollback(request, restore, camera)
        raise

    store.delete(camera)

    return binding


def refresh_brand_camera(
    request: Request, store: BrandCameraStateStore, camera: str
) -> BrandCameraBinding:
    """Re-resolve the stream source of a brand camera and reload go2rtc.

    Args:
        request: The request the change belongs to.
        store: The binding store.
        camera: Name of the camera to refresh.

    Returns:
        The updated binding.

    Raises:
        BrandCameraError: The camera is not a brand camera, or the provider
            call or the write failed. A provider failure is recorded on the
            binding and leaves the configuration untouched.
    """
    binding = store.get(camera)

    if binding is None:
        raise BrandCameraError(
            BrandCameraFailure.unknown_camera,
            f"Camera '{camera}' is not a brand camera",
        )

    return _rebind(request, store, binding, binding.account, binding.device_id)


def change_brand_binding(
    request: Request,
    store: BrandCameraStateStore,
    camera: str,
    account_id: str,
    device_id: str,
) -> BrandCameraBinding:
    """Point a brand camera at another account or device.

    Args:
        request: The request the change belongs to.
        store: The binding store.
        camera: Name of the camera to rebind.
        account_id: Identifier of the configured account.
        device_id: Stable identifier of the device inside the account.

    Returns:
        The updated binding.

    Raises:
        BrandCameraError: The camera is not a brand camera, the stream is
            shared, or the provider call or the write failed.
    """
    binding = store.get(camera)

    if binding is None:
        raise BrandCameraError(
            BrandCameraFailure.unknown_camera,
            f"Camera '{camera}' is not a brand camera",
        )

    shared = cameras_referencing_stream(request.app.frigate_config, binding.stream_name)

    if len(shared) > 1:
        raise SharedStreamError(binding.stream_name, shared)

    return _rebind(request, store, binding, account_id, device_id)


def _rebind(
    request: Request,
    store: BrandCameraStateStore,
    binding: BrandCameraBinding,
    account_id: str,
    device_id: str,
) -> BrandCameraBinding:
    """Resolve a new stream source, write it and reload go2rtc."""
    config = request.app.frigate_config

    try:
        credentials = account_credentials(config, account_id)
        stream = resolve_stream(config, account_id, device_id)
    except BrandCameraError as error:
        record_failure(store, binding, error)
        raise

    now = time.time()
    updated = replace(
        binding,
        provider=credentials.provider,
        account=account_id,
        device_id=stream.device_id,
        device_name=stream.device_name,
        updated_at=now,
        last_error=None,
        last_error_code=None,
        last_error_at=None,
    )
    previous_source = _saved_config_value("go2rtc", "streams", binding.stream_name)

    if previous_source is None:
        previous_source = _running_streams(config).get(binding.stream_name)

    _apply_config(
        request,
        {"go2rtc": {"streams": {binding.stream_name: stream.source}}},
        requires_restart=0,
    )

    try:
        _restart_go2rtc(binding.camera)
    except BrandCameraError:
        if previous_source is not None:
            _rollback(
                request,
                {"go2rtc": {"streams": {binding.stream_name: previous_source}}},
                binding.camera,
                requires_restart=0,
            )
        raise

    try:
        store.put(updated)
    except OSError as error:
        logger.warning("Could not store the new binding of %s", binding.camera)

        # the stored binding still points at the previous device, so the written
        # source has to go back as well or the camera would stream a device the
        # state file does not know about
        if previous_source is not None:
            _rollback(
                request,
                {"go2rtc": {"streams": {binding.stream_name: previous_source}}},
                binding.camera,
                requires_restart=0,
            )

        raise BrandCameraError(
            BrandCameraFailure.internal,
            "The camera binding could not be stored",
        ) from error

    return updated


def save_brand_account(
    request: Request,
    account_id: str,
    provider: str,
    credentials: dict[str, Any],
) -> None:
    """Save one brand account through the shared validated writer.

    Args:
        request: The request the change belongs to.
        account_id: Identifier of the account.
        provider: Identifier of the registered provider.
        credentials: Declared credential field values. A field that still holds
            the redaction sentinel keeps its saved value, and an empty value
            clears the field.

    Raises:
        BrandCameraError: The provider is unknown or the configuration was
            rejected. Nothing stays on disk in that case.
    """
    ensure_provider(provider)

    _apply_config(
        request,
        {
            "brand_cameras": {
                "accounts": {account_id: {"provider": provider, **credentials}}
            }
        },
        requires_restart=0,
    )


__all__ = [
    "CAMERA_NAME_MAX_LENGTH",
    "DEFAULT_DETECT_FPS",
    "DEFAULT_DETECT_HEIGHT",
    "DEFAULT_DETECT_WIDTH",
    "LIVE_STREAM_LABEL",
    "RESTREAM_INPUT_ARGS",
    "SharedStreamError",
    "account_credentials",
    "account_provider",
    "camera_entry",
    "cameras_referencing_stream",
    "change_brand_binding",
    "clear_failure",
    "create_brand_camera",
    "delete_brand_camera",
    "discover_devices",
    "ensure_capability",
    "ensure_provider",
    "go2rtc_stream_names",
    "record_failure",
    "refresh_brand_camera",
    "resolve_stream",
    "save_brand_account",
    "valid_camera_name",
    "validate_stream_source",
]
