"""Discovery, ordering, and transcoding for local video directory sources."""

import hashlib
import json
import logging
import math
import os
import re
import shutil
import stat
import subprocess as sp
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from myVision.util import local_video_loop
from myVision.util.services import ffprobe_stream

logger = logging.getLogger(__name__)

LOCAL_VIDEO_MAX_WIDTH = 1920
LOCAL_VIDEO_MAX_HEIGHT = 1080
LOCAL_VIDEO_MAX_FPS = 30.0
LOCAL_VIDEO_MIN_FPS = 1.0
LOCAL_VIDEO_TRANSCODE_VERSION = 1
LOCAL_VIDEO_TRANSCODE_TIMEOUT = 1800.0
LOCAL_VIDEO_INTERMEDIATE_AUDIO_RATE = 48000
LOCAL_VIDEO_INTERMEDIATE_AUDIO_CHANNELS = 2

LOCAL_VIDEO_EXTENSIONS = frozenset(
    {
        ".mp4",
        ".m4v",
        ".mkv",
        ".mov",
        ".avi",
        ".webm",
        ".ts",
        ".mts",
        ".m2ts",
    }
)

_DIGIT_PARTS = re.compile(r"(\d+)")


def is_supported_video_name(name: str) -> bool:
    """Return whether a file name has a supported video extension."""
    return Path(name).suffix.lower() in LOCAL_VIDEO_EXTENSIONS


def natural_sort_key(name: str) -> tuple[tuple[int, str | int], ...]:
    """Return a case-insensitive natural sort key for a file name.

    Digit runs are compared by numeric value so ``clip2`` sorts before
    ``clip10``. Non-digit runs are compared case-insensitively.
    """
    parts: list[tuple[int, str | int]] = []

    for part in _DIGIT_PARTS.split(name.casefold()):
        if not part:
            continue

        if part.isdigit():
            parts.append((1, int(part)))
        else:
            parts.append((0, part))

    return tuple(parts)


def sort_video_paths(paths: Iterable[Path]) -> list[Path]:
    """Sort video paths by natural name, then by original file name."""
    return sorted(paths, key=lambda path: (natural_sort_key(path.name), path.name))


def local_video_file_error(path: Path) -> str | None:
    """Return why a path is not a usable local video file, if it is not."""
    try:
        entry_stat = path.lstat()
    except OSError:
        return "missing"

    if stat.S_ISLNK(entry_stat.st_mode) or not stat.S_ISREG(entry_stat.st_mode):
        return "not_file"

    if not is_supported_video_name(path.name):
        return "unsupported"

    if entry_stat.st_size <= 0:
        return "empty"

    try:
        with open(path, "rb") as video_file:
            video_file.read(1)
    except OSError:
        return "unreadable"

    return None


def is_local_video_file(path: Path) -> bool:
    """Return whether a path is a supported, readable, non-symlink file."""
    return local_video_file_error(path) is None


class LocalVideoDirectoryError(Exception):
    """An unusable video file found while scanning a directory source."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def scan_directory_videos(directory: Path, *, strict: bool = False) -> list[Path]:
    """Return supported first-level video files in natural filename order.

    Hidden entries, symlinks, subdirectories, and unsupported extensions are
    skipped. Empty and unreadable supported video files are skipped by default;
    with ``strict`` they raise ``LocalVideoDirectoryError`` so a directory
    source is rejected instead of silently omitting a file. An unreadable
    directory raises ``OSError`` so callers can distinguish it from an empty
    directory.
    """
    videos: list[Path] = []

    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.name.startswith("."):
                continue

            try:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue

            path = Path(entry.path)
            error = local_video_file_error(path)

            if error is None:
                videos.append(path)
                continue

            if not strict or error in ("not_file", "unsupported"):
                continue

            if error == "missing":
                raise LocalVideoDirectoryError(
                    "source_changed",
                    f"The folder changed while it was scanned: {path.name}.",
                    status_code=409,
                )

            if error == "empty":
                raise LocalVideoDirectoryError(
                    "empty_file",
                    f"The folder contains an empty video file: {path.name}.",
                )

            raise LocalVideoDirectoryError(
                "unreadable",
                f"The folder contains an unreadable video file: {path.name}.",
                status_code=403,
            )

    return sort_video_paths(videos)


@dataclass(frozen=True)
class TranscodeTarget:
    """Common video parameters shared by every intermediate in a directory."""

    width: int
    height: int
    fps: float


def _even_dimension(value: float) -> int:
    """Round a dimension down to an even number of at least 2 pixels."""
    return max(2, int(value) // 2 * 2)


def _clamp_fps(value: Any) -> float:
    """Return a finite frame rate clamped to the supported range."""
    try:
        fps = float(value)
    except (TypeError, ValueError):
        fps = 10.0

    if not math.isfinite(fps) or fps <= 0:
        fps = 10.0

    return round(min(max(fps, LOCAL_VIDEO_MIN_FPS), LOCAL_VIDEO_MAX_FPS), 3)


def choose_transcode_target(reference_video: dict) -> TranscodeTarget:
    """Choose the common target from the first video in playback order.

    The reference resolution is reduced to fit within 1920x1080 without
    upscaling, and both dimensions are rounded down to even numbers.
    """
    try:
        width = int(reference_video["width"])
        height = int(reference_video["height"])
    except (KeyError, TypeError, ValueError):
        raise LocalVideoDirectoryError(
            "transcode_failed",
            "The reference video has invalid dimensions.",
        ) from None

    if width <= 0 or height <= 0:
        raise LocalVideoDirectoryError(
            "transcode_failed",
            "The reference video has invalid dimensions.",
        )

    scale = min(
        1.0,
        LOCAL_VIDEO_MAX_WIDTH / width,
        LOCAL_VIDEO_MAX_HEIGHT / height,
    )

    return TranscodeTarget(
        width=_even_dimension(width * scale),
        height=_even_dimension(height * scale),
        fps=_clamp_fps(reference_video.get("fps")),
    )


def _format_fps(fps: float) -> str:
    return f"{fps:.3f}".rstrip("0").rstrip(".")


def build_transcode_command(
    ffmpeg: Any,
    source: Path,
    destination: Path,
    target: TranscodeTarget,
    *,
    has_audio: bool,
) -> list[str]:
    """Build the FFmpeg command that normalizes one directory video."""
    video_filter = (
        f"scale={target.width}:{target.height}:"
        "force_original_aspect_ratio=decrease,"
        f"pad={target.width}:{target.height}:(ow-iw)/2:(oh-ih)/2,"
        f"setsar=1,fps={_format_fps(target.fps)}"
    )

    command = [
        ffmpeg.ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(source),
    ]

    if has_audio:
        command += ["-map", "0:v:0", "-map", "0:a:0"]
    else:
        command += [
            "-f",
            "lavfi",
            "-i",
            "anullsrc=channel_layout=stereo:sample_rate=48000",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
        ]

    command += [
        "-vf",
        video_filter,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-fps_mode",
        "cfr",
        "-c:a",
        "aac",
        "-ar",
        str(LOCAL_VIDEO_INTERMEDIATE_AUDIO_RATE),
        "-ac",
        str(LOCAL_VIDEO_INTERMEDIATE_AUDIO_CHANNELS),
    ]

    if not has_audio:
        command += ["-shortest"]

    command.append(str(destination))
    return command


def _as_float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None

    return result if math.isfinite(result) else None


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _stream_fps(stream: dict) -> float | None:
    raw = stream.get("avg_frame_rate") or stream.get("r_frame_rate")

    if not isinstance(raw, str) or not raw or raw == "0/0":
        return None

    if "/" in raw:
        numerator, _, denominator = raw.partition("/")
        try:
            value = float(numerator) / float(denominator)
        except (TypeError, ValueError, ZeroDivisionError):
            return None
    else:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None

    if not math.isfinite(value) or value <= 0:
        return None

    return value


def verify_transcoded_video(
    ffmpeg: Any,
    path: Path,
    target: TranscodeTarget,
) -> str | None:
    """Return why an intermediate does not match the target, or None."""
    completed = ffprobe_stream(ffmpeg, str(path), detailed=True)
    output = completed.stdout

    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")

    if completed.returncode != 0:
        return "metadata could not be read"

    try:
        payload = json.loads(output or "{}")
    except (TypeError, ValueError):
        return "metadata could not be read"

    streams = payload.get("streams") or []
    video = next(
        (stream for stream in streams if stream.get("codec_type") == "video"),
        None,
    )

    if video is None:
        return "video stream is missing"

    if video.get("codec_name") != "h264":
        return "video codec is not H.264"

    if _as_int(video.get("width")) != target.width:
        return f"video width is not {target.width}"

    if _as_int(video.get("height")) != target.height:
        return f"video height is not {target.height}"

    if video.get("pix_fmt") != "yuv420p":
        return "pixel format is not yuv420p"

    fps = _stream_fps(video)
    if fps is None or abs(fps - target.fps) > 0.1:
        return f"frame rate is not {_format_fps(target.fps)}"

    audio = next(
        (stream for stream in streams if stream.get("codec_type") == "audio"),
        None,
    )

    if audio is None:
        return "audio stream is missing"

    if audio.get("codec_name") != "aac":
        return "audio codec is not AAC"

    if _as_int(audio.get("sample_rate")) != LOCAL_VIDEO_INTERMEDIATE_AUDIO_RATE:
        return "audio sample rate is not 48000 Hz"

    if _as_int(audio.get("channels")) != LOCAL_VIDEO_INTERMEDIATE_AUDIO_CHANNELS:
        return "audio is not stereo"

    return None


def transcode_local_video(
    ffmpeg: Any,
    source: Path,
    destination: Path,
    target: TranscodeTarget,
    *,
    has_audio: bool,
) -> None:
    """Transcode one source video into a normalized intermediate file."""
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        completed = sp.run(
            build_transcode_command(
                ffmpeg,
                source,
                destination,
                target,
                has_audio=has_audio,
            ),
            capture_output=True,
            timeout=LOCAL_VIDEO_TRANSCODE_TIMEOUT,
        )
    except (OSError, sp.TimeoutExpired) as error:
        destination.unlink(missing_ok=True)
        raise LocalVideoDirectoryError(
            "transcode_failed",
            f"{source.name} could not be transcoded: {error}.",
        ) from error

    if completed.returncode != 0:
        destination.unlink(missing_ok=True)
        stderr = completed.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        logger.error(
            "Failed to transcode %s: %s",
            source.name,
            (stderr or "").strip()[-2000:],
        )
        raise LocalVideoDirectoryError(
            "transcode_failed",
            f"{source.name} could not be transcoded.",
        )

    mismatch = verify_transcoded_video(ffmpeg, destination, target)
    if mismatch is not None:
        destination.unlink(missing_ok=True)
        logger.error(
            "Transcoded %s does not match the target: %s", source.name, mismatch
        )
        raise LocalVideoDirectoryError(
            "transcode_failed",
            f"{source.name} was transcoded with unexpected parameters: {mismatch}.",
        )


LOCAL_VIDEO_MANIFEST_VERSION = 1
LOCAL_VIDEO_MANIFEST_NAME = "manifest.json"
LOCAL_VIDEO_MEDIA_DIR = "media"
LOCAL_VIDEO_GAP_NAME = "gap.mkv"


def intermediate_fingerprint(
    name: str,
    size: int,
    mtime_ns: int,
    target: TranscodeTarget,
) -> str:
    """Return a short fingerprint that changes when a source or target changes."""
    digest = hashlib.sha256()
    digest.update(f"v{LOCAL_VIDEO_TRANSCODE_VERSION}".encode())
    digest.update(name.encode("utf-8", errors="replace"))
    digest.update(str(size).encode())
    digest.update(str(mtime_ns).encode())
    digest.update(f"{target.width}x{target.height}@{target.fps}".encode())
    return digest.hexdigest()[:12]


def intermediate_slug(name: str) -> str:
    """Return a filesystem-safe name fragment for an intermediate file."""
    stem = Path(name).stem
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._")
    return slug[:40] or "clip"


def intermediate_name(
    name: str,
    size: int,
    mtime_ns: int,
    target: TranscodeTarget,
) -> str:
    """Return the managed file name for a source video."""
    fingerprint = intermediate_fingerprint(name, size, mtime_ns, target)
    return f"{fingerprint}-{intermediate_slug(name)}.mkv"


def manifest_target(target: TranscodeTarget) -> dict:
    """Return the manifest representation of common intermediate parameters."""
    return {
        "width": target.width,
        "height": target.height,
        "fps": target.fps,
        "video_codec": "h264",
        "pixel_format": "yuv420p",
        "audio_codec": "aac",
        "sample_rate": LOCAL_VIDEO_INTERMEDIATE_AUDIO_RATE,
        "channels": LOCAL_VIDEO_INTERMEDIATE_AUDIO_CHANNELS,
    }


def build_directory_manifest(
    source_directory: Path,
    target: TranscodeTarget,
    files: list[dict],
) -> dict:
    """Return the manifest that describes a generated directory loop."""
    return {
        "version": LOCAL_VIDEO_MANIFEST_VERSION,
        "source_type": "directory",
        "source_path": str(source_directory),
        "gap_seconds": local_video_loop.LOCAL_VIDEO_GAP_SECONDS,
        "target": manifest_target(target),
        "files": files,
        "updated_at": datetime.now(UTC).isoformat(),
    }


def read_directory_manifest(path: Path) -> dict | None:
    """Return a stored directory manifest, or None when it is unusable.

    Startup rebuilds use this to detect directory sources. A missing, corrupt,
    or unsupported manifest is ignored so the existing playlist is kept.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return None

    if not isinstance(payload, dict):
        return None

    if payload.get("version") != LOCAL_VIDEO_MANIFEST_VERSION:
        return None

    if payload.get("source_type") != "directory":
        return None

    if not isinstance(payload.get("source_path"), str):
        return None

    if not isinstance(payload.get("target"), dict):
        return None

    if not isinstance(payload.get("files"), list):
        return None

    return payload


def manifest_intermediate_path(
    manifest_directory: Path,
    relative: Any,
) -> Path | None:
    """Resolve an intermediate path from a manifest without escaping.

    Only ``media/<file>`` entries that resolve to a direct regular file inside
    the manifest's ``media`` directory are accepted.
    """
    if not isinstance(relative, str) or not relative:
        return None

    pure = PurePosixPath(relative)

    if pure.is_absolute() or ".." in pure.parts:
        return None

    if len(pure.parts) != 2 or pure.parts[0] != LOCAL_VIDEO_MEDIA_DIR:
        return None

    candidate = manifest_directory.joinpath(*pure.parts)

    try:
        resolved_base = (manifest_directory / LOCAL_VIDEO_MEDIA_DIR).resolve()
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None

    if resolved.parent != resolved_base:
        return None

    try:
        if candidate.is_symlink() or not candidate.is_file():
            return None

        if candidate.stat().st_size <= 0:
            return None
    except OSError:
        return None

    return candidate


def reusable_intermediates(
    manifest: dict | None,
    manifest_directory: Path,
    target: TranscodeTarget,
) -> dict[str, Path]:
    """Return validated intermediates from a previous manifest by file name.

    An intermediate is reusable only when the previous manifest used the same
    target and the generated name still matches the stored source name, size,
    modification time, and target fingerprint.
    """
    if manifest is None:
        return {}

    if manifest.get("target") != manifest_target(target):
        return {}

    reusable: dict[str, Path] = {}

    for entry in manifest.get("files") or []:
        if not isinstance(entry, dict):
            continue

        name = entry.get("name")
        size = entry.get("size")
        mtime_ns = entry.get("mtime_ns")

        if not isinstance(name, str) or not name:
            continue

        if not isinstance(size, int) or size <= 0:
            continue

        if not isinstance(mtime_ns, int) or mtime_ns < 0:
            continue

        path = manifest_intermediate_path(manifest_directory, entry.get("intermediate"))

        if path is None:
            continue

        if path.name != intermediate_name(name, size, mtime_ns, target):
            continue

        reusable[path.name] = path

    return reusable


def write_directory_manifest(path: Path, manifest: dict) -> None:
    """Write a manifest with a temporary file and an atomic replace."""
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")

    try:
        temp_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_path, path)
    except OSError as error:
        temp_path.unlink(missing_ok=True)
        raise LocalVideoDirectoryError(
            "manifest_write_failed",
            "The folder manifest could not be written.",
        ) from error


def build_directory_gap_command(
    ffmpeg: Any,
    target: TranscodeTarget,
    destination: Path,
) -> list[str]:
    """Build the FFmpeg command for the shared 5 second black gap."""
    return [
        ffmpeg.ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        (
            f"color=c=black:s={target.width}x{target.height}:"
            f"r={_format_fps(target.fps)}:"
            f"d={local_video_loop.LOCAL_VIDEO_GAP_SECONDS}"
        ),
        "-f",
        "lavfi",
        "-i",
        "anullsrc=channel_layout=stereo:sample_rate=48000",
        "-t",
        str(local_video_loop.LOCAL_VIDEO_GAP_SECONDS),
        "-vf",
        "setsar=1",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-fps_mode",
        "cfr",
        "-c:a",
        "aac",
        "-ar",
        str(LOCAL_VIDEO_INTERMEDIATE_AUDIO_RATE),
        "-ac",
        str(LOCAL_VIDEO_INTERMEDIATE_AUDIO_CHANNELS),
        "-shortest",
        str(destination),
    ]


def _probe_duration(ffmpeg: Any, path: Path) -> float | None:
    completed = ffprobe_stream(ffmpeg, str(path), detailed=True)
    output = completed.stdout

    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")

    if completed.returncode != 0:
        return None

    try:
        payload = json.loads(output or "{}")
    except (TypeError, ValueError):
        return None

    duration = _as_float((payload.get("format") or {}).get("duration"))

    if duration is None:
        video = next(
            (
                stream
                for stream in payload.get("streams") or []
                if stream.get("codec_type") == "video"
            ),
            None,
        )
        duration = _as_float((video or {}).get("duration"))

    return duration


def generate_directory_gap(
    ffmpeg: Any,
    target: TranscodeTarget,
    destination: Path,
) -> Path:
    """Generate and verify the shared 5 second black and silent gap clip."""
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        completed = sp.run(
            build_directory_gap_command(ffmpeg, target, destination),
            capture_output=True,
            timeout=120,
        )
    except (OSError, sp.TimeoutExpired) as error:
        destination.unlink(missing_ok=True)
        raise LocalVideoDirectoryError(
            "gap_generation_failed",
            f"The 5 second gap could not be generated: {error}.",
        ) from error

    if completed.returncode != 0:
        destination.unlink(missing_ok=True)
        stderr = completed.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        logger.error("Failed to generate directory gap: %s", (stderr or "").strip())
        raise LocalVideoDirectoryError(
            "gap_generation_failed",
            "The 5 second gap could not be generated.",
        )

    mismatch = verify_transcoded_video(ffmpeg, destination, target)
    duration = _probe_duration(ffmpeg, destination)

    if (
        mismatch is not None
        or duration is None
        or (duration < local_video_loop.LOCAL_VIDEO_GAP_SECONDS - 0.5)
    ):
        destination.unlink(missing_ok=True)
        logger.error(
            "Directory gap does not match the target: %s",
            mismatch or f"duration {duration}",
        )
        raise LocalVideoDirectoryError(
            "gap_generation_failed",
            "The 5 second gap does not match the intermediate parameters.",
        )

    return destination


def prepare_directory_media(
    ffmpeg: Any,
    source_directory: Path,
    probed_files: list[dict],
    target: TranscodeTarget,
    destination_dir: Path,
    reusable: dict[str, Path] | None = None,
) -> dict:
    """Transcode a directory, then write its gap and manifest.

    Intermediate files listed in ``reusable`` are hard linked (or copied) into
    ``destination_dir`` instead of being transcoded again. Any failure removes
    the partial gap, intermediates, and manifest from ``destination_dir`` so
    the caller can keep an existing playlist intact.
    """
    media_dir = destination_dir / LOCAL_VIDEO_MEDIA_DIR
    files: list[dict] = []
    created: list[Path] = []

    try:
        generate_directory_gap(
            ffmpeg,
            target,
            destination_dir / LOCAL_VIDEO_GAP_NAME,
        )

        for entry in probed_files:
            source = Path(entry["path"])

            try:
                source_stat = source.stat()
            except OSError:
                raise LocalVideoDirectoryError(
                    "source_changed",
                    f"{source.name} disappeared while the folder was prepared.",
                    status_code=409,
                ) from None

            expected_size = entry.get("size")
            if expected_size is not None and int(expected_size) != source_stat.st_size:
                raise LocalVideoDirectoryError(
                    "source_changed",
                    f"{source.name} changed while the folder was prepared.",
                    status_code=409,
                )

            intermediate = media_dir / intermediate_name(
                source.name,
                source_stat.st_size,
                source_stat.st_mtime_ns,
                target,
            )

            if not intermediate.exists():
                previous = (reusable or {}).get(intermediate.name)

                if previous is not None:
                    _reuse_intermediate(previous, intermediate, source)
                    created.append(intermediate)
                else:
                    has_audio = bool((entry.get("audio") or {}).get("has_audio"))
                    transcode_local_video(
                        ffmpeg,
                        source,
                        intermediate,
                        target,
                        has_audio=has_audio,
                    )
                    created.append(intermediate)

            duration = _as_float((entry.get("video") or {}).get("duration"))
            if duration is None:
                duration = (
                    _as_float((entry.get("container") or {}).get("duration")) or 0.0
                )

            files.append(
                {
                    "name": source.name,
                    "size": source_stat.st_size,
                    "mtime_ns": source_stat.st_mtime_ns,
                    "duration": duration,
                    "intermediate": str(intermediate.relative_to(destination_dir)),
                }
            )

        manifest = build_directory_manifest(source_directory, target, files)
        write_directory_manifest(
            destination_dir / LOCAL_VIDEO_MANIFEST_NAME,
            manifest,
        )
        return manifest
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        shutil.rmtree(media_dir, ignore_errors=True)
        (destination_dir / LOCAL_VIDEO_GAP_NAME).unlink(missing_ok=True)
        (destination_dir / LOCAL_VIDEO_MANIFEST_NAME).unlink(missing_ok=True)
        raise


def _reuse_intermediate(previous: Path, destination: Path, source: Path) -> None:
    """Carry a previously transcoded intermediate into a rebuild."""
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(previous, destination)
        except OSError:
            shutil.copy2(previous, destination)
    except OSError as error:
        destination.unlink(missing_ok=True)
        raise LocalVideoDirectoryError(
            "transcode_failed",
            f"{source.name} could not reuse its previous intermediate: {error}.",
        ) from error
