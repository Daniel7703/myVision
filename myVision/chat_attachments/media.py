"""Validation, probing and frame extraction for chat media attachments."""

import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from myVision.chat_attachments.store import (
    attachment_path,
    resolve_stored_path,
    write_attachment_file,
)

logger = logging.getLogger(__name__)

IMAGE_MAX_BYTES = 20 * 1024 * 1024
VIDEO_MAX_BYTES = 300 * 1024 * 1024
VIDEO_MAX_DURATION_SECONDS = 10 * 60
MAX_ATTACHMENTS_PER_MESSAGE = 8
DEFAULT_VIDEO_FRAMES_PER_MINUTE = 8
MAX_VIDEO_FRAMES = 120
ANALYSIS_IMAGE_MAX_EDGE = 1536
VIDEO_FRAME_MAX_EDGE = 1280
VIDEO_THUMBNAIL_MAX_EDGE = 640
VIDEO_FRAME_JPEG_QUALITY = 80
VIDEO_THUMBNAIL_JPEG_QUALITY = 80
FFMPEG_TIMEOUT_SECONDS = 15
FFPROBE_TIMEOUT_SECONDS = 10

IMAGE_FORMATS = {
    "JPEG": ("image/jpeg", "jpg"),
    "PNG": ("image/png", "png"),
    "WEBP": ("image/webp", "webp"),
    "GIF": ("image/gif", "gif"),
}

_ALLOWED_VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".mpeg", ".mpg", ".mkv"}


class MediaProcessingError(Exception):
    """An uploaded image or video cannot be validated or processed."""


@dataclass(frozen=True)
class ImageInfo:
    """Validated image properties derived from the file content."""

    width: int
    height: int
    media_type: str
    extension: str


@dataclass(frozen=True)
class VideoInfo:
    """Validated video properties derived from ffprobe output."""

    duration: float
    width: int
    height: int
    media_type: str
    extension: str
    format_name: str


@dataclass(frozen=True)
class FramePlan:
    """Deterministic sampling plan for a video time range."""

    start_seconds: float
    end_seconds: float
    frame_count: int
    interval_seconds: float | None
    timestamps: tuple[float, ...]


@dataclass(frozen=True)
class ExtractedFrame:
    """One cached frame extracted from a video attachment."""

    timestamp: float
    storage_path: str


@dataclass(frozen=True)
class FrameExtractionResult:
    """The outcome of a video frame extraction request."""

    frames: list[ExtractedFrame]
    planned: FramePlan
    cache_key: str
    cached: bool


def _resolve_binary(value: str | None, default: str) -> str:
    if value and value != "default":
        return value
    return shutil.which(default) or default


def validate_image_bytes(data: bytes, *, filename: str | None = None) -> ImageInfo:
    """Validate an uploaded image from its bytes and return actual format info."""
    if not data:
        raise MediaProcessingError("The image is empty.")
    if len(data) > IMAGE_MAX_BYTES:
        raise MediaProcessingError("Image attachments must not exceed 20 MiB.")

    try:
        with Image.open(BytesIO(data)) as probe:
            image_format = (probe.format or "").upper()
            if image_format not in IMAGE_FORMATS:
                raise MediaProcessingError(
                    "Unsupported image format. Use JPEG, PNG, WebP or GIF."
                )
            probe.verify()

        with Image.open(BytesIO(data)) as image:
            if getattr(image, "is_animated", False):
                image.seek(0)
            image.load()
            width, height = image.size
            if width <= 0 or height <= 0:
                raise MediaProcessingError("The image has invalid dimensions.")
    except MediaProcessingError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as err:
        raise MediaProcessingError(
            "The image could not be decoded. Use JPEG, PNG, WebP or GIF."
        ) from err

    if filename:
        suffix = Path(filename).suffix.lower()
        if suffix in {".svg", ".exe", ".sh", ".js", ".html", ".php", ".py"}:
            raise MediaProcessingError("Unsupported or unsafe attachment type.")

    media_type, extension = IMAGE_FORMATS[image_format]
    return ImageInfo(
        width=width,
        height=height,
        media_type=media_type,
        extension=extension,
    )


def validate_image_file(path: str | Path) -> ImageInfo:
    """Read an image file within the size limit and validate its content."""
    file_path = Path(path)
    try:
        size = file_path.stat().st_size
    except OSError as err:
        raise MediaProcessingError("The image file could not be read.") from err
    if size == 0:
        raise MediaProcessingError("The image is empty.")
    if size > IMAGE_MAX_BYTES:
        raise MediaProcessingError("Image attachments must not exceed 20 MiB.")
    try:
        data = file_path.read_bytes()
    except OSError as err:
        raise MediaProcessingError("The image file could not be read.") from err
    return validate_image_bytes(data, filename=file_path.name)


def _to_rgb(image: Image.Image) -> Image.Image:
    if image.mode in ("RGBA", "LA") or (
        image.mode == "P" and "transparency" in image.info
    ):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def _resize_to_jpeg(image: Image.Image, max_edge: int, quality: int) -> bytes:
    rgb = _to_rgb(image)
    rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    output = BytesIO()
    rgb.save(output, format="JPEG", quality=quality, optimize=True)
    return output.getvalue()


def prepare_image_analysis(
    source_storage_path: str,
    attachment_id: str,
    *,
    max_edge: int = ANALYSIS_IMAGE_MAX_EDGE,
    root: Path | str | None = None,
) -> str:
    """Generate a bounded JPEG image for model vision input and cache it."""
    source_path = resolve_stored_path(source_storage_path, root)
    try:
        with Image.open(source_path) as image:
            if getattr(image, "is_animated", False):
                image.seek(0)
            transposed = ImageOps.exif_transpose(image)
            data = _resize_to_jpeg(transposed, max_edge, 85)
    except (OSError, ValueError, SyntaxError) as err:
        raise MediaProcessingError(
            "The image could not be prepared for analysis."
        ) from err

    storage_path, _ = write_attachment_file(attachment_id, "analysis.jpg", data, root)
    return storage_path


def _parse_ratio(value: str | None) -> float | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    if "/" in value:
        numerator, denominator = value.split("/", 1)
        try:
            den = float(denominator)
            if den == 0:
                return None
            return float(numerator) / den
        except ValueError:
            return None
    try:
        return float(value)
    except ValueError:
        return None


def _video_container_info(format_name: str, suffix: str) -> tuple[str, str]:
    tokens = {token.strip().lower() for token in format_name.split(",") if token}
    if "webm" in tokens:
        return "video/webm", "webm"
    if "matroska" in tokens:
        if suffix == ".webm":
            return "video/webm", "webm"
        return "video/x-matroska", "mkv"
    if "mp4" in tokens or "mov" in tokens:
        if suffix == ".mov":
            return "video/quicktime", "mov"
        return "video/mp4", "mp4"
    if "mpeg" in tokens:
        return "video/mpeg", "mpeg"
    raise MediaProcessingError(
        "Unsupported video container. Use MP4, WebM, MOV, MPEG or MKV."
    )


def probe_video(
    path: str | Path,
    *,
    ffprobe_path: str | None = None,
) -> VideoInfo:
    """Probe a video file and enforce format, dimensions and duration limits."""
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    if suffix and suffix not in _ALLOWED_VIDEO_SUFFIXES:
        raise MediaProcessingError(
            "Unsupported video type. Use MP4, WebM, MOV, MPEG or MKV."
        )

    binary = _resolve_binary(ffprobe_path, "ffprobe")
    command = [
        binary,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(file_path),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=FFPROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        raise MediaProcessingError("The video could not be probed.") from err

    if completed.returncode != 0:
        raise MediaProcessingError("The video file could not be decoded.")

    try:
        payload: dict[str, Any] = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise MediaProcessingError("The video metadata could not be read.") from err

    streams = payload.get("streams") or []
    video_stream = next(
        (
            stream
            for stream in streams
            if isinstance(stream, dict) and stream.get("codec_type") == "video"
        ),
        None,
    )
    if video_stream is None:
        raise MediaProcessingError("The file does not contain a video stream.")

    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)
    if width <= 0 or height <= 0:
        raise MediaProcessingError("The video has invalid dimensions.")

    format_info = payload.get("format") or {}
    duration_value: Any = (
        format_info.get("duration") if isinstance(format_info, dict) else None
    ) or video_stream.get("duration")
    try:
        duration = float(duration_value)
    except (TypeError, ValueError) as err:
        raise MediaProcessingError("The video duration could not be read.") from err

    if not math.isfinite(duration) or duration <= 0:
        raise MediaProcessingError("The video duration is invalid.")
    if duration > VIDEO_MAX_DURATION_SECONDS:
        raise MediaProcessingError("Video attachments must not exceed 10 minutes.")

    format_name = str(
        format_info.get("format_name") if isinstance(format_info, dict) else ""
    )
    media_type, extension = _video_container_info(format_name, suffix)
    return VideoInfo(
        duration=duration,
        width=width,
        height=height,
        media_type=media_type,
        extension=extension,
        format_name=format_name,
    )


def validate_video_file(
    path: str | Path,
    *,
    ffprobe_path: str | None = None,
) -> VideoInfo:
    """Validate the video size, container, duration and dimensions."""
    file_path = Path(path)
    try:
        size = file_path.stat().st_size
    except OSError as err:
        raise MediaProcessingError("The video file could not be read.") from err
    if size == 0:
        raise MediaProcessingError("The video is empty.")
    if size > VIDEO_MAX_BYTES:
        raise MediaProcessingError("Video attachments must not exceed 300 MiB.")
    return probe_video(file_path, ffprobe_path=ffprobe_path)


def _extract_frame_bytes(
    source_path: Path,
    timestamp: float,
    max_edge: int,
    quality: int,
    *,
    ffmpeg_path: str | None = None,
) -> bytes:
    binary = _resolve_binary(ffmpeg_path, "ffmpeg")
    tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
    tmp_path = tmp.name
    tmp.close()

    try:
        command = [
            binary,
            "-y",
            "-loglevel",
            "error",
            "-ss",
            f"{max(0.0, timestamp):.3f}",
            "-i",
            str(source_path),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            tmp_path,
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                timeout=FFMPEG_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            raise MediaProcessingError(
                "The video frame could not be extracted."
            ) from err

        if completed.returncode != 0:
            raise MediaProcessingError("The video frame could not be extracted.")

        try:
            raw = Path(tmp_path).read_bytes()
        except OSError as err:
            raise MediaProcessingError("The video frame could not be read.") from err
        if not raw:
            raise MediaProcessingError("The video frame could not be decoded.")

        try:
            with Image.open(BytesIO(raw)) as image:
                return _resize_to_jpeg(image, max_edge, quality)
        except (OSError, ValueError) as err:
            raise MediaProcessingError(
                "The extracted video frame could not be decoded."
            ) from err
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def extract_video_thumbnail(
    source_storage_path: str,
    attachment_id: str,
    *,
    ffmpeg_path: str | None = None,
    root: Path | str | None = None,
) -> str:
    """Extract and store a thumbnail used by video attachment cards."""
    source_path = resolve_stored_path(source_storage_path, root)
    if not source_path.is_file():
        raise MediaProcessingError("The video source file is missing.")
    data = _extract_frame_bytes(
        source_path,
        0.0,
        VIDEO_THUMBNAIL_MAX_EDGE,
        VIDEO_THUMBNAIL_JPEG_QUALITY,
        ffmpeg_path=ffmpeg_path,
    )
    storage_path, _ = write_attachment_file(attachment_id, "thumb.jpg", data, root)
    return storage_path


def plan_frame_sampling(
    duration: float,
    *,
    frame_count: int | None = None,
    interval_seconds: float | None = None,
    start_seconds: float | None = None,
    end_seconds: float | None = None,
) -> FramePlan:
    """Validate frame sampling parameters and return deterministic timestamps."""
    if not math.isfinite(duration) or duration <= 0:
        raise MediaProcessingError("The video duration is invalid.")
    if frame_count is not None and interval_seconds is not None:
        raise MediaProcessingError(
            "frame_count and interval_seconds cannot both be specified."
        )

    start = 0.0 if start_seconds is None else start_seconds
    end = duration if end_seconds is None else end_seconds
    if (
        not isinstance(start, (int, float))
        or not isinstance(end, (int, float))
        or not math.isfinite(float(start))
        or not math.isfinite(float(end))
    ):
        raise MediaProcessingError("The time range is invalid.")
    start = float(start)
    end = float(end)
    if start < 0 or end <= start or end > duration + 0.001:
        raise MediaProcessingError(
            "The time range must start before it ends and stay within the video."
        )
    end = min(end, duration)
    span = end - start
    if span <= 0:
        raise MediaProcessingError("The time range is empty.")

    if frame_count is not None:
        if (
            isinstance(frame_count, bool)
            or not isinstance(frame_count, int)
            or frame_count < 1
        ):
            raise MediaProcessingError(
                "frame_count must be an integer between 1 and 120."
            )
        count = frame_count
    elif interval_seconds is not None:
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, (int, float))
            or not math.isfinite(float(interval_seconds))
            or float(interval_seconds) <= 0
        ):
            raise MediaProcessingError("interval_seconds must be greater than 0.")
        count = max(1, math.floor(span / float(interval_seconds) + 1e-9))
    else:
        count = max(
            1,
            math.ceil(span / 60.0 * DEFAULT_VIDEO_FRAMES_PER_MINUTE),
        )

    if count > MAX_VIDEO_FRAMES:
        raise MediaProcessingError(
            f"The requested sampling produces {count} frames; the maximum is 120."
        )

    timestamps = tuple(
        min(end - 1e-6, max(start, start + (index + 0.5) * span / count))
        for index in range(count)
    )
    return FramePlan(
        start_seconds=start,
        end_seconds=end,
        frame_count=count,
        interval_seconds=(
            float(interval_seconds) if interval_seconds is not None else None
        ),
        timestamps=timestamps,
    )


def _frame_cache_key(plan: FramePlan) -> str:
    payload = json.dumps(
        {
            "start": round(plan.start_seconds, 3),
            "end": round(plan.end_seconds, 3),
            "count": plan.frame_count,
            "interval": plan.interval_seconds,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _frame_filename(cache_key: str, index: int) -> str:
    return f"frame-{cache_key}-{index:03d}.jpg"


def extract_video_frames(
    attachment_id: str,
    source_storage_path: str,
    duration: float,
    *,
    frame_count: int | None = None,
    interval_seconds: float | None = None,
    start_seconds: float | None = None,
    end_seconds: float | None = None,
    ffmpeg_path: str | None = None,
    root: Path | str | None = None,
) -> FrameExtractionResult:
    """Extract or reuse timestamped frames for a video attachment."""
    plan = plan_frame_sampling(
        duration,
        frame_count=frame_count,
        interval_seconds=interval_seconds,
        start_seconds=start_seconds,
        end_seconds=end_seconds,
    )
    source_path = resolve_stored_path(source_storage_path, root)
    if not source_path.is_file():
        raise MediaProcessingError("The video source file is missing.")

    cache_key = _frame_cache_key(plan)
    filenames = [_frame_filename(cache_key, index) for index in range(plan.frame_count)]
    cached_paths: list[Path] = []
    all_cached = True
    for filename in filenames:
        path = attachment_path(attachment_id, filename, root)
        if not path.is_file() or path.stat().st_size == 0:
            all_cached = False
            break
        cached_paths.append(path)

    if all_cached:
        return FrameExtractionResult(
            frames=[
                ExtractedFrame(timestamp=timestamp, storage_path=str(path))
                for timestamp, path in zip(plan.timestamps, cached_paths)
            ],
            planned=plan,
            cache_key=cache_key,
            cached=True,
        )

    extracted_bytes: list[bytes] = []
    for timestamp in plan.timestamps:
        extracted_bytes.append(
            _extract_frame_bytes(
                source_path,
                timestamp,
                VIDEO_FRAME_MAX_EDGE,
                VIDEO_FRAME_JPEG_QUALITY,
                ffmpeg_path=ffmpeg_path,
            )
        )

    created_paths: list[str] = []
    frames: list[ExtractedFrame] = []
    try:
        for index, (timestamp, data) in enumerate(
            zip(plan.timestamps, extracted_bytes)
        ):
            storage_path, _ = write_attachment_file(
                attachment_id, filenames[index], data, root
            )
            created_paths.append(storage_path)
            frames.append(
                ExtractedFrame(timestamp=timestamp, storage_path=storage_path)
            )
    except Exception:
        for storage_path in created_paths:
            try:
                Path(storage_path).unlink()
            except OSError:
                pass
        raise

    return FrameExtractionResult(
        frames=frames,
        planned=plan,
        cache_key=cache_key,
        cached=False,
    )
