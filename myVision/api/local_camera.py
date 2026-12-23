"""Admin APIs for local cameras hosted by myVision.

A local camera is either a V4L2 device attached to the server or a camera in
the browser of the administrator who created it. Device discovery is
server-side only: request bodies can reference a device, but never an
arbitrary path.
"""

import logging
import os
import re
import time

import requests
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from myVision.api.auth import require_role
from myVision.api.config_util import swap_runtime_config
from myVision.api.defs.request.app_body import (
    LocalCameraCreateBody,
    LocalCameraProbeBody,
)
from myVision.api.defs.response.local_camera_response import (
    LocalCameraCreateResponse,
    LocalCameraDeleteResponse,
    LocalCameraDevicesResponse,
    LocalCameraMutationResponse,
    LocalCameraProbeResponse,
    LocalCamerasResponse,
    LocalCameraStatus,
    LocalCameraTokenResponse,
)
from myVision.api.defs.tags import Tags
from myVision.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateTopic,
)
from myVision.const import REGEX_CAMERA_NAME
from myVision.local_camera.config import (
    LocalCameraConfigError,
    LocalCameraConfigTimeout,
    LocalCameraDeviceInUse,
    LocalCameraExists,
    LocalCameraGo2rtcError,
    add_browser_camera,
    add_device_camera,
    remove_local_camera,
    restart_go2rtc,
)
from myVision.local_camera.devices import (
    SYSFS_VIDEO4LINUX,
    LocalCameraDeviceError,
    VideoDevice,
    enumerate_devices,
    probe_device,
)
from myVision.local_camera.state import LocalCameraState, LocalCameraStateStore
from myVision.local_camera.tokens import (
    LOCAL_CAMERA_TOKEN_TTL_SECONDS,
    create_publish_token,
)
from myVision.util.config import find_config_file

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.local_camera])

DEVICE_CACHE_SECONDS = 5.0
GO2RTC_STREAMS_URL = "http://127.0.0.1:1984/api/streams"


def _device_error(error: LocalCameraDeviceError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={
            "success": False,
            "code": error.code,
            "message": error.message,
        },
    )


def _cached_devices(request: Request, refresh: bool = False) -> list[VideoDevice]:
    """Return recently enumerated devices, refreshing the short-lived cache."""
    now = time.monotonic()
    cached = getattr(request.app.state, "local_camera_devices", None)

    if not refresh and cached is not None and now - cached[0] < DEVICE_CACHE_SECONDS:
        return cached[1]

    devices = enumerate_devices(request.app.frigate_config.ffmpeg)
    request.app.state.local_camera_devices = (now, devices)
    return devices


def _device_payload(device: VideoDevice) -> dict:
    return device.as_dict()


def _store(request: Request) -> LocalCameraStateStore:
    store = getattr(request.app.state, "local_camera_state_store", None)
    if store is None:
        store = LocalCameraStateStore()
        request.app.state.local_camera_state_store = store
    return store


def _streams(request: Request) -> dict:
    go2rtc = request.app.frigate_config.go2rtc
    return getattr(go2rtc, "streams", None) or {}


def _online_cameras() -> set[str]:
    """Return go2rtc streams that currently have at least one producer."""
    try:
        response = requests.get(GO2RTC_STREAMS_URL, timeout=1)
    except requests.RequestException:
        return set()

    if response.status_code != 200:
        return set()

    try:
        data = response.json()
    except ValueError:
        return set()

    if not isinstance(data, dict):
        return set()

    online: set[str] = set()
    for name, stream in data.items():
        if isinstance(stream, dict) and stream.get("producers"):
            online.add(name)

    return online


def _summary(
    camera: str,
    state: LocalCameraState,
    configured: bool,
    stream_configured: bool,
    online: bool,
    device_available: bool | None = None,
    error: str | None = None,
) -> dict:
    return {
        "camera": camera,
        "kind": state.kind,
        "device": state.device,
        "version": state.version,
        "configured": configured,
        "stream_configured": stream_configured,
        "online": online,
        "device_available": device_available,
        "last_publish_at": state.last_publish_at or None,
        "never_published": state.last_publish_at == 0,
        "error": error,
    }


def _device_availability(
    request: Request, state: LocalCameraState
) -> tuple[bool | None, str | None]:
    """Return whether the state's device is still a usable capture device."""
    if state.kind != "device":
        return None, None

    if not state.device:
        return False, "No device is recorded for this camera"

    try:
        devices = _cached_devices(request)
    except Exception:
        logger.exception("Failed to enumerate devices for %s", state.device)
        return None, "Unable to check the device"

    for device in devices:
        if device.path == state.device:
            if device.available:
                return True, None
            return False, device.error or f"Device {state.device} is not available"

    return False, f"Device {state.device} is not present"


def _status_error(
    state: LocalCameraState,
    configured: bool,
    stream_configured: bool,
    online: bool,
    device_error: str | None,
) -> str | None:
    if not configured:
        return "Camera configuration is missing"

    if not stream_configured:
        return "The go2rtc stream is missing"

    if state.kind == "device":
        if device_error is not None:
            return device_error
        if not online:
            return "The device is not producing video"
        return None

    if online:
        return None

    if state.last_publish_at == 0:
        return None

    return "Browser publishing has stopped"


def _camera_summary(request: Request, camera: str, state: LocalCameraState) -> dict:
    configured = camera in request.app.frigate_config.cameras
    stream_configured = camera in _streams(request)
    online = camera in _online_cameras()
    device_available, device_error = _device_availability(request, state)
    return _summary(
        camera,
        state,
        configured=configured,
        stream_configured=stream_configured,
        online=online,
        device_available=device_available,
        error=_status_error(
            state,
            configured,
            stream_configured,
            online,
            device_error,
        ),
    )


def _error(message: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        content={"success": False, "message": message},
        status_code=status_code,
    )


def _valid_name(name: str) -> bool:
    return (
        bool(name)
        and len(name) <= 64
        and re.fullmatch(REGEX_CAMERA_NAME, name) is not None
    )


def _publish(
    request: Request,
    update_type: CameraConfigUpdateEnum,
    name: str,
    camera_config,
) -> None:
    publisher = getattr(request.app, "config_publisher", None)
    if publisher is None or camera_config is None:
        return

    publisher.publish_update(
        CameraConfigUpdateTopic(update_type, name),
        camera_config,
    )


def _rollback_create(
    request: Request, config_file: str, camera: str, restart: bool = False
) -> None:
    """Best-effort removal of a config entry that could not become active."""
    try:
        restored = remove_local_camera(config_file, camera)
        swap_runtime_config(request.app, restored)
    except Exception:
        logger.exception("Failed to roll back local camera %s", camera)

    _store(request).delete(camera)

    if restart:
        try:
            restart_go2rtc()
        except LocalCameraGo2rtcError:
            logger.warning(
                "go2rtc did not restart while rolling back local camera %s",
                camera,
            )


def _auth_ready(request: Request) -> bool:
    return request.app.frigate_config.auth.enabled and request.app.jwt_token is not None


def _publish_token(request: Request, camera: str, state: LocalCameraState) -> dict:
    now = int(time.time())
    expires_at = now + LOCAL_CAMERA_TOKEN_TTL_SECONDS
    token = create_publish_token(
        request.app.jwt_token,
        camera,
        state.version,
        kind=state.kind,
        now=now,
        expires_at=expires_at,
    )
    return {
        "device_token": token,
        "token_type": "Bearer",
        "expires_at": expires_at,
        "publish_path": f"/api/go2rtc/webrtc?dst={camera}",
    }


@router.get(
    "/local_cameras/devices",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=LocalCameraDevicesResponse,
)
def get_local_camera_devices(request: Request, refresh: bool = False):
    """List the V4L2 capture devices exposed to myVision.

    Unreadable devices are returned with an explanatory error instead of
    failing the whole request.
    """
    devices = _cached_devices(request, refresh=refresh)
    return {
        "devices": [_device_payload(device) for device in devices],
        "sysfs_available": os.path.isdir(SYSFS_VIDEO4LINUX),
    }


@router.post(
    "/local_cameras/probe",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=LocalCameraProbeResponse,
)
def probe_local_camera_device(request: Request, body: LocalCameraProbeBody):
    """Probe one device that is still present in the current enumeration."""
    try:
        device = probe_device(body.path, request.app.frigate_config.ffmpeg)
    except LocalCameraDeviceError as error:
        logger.warning(
            "Local camera probe failed: path=%r code=%s", body.path, error.code
        )
        return _device_error(error)

    return {"success": True, "device": _device_payload(device)}


@router.post(
    "/local_cameras/cameras",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=LocalCameraCreateResponse,
)
def create_local_camera(request: Request, body: LocalCameraCreateBody):
    """Create a server device or browser camera managed by this feature."""
    name = body.name.strip()

    if not _valid_name(name):
        return _error(
            "Camera names must be 1-64 characters and contain only letters, "
            "numbers, underscores, and hyphens",
            400,
        )

    store = _store(request)
    if (
        store.get(name) is not None
        or name in request.app.frigate_config.cameras
        or name in _streams(request)
    ):
        return _error(f"A camera named {name} already exists", 409)

    config_file = find_config_file()

    if body.kind == "device":
        device = body.device or ""
        owner = store.owned_device(device)
        if owner is not None:
            return _error(f"{device} is already used by {owner}", 409)

        try:
            probed = probe_device(device, request.app.frigate_config.ffmpeg)
        except LocalCameraDeviceError as error:
            logger.warning(
                "Local camera creation failed: path=%r code=%s",
                device,
                error.code,
            )
            return _device_error(error)

        try:
            new_config = add_device_camera(
                config_file,
                name,
                device,
                probed.width or 1280,
                probed.height or 720,
                probed.fps,
                probed.pixel_format,
                store,
            )
        except LocalCameraExists:
            return _error(f"A camera named {name} already exists", 409)
        except LocalCameraDeviceInUse as error:
            return _error(f"{error.device} is already used by {error.camera}", 409)
        except LocalCameraConfigTimeout:
            return _error("Another process is currently updating the config", 409)
        except LocalCameraConfigError:
            logger.exception("Failed to add local camera %s to config", name)
            return _error("Unable to update the camera configuration", 500)

        try:
            store.put(
                name,
                LocalCameraState(
                    kind="device",
                    device=device,
                    created_at=time.time(),
                ),
            )
        except Exception:
            logger.exception("Failed to initialize local camera %s", name)
            _rollback_create(request, config_file, name)
            return _error("Unable to initialize the local camera", 500)

        swap_runtime_config(request.app, new_config)

        try:
            restart_go2rtc()
        except LocalCameraGo2rtcError:
            logger.exception("Failed to restart go2rtc for local camera %s", name)
            _rollback_create(request, config_file, name, restart=True)
            return _error("Unable to restart go2rtc", 503)

        _publish(
            request, CameraConfigUpdateEnum.add, name, new_config.cameras.get(name)
        )

        state = store.get(name)
        return {
            "success": True,
            "camera": _camera_summary(request, name, state),
        }

    if not _auth_ready(request):
        return _error("Browser camera publishing requires authentication", 503)

    try:
        new_config = add_browser_camera(config_file, name)
    except LocalCameraExists:
        return _error(f"A camera named {name} already exists", 409)
    except LocalCameraConfigTimeout:
        return _error("Another process is currently updating the config", 409)
    except LocalCameraConfigError:
        logger.exception("Failed to add browser camera %s to config", name)
        return _error("Unable to update the camera configuration", 500)

    try:
        store.put(
            name,
            LocalCameraState(kind="browser", created_at=time.time()),
        )
    except Exception:
        logger.exception("Failed to initialize browser camera %s", name)
        _rollback_create(request, config_file, name)
        return _error("Unable to initialize the local camera", 500)

    swap_runtime_config(request.app, new_config)

    state = store.get(name)
    try:
        token = _publish_token(request, name, state)
    except ValueError:
        logger.exception("Failed to issue a publish token for %s", name)
        _rollback_create(request, config_file, name)
        return _error("Unable to issue a publish token", 500)

    try:
        restart_go2rtc()
    except LocalCameraGo2rtcError:
        logger.exception("Failed to restart go2rtc for local camera %s", name)
        _rollback_create(request, config_file, name, restart=True)
        return _error("Unable to restart go2rtc", 503)

    _publish(request, CameraConfigUpdateEnum.add, name, new_config.cameras.get(name))

    return {
        "success": True,
        "camera": _camera_summary(request, name, state),
        **token,
    }


@router.get(
    "/local_cameras/cameras",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=LocalCamerasResponse,
)
def get_local_cameras(request: Request):
    """Return every local camera with its current device and publish status."""
    return {
        "cameras": [
            _camera_summary(request, camera, state)
            for camera, state in sorted(_store(request).all().items())
        ]
    }


@router.get(
    "/local_cameras/cameras/{camera}",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=LocalCameraStatus,
)
def get_local_camera(request: Request, camera: str):
    """Return one local camera's state and publish status."""
    state = _store(request).get(camera)
    if state is None:
        return _error(f"Local camera {camera} not found", 404)

    return _camera_summary(request, camera, state)


@router.delete(
    "/local_cameras/cameras/{camera}",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=LocalCameraDeleteResponse,
)
def delete_local_camera(request: Request, camera: str):
    """Delete a local camera, its stream, and its state."""
    store = _store(request)
    state = store.get(camera)
    old_camera_config = request.app.frigate_config.cameras.get(camera)

    if state is None:
        return _error(f"Local camera {camera} not found", 404)

    config_file = find_config_file()

    try:
        new_config = remove_local_camera(config_file, camera)
    except LocalCameraConfigTimeout:
        return _error("Another process is currently updating the config", 409)
    except LocalCameraConfigError:
        logger.exception("Failed to remove local camera %s from config", camera)
        return _error("Unable to update the camera configuration", 500)

    swap_runtime_config(request.app, new_config)
    _publish(request, CameraConfigUpdateEnum.remove, camera, old_camera_config)

    try:
        restart_go2rtc()
    except LocalCameraGo2rtcError:
        logger.exception("Failed to restart go2rtc after deleting %s", camera)
        # Keep the state entry so retrying can finish the cleanup.
        return _error(
            "Camera config was removed but go2rtc could not be restarted",
            503,
        )

    store.delete(camera)
    return {"success": True}


@router.post(
    "/local_cameras/cameras/{camera}/publish-token",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=LocalCameraTokenResponse,
)
def create_local_camera_publish_token(request: Request, camera: str):
    """Issue a fresh short-lived publish token for a browser camera."""
    store = _store(request)
    state = store.get(camera)

    if state is None:
        return _error(f"Local camera {camera} not found", 404)

    if state.kind != "browser":
        return _error(f"Local camera {camera} does not publish from a browser", 409)

    if camera not in request.app.frigate_config.cameras:
        return _error(f"Local camera {camera} is not configured", 409)

    if not _auth_ready(request):
        return _error("Browser camera publishing requires authentication", 503)

    try:
        token = _publish_token(request, camera, state)
    except ValueError:
        logger.exception("Failed to issue a publish token for %s", camera)
        return _error("Unable to issue a publish token", 500)

    return {
        "success": True,
        "camera": _camera_summary(request, camera, state),
        **token,
    }


@router.delete(
    "/local_cameras/cameras/{camera}/publish-token",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=LocalCameraMutationResponse,
)
def revoke_local_camera_publish_token(request: Request, camera: str):
    """Revoke every publish token issued for a browser camera."""
    store = _store(request)
    state = store.get(camera)

    if state is None:
        return _error(f"Local camera {camera} not found", 404)

    if state.kind != "browser":
        return _error(f"Local camera {camera} does not publish from a browser", 409)

    updated_version = store.increment_version(camera)
    if updated_version is None:
        return _error(f"Local camera {camera} not found", 404)

    # go2rtc has no API to close a single WHIP producer, so restart the
    # service to guarantee an active session is stopped.
    try:
        restart_go2rtc()
    except LocalCameraGo2rtcError:
        logger.exception("Failed to restart go2rtc after revoking %s", camera)
        # The version is already incremented, so old tokens are invalid even
        # if the active session could not be closed yet.
        return _error(
            "Publish tokens were revoked but go2rtc could not be restarted",
            503,
        )

    state = store.get(camera)
    return {
        "success": True,
        "camera": _camera_summary(request, camera, state),
    }
