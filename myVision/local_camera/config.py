"""Create and remove server-device local camera configuration entries.

A device camera consumes a go2rtc restream. The go2rtc stream itself runs a
controlled ffmpeg V4L2 capture command that encodes the device to H.264, so
Live, detection and recording all use the same verified restream path.
"""

import logging
import math
import os
import re
import subprocess
from typing import cast

from filelock import FileLock, Timeout
from ruamel.yaml import YAML

from myVision.config import FrigateConfig
from myVision.local_camera.state import LocalCameraStateStore
from myVision.util.builtin import ConfigUpdateError, update_yaml_file_bulk

logger = logging.getLogger(__name__)

GO2RTC_SERVICE_PATH = "/var/run/service/go2rtc"
GO2RTC_RESTART_TIMEOUT_SECONDS = 10

DEFAULT_DEVICE_WIDTH = 1280
DEFAULT_DEVICE_HEIGHT = 720
DEFAULT_DEVICE_FPS = 10
DEFAULT_DETECT_FPS = 5

# Browser cameras negotiate their own capture size, but detection uses a fixed
# size so a resolution change does not restart every detect process.
DEFAULT_BROWSER_WIDTH = 1280
DEFAULT_BROWSER_HEIGHT = 720

# Only formats understood by ffmpeg's v4l2 input are passed through.
_SAFE_INPUT_FORMATS = {
    "mjpeg",
    "yuyv422",
    "nv12",
    "rgb24",
    "gray",
    "h264",
}
_FORMAT_PATTERN = re.compile(r"^[a-z0-9_]+$")


class LocalCameraConfigError(Exception):
    """The local camera configuration could not be updated."""


class LocalCameraExists(LocalCameraConfigError):
    """A camera or go2rtc stream with the requested name already exists."""


class LocalCameraDeviceInUse(LocalCameraConfigError):
    """Another local camera already owns the requested device."""

    def __init__(self, device: str, camera: str) -> None:
        super().__init__(f"{device} is already used by {camera}")
        self.device = device
        self.camera = camera


class LocalCameraConfigTimeout(LocalCameraConfigError):
    """Another process held the config lock for too long."""


class LocalCameraGo2rtcError(LocalCameraConfigError):
    """go2rtc could not be restarted after a configuration change."""


def _capture_fps(fps: float | None) -> int:
    """Clamp the probed frame rate to the supported capture range."""
    if fps is None or not math.isfinite(fps) or fps <= 0:
        return DEFAULT_DEVICE_FPS

    return max(1, min(10, round(fps)))


def go2rtc_source(
    device: str,
    width: int,
    height: int,
    fps: float | None,
    pixel_format: str | None = None,
) -> str:
    """Build the controlled go2rtc exec source for a V4L2 device.

    The source is assembled from validated primitives only: the device path is
    `/dev/videoN`, dimensions are positive integers and the frame rate is a
    bounded number. No shell is involved.
    """
    if not re.fullmatch(r"^/dev/video[0-9]+$", device or ""):
        raise LocalCameraConfigError(f"Invalid device path {device!r}")

    if width < 1 or height < 1:
        raise LocalCameraConfigError("Invalid device dimensions")

    rate = _capture_fps(fps)
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "v4l2",
    ]

    if (
        pixel_format
        and pixel_format in _SAFE_INPUT_FORMATS
        and _FORMAT_PATTERN.fullmatch(pixel_format)
    ):
        command += ["-input_format", pixel_format]

    gop = max(1, round(rate))
    command += [
        "-video_size",
        f"{width}x{height}",
        "-framerate",
        str(rate),
        "-i",
        device,
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-tune",
        "zerolatency",
        "-pix_fmt",
        "yuv420p",
        "-g",
        str(gop),
        "-f",
        "rtsp",
        "{output}",
    ]

    return "exec:" + " ".join(command)


def _camera_config(name: str, width: int, height: int) -> dict:
    """Return the Frigate camera entry for a server device camera."""
    return {
        "enabled": True,
        "ffmpeg": {
            "inputs": [
                {
                    "path": f"rtsp://127.0.0.1:8554/{name}",
                    "input_args": "preset-rtsp-restream",
                    "roles": ["detect", "record"],
                }
            ]
        },
        "detect": {
            "enabled": True,
            "width": width,
            "height": height,
            "fps": DEFAULT_DETECT_FPS,
        },
        "record": {"enabled": True},
        "live": {"streams": {"Stream 1": name}},
    }


def _load_yaml(path: str) -> dict:
    yaml = YAML(typ="safe")
    try:
        with open(path) as f:
            data = yaml.load(f)
    except OSError as err:
        raise LocalCameraConfigError(f"Unable to read config file {path}") from err
    except Exception as err:
        raise LocalCameraConfigError(f"Unable to parse config file {path}") from err

    if data is None:
        return {}

    if not isinstance(data, dict):
        raise LocalCameraConfigError(f"Config file {path} is not a mapping")

    return data


def _streams(data: dict) -> dict:
    go2rtc = data.get("go2rtc")
    if not isinstance(go2rtc, dict):
        return {}
    streams = go2rtc.get("streams")
    return streams if isinstance(streams, dict) else {}


def _restore(config_file: str, old_raw: str) -> None:
    try:
        with open(config_file, "w") as f:
            f.write(old_raw)
    except OSError:
        logger.exception("Failed to restore config file %s", config_file)


def _read_raw(config_file: str) -> str:
    try:
        with open(config_file) as f:
            return f.read()
    except OSError as err:
        raise LocalCameraConfigError(
            f"Unable to read config file {config_file}"
        ) from err


def _parse(config_file: str) -> FrigateConfig:
    try:
        with open(config_file) as f:
            return cast(FrigateConfig, FrigateConfig.parse(f.read()))
    except Exception as err:
        raise LocalCameraConfigError(
            f"Unable to parse config file {config_file}"
        ) from err


def add_device_camera(
    config_file: str,
    name: str,
    device: str,
    width: int,
    height: int,
    fps: float | None,
    pixel_format: str | None,
    state: LocalCameraStateStore,
) -> FrigateConfig:
    """Add a server device camera and its go2rtc capture stream."""
    lock = FileLock(f"{config_file}.lock", timeout=5)

    try:
        with lock:
            old_raw = _read_raw(config_file)
            data = _load_yaml(config_file)

            cameras = data.get("cameras")
            if isinstance(cameras, dict) and name in cameras:
                raise LocalCameraExists(name)

            if name in _streams(data):
                raise LocalCameraExists(name)

            owner = state.owned_device(device)
            if owner is not None:
                raise LocalCameraDeviceInUse(device, owner)

            source = go2rtc_source(device, width, height, fps, pixel_format)
            updates = {
                f"go2rtc.streams.{name}": source,
                f"cameras.{name}": _camera_config(name, width, height),
            }

            _apply(config_file, old_raw, updates)
            config = _parse(config_file)

            streams = config.go2rtc.model_dump().get("streams") or {}
            if (
                name not in config.cameras
                or name not in streams
                or streams.get(name) != source
            ):
                _restore(config_file, old_raw)
                raise LocalCameraConfigError(
                    f"Local camera {name} was not written to the config"
                )

            return config
    except Timeout as err:
        raise LocalCameraConfigTimeout(name) from err


def add_browser_camera(config_file: str, name: str) -> FrigateConfig:
    """Add a browser camera and its empty go2rtc stream.

    The stream is written as YAML null, matching phone cameras, so realtime
    config generation keeps it until a WHIP producer connects.
    """
    lock = FileLock(f"{config_file}.lock", timeout=5)

    try:
        with lock:
            old_raw = _read_raw(config_file)
            data = _load_yaml(config_file)

            cameras = data.get("cameras")
            if isinstance(cameras, dict) and name in cameras:
                raise LocalCameraExists(name)

            if name in _streams(data):
                raise LocalCameraExists(name)

            updates = {
                f"go2rtc.streams.{name}": None,
                f"cameras.{name}": _camera_config(
                    name,
                    DEFAULT_BROWSER_WIDTH,
                    DEFAULT_BROWSER_HEIGHT,
                ),
            }

            _apply(config_file, old_raw, updates)
            config = _parse(config_file)

            streams = config.go2rtc.model_dump().get("streams") or {}
            if name not in config.cameras or name not in streams:
                _restore(config_file, old_raw)
                raise LocalCameraConfigError(
                    f"Local camera {name} was not written to the config"
                )

            return config
    except Timeout as err:
        raise LocalCameraConfigTimeout(name) from err


def update_device_camera(
    config_file: str,
    name: str,
    device: str,
    width: int,
    height: int,
    fps: float | None,
    pixel_format: str | None,
) -> FrigateConfig:
    """Point an existing server device camera at a (possibly new) device."""
    lock = FileLock(f"{config_file}.lock", timeout=5)

    try:
        with lock:
            old_raw = _read_raw(config_file)
            data = _load_yaml(config_file)

            cameras = data.get("cameras")
            if not isinstance(cameras, dict) or name not in cameras:
                raise LocalCameraConfigError(f"Local camera {name} does not exist")

            current = _streams(data).get(name)
            if not isinstance(current, str) or not current.startswith("exec:"):
                raise LocalCameraConfigError(
                    f"Camera {name} is not managed as a server device camera"
                )

            source = go2rtc_source(device, width, height, fps, pixel_format)
            updates = {
                f"go2rtc.streams.{name}": source,
                f"cameras.{name}.detect.width": width,
                f"cameras.{name}.detect.height": height,
                f"cameras.{name}.detect.fps": DEFAULT_DETECT_FPS,
            }

            _apply(config_file, old_raw, updates)
            config = _parse(config_file)

            streams = config.go2rtc.model_dump().get("streams") or {}
            if name not in config.cameras or streams.get(name) != source:
                _restore(config_file, old_raw)
                raise LocalCameraConfigError(
                    f"Local camera {name} was not updated in the config"
                )

            return config
    except Timeout as err:
        raise LocalCameraConfigTimeout(name) from err


def remove_local_camera(config_file: str, name: str) -> FrigateConfig:
    """Remove a local camera and its go2rtc stream.

    Missing keys are skipped so a retry can finish cleanup after a partial
    failure.
    """
    lock = FileLock(f"{config_file}.lock", timeout=5)

    try:
        with lock:
            old_raw = _read_raw(config_file)
            data = _load_yaml(config_file)

            cameras = data.get("cameras")
            updates = {}

            if isinstance(cameras, dict) and name in cameras:
                updates[f"cameras.{name}"] = ""

            if name in _streams(data):
                updates[f"go2rtc.streams.{name}"] = ""

            if updates:
                _apply(config_file, old_raw, updates)

            config = _parse(config_file)
            if name in config.cameras:
                _restore(config_file, old_raw)
                raise LocalCameraConfigError(
                    f"Local camera {name} was not removed from the config"
                )

            return config
    except Timeout as err:
        raise LocalCameraConfigTimeout(name) from err


def _apply(config_file: str, old_raw: str, updates: dict) -> None:
    """Write updates and restore the original file on any failure."""
    try:
        update_yaml_file_bulk(config_file, updates)
    except (ConfigUpdateError, OSError) as err:
        _restore(config_file, old_raw)
        raise LocalCameraConfigError(
            f"Unable to update config file {config_file}"
        ) from err


def restart_go2rtc() -> None:
    """Ask s6 to restart go2rtc so exec capture processes reload."""
    if not os.path.exists(GO2RTC_SERVICE_PATH):
        raise LocalCameraGo2rtcError(
            f"go2rtc service path {GO2RTC_SERVICE_PATH} does not exist"
        )

    try:
        subprocess.run(
            ["s6-svc", "-t", GO2RTC_SERVICE_PATH],
            check=True,
            timeout=GO2RTC_RESTART_TIMEOUT_SECONDS,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError) as err:
        raise LocalCameraGo2rtcError("Unable to restart go2rtc") from err


__all__ = [
    "LocalCameraConfigError",
    "LocalCameraConfigTimeout",
    "LocalCameraDeviceInUse",
    "LocalCameraExists",
    "LocalCameraGo2rtcError",
    "add_browser_camera",
    "add_device_camera",
    "go2rtc_source",
    "remove_local_camera",
    "restart_go2rtc",
    "update_device_camera",
]
