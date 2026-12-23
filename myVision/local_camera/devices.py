"""Enumerate and probe V4L2 capture devices on the myVision host.

Only devices discovered under `/sys/class/video4linux` are accepted. Callers
never supply arbitrary paths, and every device path is validated against the
current enumeration before it is opened.
"""

import fcntl
import json
import logging
import os
import re
import struct
import time
from dataclasses import dataclass, field

from myVision.config import FfmpegConfig
from myVision.util.services import ffprobe_stream

logger = logging.getLogger(__name__)

SYSFS_VIDEO4LINUX = "/sys/class/video4linux"
DEVICE_PATH_PATTERN = re.compile(r"^/dev/video[0-9]+$")

# videodev2.h ioctl numbers and capability bits.
VIDIOC_QUERYCAP = 0x80685600
VIDIOC_ENUM_FMT = 0xC0405602
V4L2_CAP_VIDEO_CAPTURE = 0x00000001
V4L2_CAP_VIDEO_CAPTURE_MPLANE = 0x00001000
V4L2_CAP_DEVICE_CAPS = 0x80000000

V4L2_CAPABILITY_SIZE = 104
V4L2_FMTDESC_SIZE = 64

CAPTURE_TYPE = 1
DEVICE_CACHE_SECONDS = 5.0
PROBE_TIMEOUT_SECONDS = 8.0


class LocalCameraDeviceError(Exception):
    """A device error that can be returned to the local camera UI."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class VideoDevice:
    """One V4L2 device discovered on the host."""

    path: str
    name: str
    available: bool
    readable: bool
    capture: bool
    error: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    pixel_format: str | None = None
    codec: str | None = None
    formats: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        """Return the JSON shape used by the admin API."""
        return {
            "path": self.path,
            "name": self.name,
            "available": self.available,
            "readable": self.readable,
            "capture": self.capture,
            "error": self.error,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "pixel_format": self.pixel_format,
            "codec": self.codec,
            "formats": self.formats,
        }


def is_device_path(path: str) -> bool:
    """Return whether a path looks like a V4L2 device node."""
    return bool(path) and DEVICE_PATH_PATTERN.fullmatch(path) is not None


def _fourcc(value: int) -> str:
    """Render a V4L2 pixel format as its four character code."""
    chars = [chr((value >> shift) & 0xFF) for shift in (0, 8, 16, 24)]
    text = "".join(chars)
    return text if all(char.isprintable() for char in text) else f"0x{value:08x}"


def _read_sysfs_name(entry: str) -> str | None:
    try:
        with open(os.path.join(SYSFS_VIDEO4LINUX, entry, "name")) as handle:
            name = handle.read().strip()
    except OSError:
        return None

    return name or None


def _exists(path: str) -> bool:
    """Return whether a device node exists (indirection for tests)."""
    return os.path.exists(path)


def _readable(path: str) -> bool:
    """Return whether a device node is readable (indirection for tests)."""
    return os.access(path, os.R_OK)


def _sysfs_entries() -> list[str]:
    """Return the video device entries exposed by sysfs."""
    return [
        entry
        for entry in os.listdir(SYSFS_VIDEO4LINUX)
        if entry.startswith("video") and entry[5:].isdigit()
    ]


def query_device(path: str) -> tuple[bool, str | None, list[str]]:
    """Return (is_capture, card_name, formats) using V4L2 ioctls.

    Raises OSError when the device cannot be opened or queried.
    """
    fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    try:
        capability = bytearray(V4L2_CAPABILITY_SIZE)
        fcntl.ioctl(fd, VIDIOC_QUERYCAP, capability, True)

        card = capability[16:48].split(b"\x00", 1)[0].decode("utf-8", "replace")
        capabilities = struct.unpack_from("<I", capability, 84)[0]
        device_caps = struct.unpack_from("<I", capability, 88)[0]

        if capabilities & V4L2_CAP_DEVICE_CAPS:
            capabilities = device_caps

        capture = bool(
            capabilities & (V4L2_CAP_VIDEO_CAPTURE | V4L2_CAP_VIDEO_CAPTURE_MPLANE)
        )

        formats: list[str] = []
        if capture:
            for index in range(32):
                descriptor = bytearray(V4L2_FMTDESC_SIZE)
                struct.pack_into("<II", descriptor, 0, index, CAPTURE_TYPE)
                try:
                    fcntl.ioctl(fd, VIDIOC_ENUM_FMT, descriptor, True)
                except OSError:
                    break

                pixel_format = struct.unpack_from("<I", descriptor, 44)[0]
                rendered = _fourcc(pixel_format)
                if rendered not in formats:
                    formats.append(rendered)

        return capture, card or None, formats
    finally:
        os.close(fd)


def _parse_frame_rate(raw: object) -> float | None:
    if not isinstance(raw, str) or not raw or raw == "0/0":
        return None

    if "/" in raw:
        numerator, _, denominator = raw.partition("/")
        try:
            value = float(numerator) / float(denominator)
        except (ValueError, ZeroDivisionError):
            return None
    else:
        try:
            value = float(raw)
        except ValueError:
            return None

    if value <= 0 or value > 240:
        return None

    return round(value, 3)


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        try:
            parsed = int(value)
        except ValueError:
            return None
        return parsed if parsed > 0 else None
    return None


def probe_details(path: str, ffmpeg: FfmpegConfig) -> dict:
    """Probe width, height, frame rate and pixel format with ffprobe."""
    started = time.monotonic()
    completed = ffprobe_stream(ffmpeg, path, detailed=True)
    elapsed = time.monotonic() - started

    if elapsed > PROBE_TIMEOUT_SECONDS:
        raise LocalCameraDeviceError(
            "probe_timeout",
            f"Probing {path} took too long. The device may be busy.",
        )

    if completed.returncode != 0:
        raise LocalCameraDeviceError(
            "probe_failed",
            f"The device {path} could not be read. It may be busy or unreadable.",
        )

    stdout = completed.stdout
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", errors="replace")

    try:
        payload = json.loads(stdout or "{}")
    except (TypeError, ValueError):
        raise LocalCameraDeviceError(
            "probe_failed",
            f"The device {path} returned an unreadable description.",
        ) from None

    streams = payload.get("streams") or []
    video = next(
        (stream for stream in streams if stream.get("codec_type") == "video"),
        None,
    )
    if video is None:
        raise LocalCameraDeviceError(
            "no_video_stream",
            f"The device {path} does not provide a video stream.",
        )

    width = _as_int(video.get("width"))
    height = _as_int(video.get("height"))
    if width is None or height is None:
        raise LocalCameraDeviceError(
            "probe_failed",
            f"The device {path} reported invalid dimensions.",
        )

    return {
        "width": width,
        "height": height,
        "fps": _parse_frame_rate(video.get("avg_frame_rate"))
        or _parse_frame_rate(video.get("r_frame_rate")),
        "pixel_format": video.get("pix_fmt"),
        "codec": video.get("codec_name") or video.get("codec_long_name"),
    }


def _describe_device(entry: str, ffmpeg: FfmpegConfig) -> VideoDevice:
    path = f"/dev/{entry}"
    name = _read_sysfs_name(entry) or path
    readable = _readable(path)

    if not _exists(path):
        return VideoDevice(
            path=path,
            name=name,
            available=False,
            readable=False,
            capture=False,
            error=f"The device node {path} does not exist",
        )

    if not readable:
        return VideoDevice(
            path=path,
            name=name,
            available=False,
            readable=False,
            capture=False,
            error=f"The device {path} is not readable by myVision",
        )

    try:
        capture, card, formats = query_device(path)
    except OSError:
        logger.debug("Unable to query V4L2 capabilities for %s", path, exc_info=True)
        return VideoDevice(
            path=path,
            name=name,
            available=False,
            readable=True,
            capture=False,
            error=f"The device {path} could not be queried",
        )

    if card:
        name = card

    if not capture:
        return VideoDevice(
            path=path,
            name=name,
            available=False,
            readable=True,
            capture=False,
            error=f"The device {path} is not a video capture device",
            formats=formats,
        )

    details: dict = {}
    error: str | None = None
    try:
        details = probe_details(path, ffmpeg)
    except LocalCameraDeviceError as err:
        error = err.message

    return VideoDevice(
        path=path,
        name=name,
        available=error is None,
        readable=True,
        capture=True,
        error=error,
        width=details.get("width"),
        height=details.get("height"),
        fps=details.get("fps"),
        pixel_format=details.get("pixel_format"),
        codec=details.get("codec"),
        formats=formats,
    )


def enumerate_devices(ffmpeg: FfmpegConfig) -> list[VideoDevice]:
    """List every V4L2 device currently exposed by sysfs.

    A single unreadable or missing device never fails the whole list.
    """
    try:
        entries = sorted(_sysfs_entries())
    except FileNotFoundError:
        return []
    except OSError:
        logger.warning("Unable to read %s", SYSFS_VIDEO4LINUX, exc_info=True)
        return []

    devices: list[VideoDevice] = []
    for entry in entries:
        try:
            devices.append(_describe_device(entry, ffmpeg))
        except Exception:
            # A broken device must not hide the rest of the list.
            logger.exception("Failed to describe video device %s", entry)
            devices.append(
                VideoDevice(
                    path=f"/dev/{entry}",
                    name=entry,
                    available=False,
                    readable=False,
                    capture=False,
                    error=f"The device /dev/{entry} could not be inspected",
                )
            )

    return devices


def probe_device(path: str, ffmpeg: FfmpegConfig) -> VideoDevice:
    """Probe one device, requiring it to remain in the current enumeration."""
    if not is_device_path(path):
        raise LocalCameraDeviceError(
            "invalid_device_path",
            "Only paths like /dev/video0 are accepted",
            400,
        )

    devices = {device.path: device for device in enumerate_devices(ffmpeg)}
    device = devices.get(path)
    if device is None:
        raise LocalCameraDeviceError(
            "unknown_device",
            f"The device {path} is not available",
            400,
        )

    if not device.readable or not device.capture:
        raise LocalCameraDeviceError(
            "unusable_device",
            device.error or f"The device {path} is not usable",
            400,
        )

    details = probe_details(path, ffmpeg)
    return VideoDevice(
        path=device.path,
        name=device.name,
        available=True,
        readable=True,
        capture=True,
        error=None,
        width=details.get("width"),
        height=details.get("height"),
        fps=details.get("fps"),
        pixel_format=details.get("pixel_format"),
        codec=details.get("codec"),
        formats=device.formats,
    )


__all__ = [
    "DEVICE_PATH_PATTERN",
    "LocalCameraDeviceError",
    "VideoDevice",
    "enumerate_devices",
    "is_device_path",
    "probe_device",
    "probe_details",
    "query_device",
]
