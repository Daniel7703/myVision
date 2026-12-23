"""Admin-only discovery of local video files that can be used as cameras."""

import json
import logging
import math
import os
import re
import shutil
import stat
import subprocess as sp
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from myVision.api.auth import allow_any_authenticated, require_role
from myVision.api.config_write import apply_config_set
from myVision.api.defs.request.app_body import AppConfigSetBody
from myVision.api.defs.tags import Tags
from myVision.config import FfmpegConfig
from myVision.const import BASE_DIR, CONFIG_DIR, REGEX_CAMERA_NAME
from myVision.util import local_video_directory, local_video_loop
from myVision.util.services import ffprobe_stream, is_restricted_go2rtc_api_source

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.camera])

LOCAL_VIDEO_EXTENSIONS = local_video_directory.LOCAL_VIDEO_EXTENSIONS

MEDIA_ROOT = Path(BASE_DIR)

LOCAL_VIDEO_LOOP_ROOT = Path(CONFIG_DIR) / ".local_video_loop"
LOCAL_VIDEO_LOOP_INPUT_ARGS = local_video_loop.LOCAL_VIDEO_LOOP_INPUT_ARGS
LOCAL_VIDEO_GAP_SECONDS = local_video_loop.LOCAL_VIDEO_GAP_SECONDS
LOCAL_VIDEO_RTSP_SERVER = "rtsp://127.0.0.1:8554"
LOCAL_VIDEO_RESTREAM_INPUT_ARGS = "preset-rtsp-restream"
DEFAULT_DETECT_FPS = 5


class LocalVideoError(Exception):
    """An error that can be returned to the local video UI."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def local_video_error_response(error: LocalVideoError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={
            "success": False,
            "error": error.code,
            "message": error.message,
        },
    )


def get_media_root() -> Path:
    return Path(MEDIA_ROOT).resolve()


def validate_local_video_source(raw_path: str) -> tuple[Path, str]:
    """Return the canonical path and type of a supported local video source.

    Only first-level regular files and first-level regular directories in the
    media root are accepted. Directory sources must contain at least one
    supported, readable video file.
    """
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise LocalVideoError(
            "invalid_path",
            "Select a video file or folder from the media library.",
        )

    candidate = Path(raw_path)

    if not candidate.is_absolute() or ".." in candidate.parts:
        raise LocalVideoError(
            "invalid_path",
            "Select a video file or folder from the media library.",
        )

    if candidate.name.startswith("."):
        raise LocalVideoError(
            "invalid_path",
            "Hidden files and folders cannot be used as a local video source.",
        )

    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise LocalVideoError(
            "not_found",
            "The selected source is no longer available.",
            status_code=404,
        ) from None

    try:
        entry_stat = candidate.lstat()
    except OSError:
        raise LocalVideoError(
            "not_found",
            "The selected source is no longer available.",
            status_code=404,
        ) from None

    root = get_media_root()

    if resolved == root:
        raise LocalVideoError(
            "invalid_path",
            "Select a video file or a first-level folder from the media library.",
        )

    if resolved.parent != root:
        if stat.S_ISDIR(entry_stat.st_mode):
            raise LocalVideoError(
                "outside_media_root",
                "Select a first-level folder from the media library.",
            )
        raise LocalVideoError(
            "outside_media_root",
            "Select a video file from the media library.",
        )

    if stat.S_ISLNK(entry_stat.st_mode):
        if resolved.is_dir():
            raise LocalVideoError(
                "invalid_path",
                "Symbolic links cannot be used as a local video source.",
            )
        raise LocalVideoError(
            "not_a_file",
            "Select a regular video file from the media library.",
        )

    if stat.S_ISREG(entry_stat.st_mode):
        if not local_video_directory.is_supported_video_name(candidate.name):
            raise LocalVideoError(
                "unsupported_format",
                "The selected file is not a supported video format.",
            )

        if entry_stat.st_size <= 0:
            raise LocalVideoError(
                "empty_file",
                "The selected video file is empty.",
            )

        try:
            with candidate.open("rb") as video_file:
                video_file.read(1)
        except OSError:
            raise LocalVideoError(
                "unreadable",
                "The selected video file cannot be read.",
                status_code=403,
            ) from None

        return resolved, "file"

    if stat.S_ISDIR(entry_stat.st_mode):
        try:
            videos = local_video_directory.scan_directory_videos(candidate, strict=True)
        except local_video_directory.LocalVideoDirectoryError as error:
            raise LocalVideoError(
                error.code,
                error.message,
                status_code=error.status_code,
            ) from None
        except OSError:
            raise LocalVideoError(
                "unreadable_directory",
                "The selected folder cannot be read.",
                status_code=403,
            ) from None

        if not videos:
            raise LocalVideoError(
                "empty_directory",
                "The selected folder does not contain any supported video files.",
            )

        return resolved, "directory"

    raise LocalVideoError(
        "invalid_path",
        "Select a regular video file or folder from the media library.",
    )


def validate_local_video_path(raw_path: str) -> Path:
    """Return the canonical path of a supported, readable video in the media root.

    Only first-level regular files are accepted. Symlinks and subdirectories are
    rejected so the API cannot be used to browse outside the media root.
    """
    path, source_type = validate_local_video_source(raw_path)

    if source_type != "file":
        raise LocalVideoError(
            "not_a_file",
            "Select a regular video file from the media library.",
        )

    return path


def list_local_videos() -> list[dict]:
    root = get_media_root()
    videos: list[dict] = []

    try:
        entries = os.scandir(root)
    except OSError:
        logger.warning("Unable to read the local video media root")
        return videos

    with entries:
        for entry in entries:
            if entry.name.startswith("."):
                continue

            try:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue

            if Path(entry.name).suffix.lower() not in LOCAL_VIDEO_EXTENSIONS:
                continue

            try:
                entry_stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue

            if entry_stat.st_size <= 0:
                continue

            # Only offer files the wizard can actually probe right now.
            try:
                with open(entry.path, "rb") as video_file:
                    video_file.read(1)
            except OSError:
                continue

            videos.append(
                {
                    "name": entry.name,
                    "path": str(root / entry.name),
                    "size": entry_stat.st_size,
                    "modified_at": datetime.fromtimestamp(
                        entry_stat.st_mtime, tz=UTC
                    ).isoformat(),
                }
            )

    videos.sort(key=lambda video: video["name"].lower())
    return videos


def list_local_directories() -> list[dict]:
    root = get_media_root()
    directories: list[dict] = []

    try:
        entries = os.scandir(root)
    except OSError:
        logger.warning("Unable to read the local video media root")
        return directories

    with entries:
        for entry in entries:
            if entry.name.startswith("."):
                continue

            try:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue

            try:
                videos = local_video_directory.scan_directory_videos(
                    Path(entry.path), strict=True
                )
            except (local_video_directory.LocalVideoDirectoryError, OSError):
                continue

            if not videos:
                continue

            directories.append(
                {
                    "name": entry.name,
                    "path": str(root / entry.name),
                    "video_count": len(videos),
                }
            )

    directories.sort(
        key=lambda directory: (
            local_video_directory.natural_sort_key(directory["name"]),
            directory["name"],
        )
    )
    return directories


class LocalVideoProbeBody(BaseModel):
    path: str


def _parse_frame_rate(value: Any) -> float:
    if not value:
        return 0.0

    text = str(value)

    try:
        if "/" in text:
            numerator, denominator = text.split("/", 1)
            if float(denominator) == 0:
                return 0.0
            return float(numerator) / float(denominator)
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def calculate_detect_dimensions(width: int, height: int) -> tuple[int, int]:
    """Derive even detect dimensions with a 720 px short side and no upscale."""
    if width <= 0 or height <= 0:
        raise LocalVideoError(
            "probe_failed",
            "The selected video has invalid dimensions.",
        )

    if width <= height:
        scale = min(1.0, 720 / width)
    else:
        scale = min(1.0, 720 / height)

    detect_width = max(2, int(width * scale) // 2 * 2)
    detect_height = max(2, int(height * scale) // 2 * 2)
    return detect_width, detect_height


_VIDEO_ENCODERS: dict[str, tuple[str, ...]] = {
    "h264": ("libx264",),
    "hevc": ("libx265",),
    "mpeg4": ("mpeg4",),
    "mpeg2video": ("mpeg2video",),
    "vp8": ("libvpx",),
    "vp9": ("libvpx-vp9",),
    "av1": ("libsvtav1", "libaom-av1"),
    "prores": ("prores",),
    "mjpeg": ("mjpeg",),
    "theora": ("libtheora",),
}

_AUDIO_ENCODERS: dict[str, str] = {
    "aac": "aac",
    "mp3": "libmp3lame",
    "ac3": "ac3",
    "eac3": "eac3",
    "opus": "libopus",
    "vorbis": "libvorbis",
    "flac": "flac",
    "alac": "alac",
    "pcm_s16le": "pcm_s16le",
    "pcm_s24le": "pcm_s24le",
    "pcm_f32le": "pcm_f32le",
    "mp2": "mp2",
}


def _loop_dir(camera: str) -> Path:
    return LOCAL_VIDEO_LOOP_ROOT / camera


def _validate_loop_camera(camera: str) -> None:
    if not isinstance(camera, str) or not re.fullmatch(REGEX_CAMERA_NAME, camera):
        raise LocalVideoError(
            "invalid_name",
            "Camera names must use letters, numbers, dashes, or underscores.",
        )


def _video_encoder_candidates(codec: str | None) -> tuple[str, ...]:
    if not codec:
        return ()

    return _VIDEO_ENCODERS.get(codec.lower(), ())


def _audio_encoder(codec: str | None) -> str | None:
    if not codec:
        return None

    return _AUDIO_ENCODERS.get(codec.lower())


def _gap_container(codec: str) -> tuple[str, str]:
    codec = codec.lower()

    if codec == "prores":
        return ".mov", "mov"
    if codec == "theora":
        return ".ogv", "ogg"
    if codec in ("vp8", "vp9"):
        return ".webm", "webm"

    return ".mkv", "matroska"


def _concat_quote(value: str) -> str:
    try:
        return local_video_loop.quote_concat_path(value)
    except ValueError:
        raise LocalVideoError(
            "invalid_path",
            "Video paths cannot contain line breaks.",
        ) from None


def _write_loop_playlist(
    destination: Path,
    source_path: Path,
    gap_path: Path,
    repetitions: int,
) -> None:
    try:
        local_video_loop.write_loop_playlist(
            destination,
            source_path,
            gap_path,
            repetitions,
        )
    except ValueError:
        raise LocalVideoError(
            "invalid_path",
            "Video paths cannot contain line breaks.",
        ) from None


def _safe_fps(value: Any) -> float:
    try:
        fps = float(value)
    except (TypeError, ValueError):
        return 10.0

    if not math.isfinite(fps) or fps <= 0:
        return 10.0

    return max(1.0, fps)


def _build_gap_command(
    ffmpeg: FfmpegConfig,
    metadata: dict,
    destination: Path,
    encoder: str,
) -> list[str]:
    video = metadata["video"]
    width = int(video["width"])
    height = int(video["height"])
    fps = _safe_fps(video.get("fps"))
    pixel_format = video.get("pixel_format") or "yuv420p"

    if encoder == "prores":
        pixel_format = "yuv422p10le"
    elif encoder == "mjpeg":
        pixel_format = "yuvj420p"

    audio = metadata.get("audio") or {}
    has_audio = bool(audio.get("has_audio"))
    command = [
        ffmpeg.ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c=black:s={width}x{height}:r={fps}:d={LOCAL_VIDEO_GAP_SECONDS}",
    ]

    if has_audio:
        sample_rate = _as_int(audio.get("sample_rate")) or 44100
        channels = _as_int(audio.get("channels")) or 2
        layout = audio.get("channel_layout") or ("stereo" if channels >= 2 else "mono")
        command += [
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=channel_layout={layout}:sample_rate={sample_rate}",
        ]

    command += [
        "-t",
        str(LOCAL_VIDEO_GAP_SECONDS),
        "-c:v",
        encoder,
        "-pix_fmt",
        pixel_format,
        "-g",
        str(max(1, round(fps))),
    ]

    if encoder in ("libx264", "libx265"):
        command += ["-preset", "ultrafast"]
        if encoder == "libx265":
            command += ["-x265-params", "log-level=error"]
    elif encoder in ("libvpx", "libvpx-vp9"):
        command += ["-deadline", "realtime", "-cpu-used", "8", "-b:v", "0"]
    elif encoder == "libsvtav1":
        command += ["-preset", "8"]
    elif encoder == "libaom-av1":
        command += ["-cpu-used", "8", "-row-mt", "1"]

    if has_audio:
        audio_encoder = _audio_encoder(audio.get("codec"))
        if not audio_encoder:
            raise LocalVideoError(
                "unsupported_audio_codec",
                "Loop gaps are not supported for this audio codec.",
            )

        command += [
            "-c:a",
            audio_encoder,
            "-ar",
            str(sample_rate),
            "-ac",
            str(channels),
            "-shortest",
        ]
    else:
        command += ["-an"]

    command.append(str(destination))
    return command


def _verify_gap_media(
    ffmpeg: FfmpegConfig,
    destination: Path,
    metadata: dict,
) -> bool:
    completed = ffprobe_stream(ffmpeg, str(destination), detailed=True)
    if completed.returncode != 0:
        return False

    output = completed.stdout
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")

    try:
        payload = json.loads(output or "{}")
    except (TypeError, ValueError):
        return False

    streams = payload.get("streams") or []
    gap_video = next(
        (stream for stream in streams if stream.get("codec_type") == "video"),
        None,
    )
    if not gap_video:
        return False

    expected_codec = (metadata.get("video") or {}).get("codec")
    if expected_codec and gap_video.get("codec_name") != expected_codec:
        return False

    duration = _as_float(gap_video.get("duration"))
    if duration is None:
        duration = _as_float((payload.get("format") or {}).get("duration"))
    if duration is None or duration < LOCAL_VIDEO_GAP_SECONDS - 0.5:
        return False

    audio = metadata.get("audio") or {}
    gap_audio = next(
        (stream for stream in streams if stream.get("codec_type") == "audio"),
        None,
    )

    if audio.get("has_audio"):
        if gap_audio is None:
            return False
        if audio.get("codec") and gap_audio.get("codec_name") != audio.get("codec"):
            return False
        if audio.get("channels") and _as_int(gap_audio.get("channels")) != _as_int(
            audio.get("channels")
        ):
            return False
        if audio.get("sample_rate") and _as_int(
            gap_audio.get("sample_rate")
        ) != _as_int(audio.get("sample_rate")):
            return False
    elif gap_audio is not None:
        return False

    return True


def generate_gap_media(
    ffmpeg: FfmpegConfig,
    metadata: dict,
    destination: Path,
) -> Path:
    codec = (metadata.get("video") or {}).get("codec") or ""
    candidates = _video_encoder_candidates(codec)

    if not candidates:
        raise LocalVideoError(
            "unsupported_video_codec",
            f"Loop gaps are not supported for the {codec or 'unknown'} video codec.",
        )

    audio = metadata.get("audio") or {}
    if audio.get("has_audio") and not _audio_encoder(audio.get("codec")):
        raise LocalVideoError(
            "unsupported_audio_codec",
            "Loop gaps are not supported for this audio codec.",
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    video = metadata["video"]
    timeout = 180 if int(video["width"]) * int(video["height"]) > 1920 * 1080 else 90
    last_error: Any = None

    for encoder in candidates:
        try:
            command = _build_gap_command(ffmpeg, metadata, destination, encoder)
            completed = sp.run(command, capture_output=True, timeout=timeout)
        except (OSError, sp.TimeoutExpired) as error:
            last_error = error
            destination.unlink(missing_ok=True)
            continue

        if completed.returncode != 0:
            last_error = completed.stderr
            destination.unlink(missing_ok=True)
            continue

        if _verify_gap_media(ffmpeg, destination, metadata):
            return destination

        last_error = "gap verification failed"
        destination.unlink(missing_ok=True)

    logger.error("Unable to generate local video loop gap: %s", last_error)
    raise LocalVideoError(
        "gap_generation_failed",
        "The 5 second loop gap could not be generated for this video.",
    )


def prepare_local_video_loop(
    ffmpeg: FfmpegConfig,
    camera: str,
    source_path: Path,
    metadata: dict,
) -> Path:
    _validate_loop_camera(camera)

    try:
        LOCAL_VIDEO_LOOP_ROOT.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise LocalVideoError(
            "gap_generation_failed",
            "The loop gap directory could not be created.",
        ) from error

    final_dir = _loop_dir(camera)
    try:
        temp_dir = Path(
            tempfile.mkdtemp(
                prefix=f".{camera}-",
                dir=str(LOCAL_VIDEO_LOOP_ROOT),
            )
        )
    except OSError as error:
        raise LocalVideoError(
            "gap_generation_failed",
            "The loop gap directory could not be created.",
        ) from error

    try:
        codec = (metadata.get("video") or {}).get("codec") or ""
        suffix, _ = _gap_container(codec)
        gap_path = temp_dir / f"gap{suffix}"
        generate_gap_media(ffmpeg, metadata, gap_path)

        # The go2rtc ffmpeg source cannot pass concat's -safe 0 flag through
        # its allowlisted URL parameters, so the playlist uses relative entries
        # and a symlink to the source file. This keeps live restreaming and the
        # FFmpeg loop inputs reading the same controlled playlist.
        source_link_name = f"source{source_path.suffix.lower()}"
        source_link = temp_dir / source_link_name
        try:
            os.symlink(source_path, source_link)
        except OSError as error:
            raise LocalVideoError(
                "source_link_failed",
                "The local video source could not be linked for playback.",
            ) from error

        playlist_path = temp_dir / "loop.ffconcat"
        source_duration = (metadata.get("container") or {}).get("duration") or (
            metadata.get("video") or {}
        ).get("duration")
        repetitions = local_video_loop.calculate_loop_repetitions(source_duration)
        _write_loop_playlist(
            playlist_path,
            Path(source_link_name),
            Path(gap_path.name),
            repetitions,
        )
        try:
            local_video_loop.write_source_metadata(temp_dir, source_path, "file")
        except OSError as error:
            raise LocalVideoError(
                "source_metadata_failed",
                "The local video source metadata could not be written.",
            ) from error

        if final_dir.is_symlink():
            final_dir.unlink()
        elif final_dir.exists():
            shutil.rmtree(final_dir)

        os.replace(temp_dir, final_dir)
        return final_dir / "loop.ffconcat"
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def prepare_local_video_directory_loop(
    ffmpeg: FfmpegConfig,
    camera: str,
    source_path: Path,
    metadata: dict,
) -> tuple[Path, dict, local_video_directory.TranscodeTarget]:
    """Prepare intermediates, gap, manifest, and playlist for a directory."""
    _validate_loop_camera(camera)
    target = local_video_directory.choose_transcode_target(metadata["video"])

    try:
        LOCAL_VIDEO_LOOP_ROOT.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise LocalVideoError(
            "gap_generation_failed",
            "The loop directory could not be created.",
        ) from error

    final_dir = _loop_dir(camera)
    try:
        temp_dir = Path(
            tempfile.mkdtemp(
                prefix=f".{camera}-",
                dir=str(LOCAL_VIDEO_LOOP_ROOT),
            )
        )
    except OSError as error:
        raise LocalVideoError(
            "gap_generation_failed",
            "The loop directory could not be created.",
        ) from error

    try:
        previous_manifest = local_video_directory.read_directory_manifest(
            final_dir / local_video_directory.LOCAL_VIDEO_MANIFEST_NAME
        )
        reusable = local_video_directory.reusable_intermediates(
            previous_manifest,
            final_dir,
            target,
        )
        manifest = local_video_directory.prepare_directory_media(
            ffmpeg,
            source_path,
            metadata["files"],
            target,
            temp_dir,
            reusable=reusable,
        )
        relative_files = [Path(entry["intermediate"]) for entry in manifest["files"]]
        repetitions = local_video_loop.calculate_sequence_repetitions(
            [entry["duration"] for entry in manifest["files"]]
        )
        local_video_loop.write_sequence_playlist(
            temp_dir / "loop.ffconcat",
            relative_files,
            Path(local_video_directory.LOCAL_VIDEO_GAP_NAME),
            repetitions,
        )
        try:
            local_video_loop.write_source_metadata(temp_dir, source_path, "directory")
        except OSError as error:
            raise LocalVideoError(
                "source_metadata_failed",
                "The local video source metadata could not be written.",
            ) from error

        if final_dir.is_symlink():
            final_dir.unlink()
        elif final_dir.exists():
            shutil.rmtree(final_dir)

        os.replace(temp_dir, final_dir)
        return final_dir / "loop.ffconcat", manifest, target
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def rebuild_local_video_directory_camera(
    ffmpeg: FfmpegConfig,
    camera: str,
    manifest: dict,
) -> Path:
    """Rebuild one directory camera from its stored manifest."""
    source_path, source_type = validate_local_video_source(manifest["source_path"])

    if source_type != "directory":
        raise LocalVideoError(
            "invalid_path",
            "The stored local video source is no longer a folder.",
        )

    files = local_video_directory.scan_directory_videos(source_path, strict=True)

    if not files:
        raise LocalVideoError(
            "empty_directory",
            "The selected folder does not contain any supported video files.",
        )

    metadata = probe_local_video_directory(ffmpeg, source_path, files)
    playlist, _manifest, _target = prepare_local_video_directory_loop(
        ffmpeg,
        camera,
        source_path,
        metadata,
    )
    return playlist


def rebuild_local_video_directory_cameras(
    ffmpeg: FfmpegConfig,
    cameras: dict,
) -> dict[str, Path]:
    """Rebuild every managed directory source before camera processes start.

    A camera is only rebuilt when it has a valid directory manifest. Missing,
    empty, or unreadable sources are logged and skipped so the previous
    playlist keeps working. One camera failing never blocks the others.
    """
    rebuilt: dict[str, Path] = {}

    try:
        if not LOCAL_VIDEO_LOOP_ROOT.is_dir():
            return rebuilt
    except OSError:
        return rebuilt

    for camera in sorted(cameras):
        manifest_path = (
            _loop_dir(camera) / local_video_directory.LOCAL_VIDEO_MANIFEST_NAME
        )

        if not manifest_path.is_file():
            continue

        manifest = local_video_directory.read_directory_manifest(manifest_path)

        if manifest is None:
            logger.warning(
                "Ignoring an invalid local video folder manifest for %s", camera
            )
            continue

        try:
            rebuilt[camera] = rebuild_local_video_directory_camera(
                ffmpeg,
                camera,
                manifest,
            )
            logger.info("Rebuilt the local video folder playlist for %s", camera)
        except (
            LocalVideoError,
            local_video_directory.LocalVideoDirectoryError,
        ) as error:
            logger.warning(
                "Keeping the previous local video folder playlist for %s: %s",
                camera,
                error.message,
            )
        except OSError as error:
            logger.warning(
                "Keeping the previous local video folder playlist for %s: %s",
                camera,
                error,
            )
        except Exception:
            logger.exception(
                "Keeping the previous local video folder playlist for %s",
                camera,
            )

    return rebuilt


def cleanup_local_video_loop(camera: str) -> None:
    try:
        _validate_loop_camera(camera)
    except LocalVideoError:
        return

    target = _loop_dir(camera)

    if target.is_symlink():
        target.unlink(missing_ok=True)
    elif target.exists():
        shutil.rmtree(target, ignore_errors=True)


def cleanup_local_video_loop_path(input_path: str | Path) -> bool:
    try:
        raw_path = Path(input_path)
    except (TypeError, ValueError):
        return False

    candidate = raw_path.parent if raw_path.name == "loop.ffconcat" else raw_path

    try:
        loop_root = LOCAL_VIDEO_LOOP_ROOT.resolve()
        candidate_parent = candidate.parent.resolve()
    except (OSError, RuntimeError):
        return False

    if candidate_parent != loop_root:
        return False

    if candidate.is_symlink():
        candidate.unlink(missing_ok=True)
    elif candidate.is_dir():
        shutil.rmtree(candidate, ignore_errors=True)
    elif candidate.exists():
        candidate.unlink(missing_ok=True)

    return True


def build_local_video_go2rtc_source(playlist_path: Path) -> str:
    """Build the safe go2rtc ffmpeg source for a managed loop playlist."""
    source = f"ffmpeg:{playlist_path}#video=copy#audio=copy"

    if is_restricted_go2rtc_api_source(source):
        raise LocalVideoError(
            "unsafe_go2rtc_source",
            "The generated go2rtc source does not pass the local stream security policy.",
        )

    return source


def build_local_video_audio_input(name: str) -> dict[str, Any]:
    """Build the audio-only input that reads the camera go2rtc restream."""
    return {
        "path": f"{LOCAL_VIDEO_RTSP_SERVER}/{name}",
        "input_args": LOCAL_VIDEO_RESTREAM_INPUT_ARGS,
        "roles": ["audio"],
    }


def get_go2rtc_streams(frigate_config: Any) -> dict[str, Any]:
    """Return configured go2rtc streams from a runtime config or test stub."""
    go2rtc = getattr(frigate_config, "go2rtc", None)

    if isinstance(go2rtc, dict):
        streams = go2rtc.get("streams")
        return streams if isinstance(streams, dict) else {}

    if go2rtc is not None and hasattr(go2rtc, "model_dump"):
        try:
            dumped = go2rtc.model_dump()
        except Exception:
            dumped = None
        if isinstance(dumped, dict):
            streams = dumped.get("streams")
            return streams if isinstance(streams, dict) else {}

    streams = getattr(go2rtc, "streams", None)
    return streams if isinstance(streams, dict) else {}


def build_camera_config(
    name: str,
    path: Path,
    metadata: dict,
    friendly_name: str | None = None,
    include_go2rtc: bool = True,
) -> dict:
    """Build the camera configuration for a local video."""
    video = metadata["video"]
    detect_width, detect_height = calculate_detect_dimensions(
        video["width"], video["height"]
    )
    camera: dict[str, Any] = {
        "enabled": True,
        "ffmpeg": {
            "inputs": [
                {
                    "path": str(path),
                    "input_args": LOCAL_VIDEO_LOOP_INPUT_ARGS,
                    "roles": ["detect", "record"],
                },
                build_local_video_audio_input(name),
            ]
        },
        "detect": {
            "width": detect_width,
            "height": detect_height,
            "fps": DEFAULT_DETECT_FPS,
        },
        "live": {
            "streams": {
                "Stream 1": name,
            }
        },
    }

    if friendly_name:
        camera["friendly_name"] = friendly_name

    config: dict[str, Any] = {"cameras": {name: camera}}

    if include_go2rtc:
        config["go2rtc"] = {"streams": {name: build_local_video_go2rtc_source(path)}}

    return config


def probe_local_video(ffmpeg: FfmpegConfig, path: Path) -> dict:
    """Probe a validated local video and return the fields the wizard needs."""
    completed = ffprobe_stream(ffmpeg, str(path), detailed=True)
    stdout = completed.stdout
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", errors="replace")

    if completed.returncode != 0:
        raise LocalVideoError(
            "probe_failed",
            "The selected video could not be read. Check the file and try again.",
        )

    try:
        payload = json.loads(stdout or "{}")
    except (TypeError, ValueError):
        raise LocalVideoError(
            "probe_failed",
            "The selected video could not be read. Check the file and try again.",
        ) from None

    streams = payload.get("streams") or []
    video = next(
        (stream for stream in streams if stream.get("codec_type") == "video"),
        None,
    )

    if not video:
        raise LocalVideoError(
            "no_video_stream",
            "The selected file does not contain a video stream.",
        )

    width = _as_int(video.get("width"))
    height = _as_int(video.get("height"))

    if not width or not height:
        raise LocalVideoError(
            "probe_failed",
            "The selected video has invalid dimensions.",
        )

    container = payload.get("format") or {}
    duration = _as_float(container.get("duration")) or _as_float(video.get("duration"))

    audio = next(
        (stream for stream in streams if stream.get("codec_type") == "audio"),
        None,
    )

    return {
        "video": {
            "codec": video.get("codec_name") or video.get("codec_long_name") or "",
            "width": width,
            "height": height,
            "fps": _parse_frame_rate(
                video.get("avg_frame_rate") or video.get("r_frame_rate")
            ),
            "duration": duration,
            "pixel_format": video.get("pix_fmt"),
        },
        "audio": {
            "has_audio": audio is not None,
            "codec": audio.get("codec_name") if audio else None,
            "sample_rate": _as_int(audio.get("sample_rate")) if audio else None,
            "channel_layout": audio.get("channel_layout") if audio else None,
            "channels": _as_int(audio.get("channels")) if audio else None,
        },
        "container": {
            "format": container.get("format_name") or "",
            "duration": duration,
            "size": _as_int(container.get("size")),
        },
    }


def probe_local_video_directory(
    ffmpeg: FfmpegConfig, directory: Path, files: list[Path]
) -> dict:
    """Probe an ordered directory source and return aggregate metadata."""
    probed: list[dict] = []
    for path in files:
        try:
            metadata = probe_local_video(ffmpeg, path)
        except LocalVideoError as error:
            raise LocalVideoError(
                error.code,
                f"{path.name}: {error.message}",
                status_code=error.status_code,
            ) from error

        try:
            entry_stat = path.stat()
        except OSError:
            raise LocalVideoError(
                "source_changed",
                f"{path.name} disappeared while probing the directory.",
                status_code=409,
            ) from None

        probed.append(
            {
                "name": path.name,
                "path": str(path),
                "size": entry_stat.st_size,
                "modified_at": datetime.fromtimestamp(
                    entry_stat.st_mtime, tz=UTC
                ).isoformat(),
                **metadata,
            }
        )

    first_video = probed[0]["video"] if probed else {}
    total_duration = sum(float(entry["video"].get("duration") or 0) for entry in probed)

    return {
        "source_type": "directory",
        "directory": {
            "name": directory.name,
            "path": str(directory),
            "video_count": len(probed),
        },
        "files": probed,
        "video": first_video,
        "total_duration": total_duration,
    }


@router.post(
    "/local_videos/probe",
    dependencies=[
        Depends(allow_any_authenticated()),
        Depends(require_role(["admin"])),
    ],
    summary="Probe a local video file or folder",
    description=(
        "Validate a local video file or first-level folder in the Frigate "
        "media root and return its video and container metadata."
    ),
)
def probe_local_video_endpoint(request: Request, body: LocalVideoProbeBody):
    try:
        path, source_type = validate_local_video_source(body.path)
        ffmpeg = request.app.frigate_config.ffmpeg

        if source_type == "file":
            metadata = probe_local_video(ffmpeg, path)
            response = {
                "success": True,
                "path": str(path),
                "source_type": "file",
                **metadata,
            }
        else:
            files = local_video_directory.scan_directory_videos(path, strict=True)
            metadata = probe_local_video_directory(ffmpeg, path, files)
            response = {
                "success": True,
                "path": str(path),
                **metadata,
            }
    except (
        LocalVideoError,
        local_video_directory.LocalVideoDirectoryError,
    ) as error:
        return local_video_error_response(error)

    return response


class LocalVideoCameraBody(BaseModel):
    name: str
    path: str
    friendly_name: str | None = None


class LocalVideoSourceUpdateBody(BaseModel):
    path: str


def _validate_camera_name(name: str) -> str:
    if not isinstance(name, str) or not name or len(name) > 64:
        raise LocalVideoError(
            "invalid_name",
            "Camera names must use letters, numbers, dashes, or underscores.",
        )

    if not re.fullmatch(REGEX_CAMERA_NAME, name):
        raise LocalVideoError(
            "invalid_name",
            "Camera names must use letters, numbers, dashes, or underscores.",
        )

    return name


@router.post(
    "/local_videos/cameras",
    dependencies=[
        Depends(allow_any_authenticated()),
        Depends(require_role(["admin"])),
    ],
    summary="Create a camera from a local video",
    description=(
        "Validate and probe a local video, then add it as a looping camera. "
        "A same-name go2rtc stream with video and audio copy is generated when "
        "none exists (an existing same-name stream is reused without being "
        "overwritten), and an audio-only RTSP input is added so live view, "
        "audio detection, and transcription share the same stream. Restart is "
        "required to apply the generated configuration."
    ),
)
def create_local_video_camera(request: Request, body: LocalVideoCameraBody):
    playlist_path: Path | None = None
    cleanup_camera: str | None = None
    file_count: int | None = None

    try:
        name = _validate_camera_name(body.name)

        if name in request.app.frigate_config.cameras:
            raise LocalVideoError(
                "camera_exists",
                "A camera with this name already exists.",
                status_code=409,
            )

        path, source_type = validate_local_video_source(body.path)
        ffmpeg = request.app.frigate_config.ffmpeg
        go2rtc_stream_reused = name in get_go2rtc_streams(request.app.frigate_config)

        if source_type == "file":
            metadata = probe_local_video(ffmpeg, path)
            playlist_path = prepare_local_video_loop(ffmpeg, name, path, metadata)
            cleanup_camera = name
            config_data = build_camera_config(
                name,
                playlist_path,
                metadata,
                friendly_name=(
                    body.friendly_name.strip() if body.friendly_name else None
                ),
                include_go2rtc=not go2rtc_stream_reused,
            )
        else:
            files = local_video_directory.scan_directory_videos(path, strict=True)
            metadata = probe_local_video_directory(ffmpeg, path, files)
            playlist_path, manifest, target = prepare_local_video_directory_loop(
                ffmpeg,
                name,
                path,
                metadata,
            )
            cleanup_camera = name
            file_count = len(manifest["files"])
            config_data = build_camera_config(
                name,
                playlist_path,
                {
                    **metadata,
                    "video": {
                        **metadata["video"],
                        "width": target.width,
                        "height": target.height,
                        "fps": target.fps,
                    },
                },
                friendly_name=(
                    body.friendly_name.strip() if body.friendly_name else None
                ),
                include_go2rtc=not go2rtc_stream_reused,
            )
    except (
        LocalVideoError,
        local_video_directory.LocalVideoDirectoryError,
    ) as error:
        if cleanup_camera:
            cleanup_local_video_loop(cleanup_camera)
        return local_video_error_response(error)

    config_body = AppConfigSetBody(
        config_data=config_data,
        requires_restart=1,
        update_topic=f"config/cameras/{name}/add",
    )

    try:
        response = apply_config_set(request, config_body)
    except Exception:
        logger.exception("Failed to save local video camera config")
        if cleanup_camera:
            cleanup_local_video_loop(cleanup_camera)
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "config_write_failed",
                "message": "The camera configuration could not be saved.",
            },
        )

    if response.status_code != 200:
        if cleanup_camera:
            cleanup_local_video_loop(cleanup_camera)
        return response

    payload: dict[str, Any] = {
        "success": True,
        "name": name,
        "path": str(path),
        "playlist": str(playlist_path),
        "source_type": source_type,
        "loop_gap_seconds": LOCAL_VIDEO_GAP_SECONDS,
        "go2rtc_stream_reused": go2rtc_stream_reused,
        "restart_required": True,
        "message": "Camera created. Restart myVision to apply all changes.",
    }

    if file_count is not None:
        payload["file_count"] = file_count

    return payload


def _local_video_loop(camera_config, camera: str) -> tuple[Path, Path] | None:
    """Return the playlist and loop directory managed for a camera."""
    for camera_input in camera_config.ffmpeg.inputs:
        if local_video_loop.managed_loop_camera(camera_input.path) == camera:
            playlist = Path(camera_input.path)
            return playlist, playlist.parent

    return None


def _go2rtc_stream_sources(stream: Any) -> list[str]:
    """Return non-empty string sources from a go2rtc stream config value."""
    if isinstance(stream, str):
        stripped = stream.strip()
        return [stripped] if stripped else []

    if isinstance(stream, list):
        return [
            source.strip()
            for source in stream
            if isinstance(source, str) and source.strip()
        ]

    return []


def is_managed_local_video_go2rtc_stream(
    camera: str,
    camera_config: Any,
    stream: Any,
) -> bool:
    """Return whether a go2rtc stream value is the one generated for a camera."""
    loop = _local_video_loop(camera_config, camera)
    if loop is None:
        return False

    try:
        expected = build_local_video_go2rtc_source(loop[0])
    except LocalVideoError:
        return False

    sources = _go2rtc_stream_sources(stream)
    return len(sources) == 1 and sources[0] == expected


def has_managed_local_video_loop(camera: str, camera_config: Any) -> bool:
    """Return whether a camera still uses a managed local-video loop input."""
    return _local_video_loop(camera_config, camera) is not None


def remove_managed_local_video_go2rtc_stream(
    config_data: dict[str, Any],
    camera: str,
    camera_config: Any,
) -> bool:
    """Remove a generated go2rtc stream from raw config data when it is managed."""
    go2rtc = config_data.get("go2rtc")
    if not isinstance(go2rtc, dict):
        return False

    streams = go2rtc.get("streams")
    if not isinstance(streams, dict) or camera not in streams:
        return False

    if not is_managed_local_video_go2rtc_stream(camera, camera_config, streams[camera]):
        return False

    del streams[camera]
    return True


def _updated_local_video_inputs(
    camera_config: Any, camera: str, path: Path
) -> list[dict[str, Any]]:
    """Keep the loop and audio inputs synchronized during a source update."""
    audio_path = f"{LOCAL_VIDEO_RTSP_SERVER}/{camera}"
    inputs: list[dict[str, Any]] = []
    loop_updated = False

    for camera_input in camera_config.ffmpeg.inputs:
        input_data = camera_input.model_dump(
            mode="json", exclude_none=True, exclude_unset=True
        )
        input_path = str(input_data.get("path", ""))

        if local_video_loop.managed_loop_camera(input_path) == camera:
            if loop_updated:
                continue

            input_data["path"] = str(path)
            input_data["input_args"] = LOCAL_VIDEO_LOOP_INPUT_ARGS
            roles = [role for role in input_data.get("roles", []) if role != "audio"]
            for role in ("detect", "record"):
                if role not in roles:
                    roles.append(role)
            input_data["roles"] = roles
            loop_updated = True
            inputs.append(input_data)
            continue

        if input_path == audio_path and "audio" in input_data.get("roles", []):
            continue

        inputs.append(input_data)

    if not loop_updated:
        inputs.insert(
            0,
            {
                "path": str(path),
                "input_args": LOCAL_VIDEO_LOOP_INPUT_ARGS,
                "roles": ["detect", "record"],
            },
        )

    inputs.append(build_local_video_audio_input(camera))
    return inputs


def _current_local_video_source(
    loop_dir: Path, playlist: Path
) -> dict[str, Any] | None:
    """Resolve the stored source of a local video camera, if known."""
    metadata = local_video_loop.read_source_metadata(loop_dir)
    if metadata is not None:
        return metadata

    manifest = local_video_directory.read_directory_manifest(
        loop_dir / local_video_directory.LOCAL_VIDEO_MANIFEST_NAME
    )
    if manifest is not None:
        return {
            "source_path": manifest["source_path"],
            "source_type": "directory",
        }

    return local_video_loop.infer_source_from_playlist(playlist)


def _restore_local_video_loop(loop_dir: Path, backup: Path | None) -> None:
    """Remove any partial replacement and restore the previous loop."""
    if backup is None:
        return

    if loop_dir.exists() or loop_dir.is_symlink():
        shutil.rmtree(loop_dir, ignore_errors=True)
    if backup.exists() or backup.is_symlink():
        os.replace(backup, loop_dir)


def _probe_replacement_source(
    ffmpeg: FfmpegConfig, camera: str, path: Path, source_type: str
) -> tuple[Path, dict[str, Any]]:
    """Build loop artifacts for a replacement source and return its video info."""
    if source_type == "file":
        metadata = probe_local_video(ffmpeg, path)
        playlist = prepare_local_video_loop(ffmpeg, camera, path, metadata)
        return playlist, metadata["video"]

    files = local_video_directory.scan_directory_videos(path, strict=True)
    metadata = probe_local_video_directory(ffmpeg, path, files)
    playlist, _manifest, target = prepare_local_video_directory_loop(
        ffmpeg, camera, path, metadata
    )
    video = dict(metadata["video"])
    video.update(
        {
            "width": target.width,
            "height": target.height,
            "fps": target.fps,
        }
    )
    return playlist, video


@router.put(
    "/local_videos/cameras/{camera}/source",
    dependencies=[
        Depends(allow_any_authenticated()),
        Depends(require_role(["admin"])),
    ],
    summary="Replace the source of a local video camera",
    response_model=None,
    description=(
        "Replace a local video camera's file or directory with another source "
        "of the same type. Generated loop artifacts, the audio-only RTSP input, "
        "and a managed go2rtc stream are synchronized, detect dimensions are "
        "rebuilt, and the old source remains untouched. A user-defined "
        "same-name go2rtc stream is preserved."
    ),
)
def update_local_video_source(
    request: Request, camera: str, body: LocalVideoSourceUpdateBody
) -> JSONResponse | dict[str, Any]:
    """Replace a local video camera's source while preserving its identity."""
    camera_config = request.app.frigate_config.cameras.get(camera)
    if camera_config is None:
        return JSONResponse(
            status_code=404,
            content={
                "success": False,
                "error": "camera_not_found",
                "message": "Camera not found.",
            },
        )

    loop = _local_video_loop(camera_config, camera)
    if loop is None:
        return local_video_error_response(
            LocalVideoError(
                "not_local_video",
                "This camera is not backed by a local video source.",
            )
        )

    playlist, loop_dir = loop
    current = _current_local_video_source(loop_dir, playlist)
    if current is None:
        return local_video_error_response(
            LocalVideoError(
                "unknown_source",
                "The current local video source could not be determined. "
                "Delete the camera and create it again.",
            )
        )

    try:
        path, source_type = validate_local_video_source(body.path)
    except LocalVideoError as err:
        return local_video_error_response(err)

    current_type = current["source_type"]
    if source_type != current_type:
        return JSONResponse(
            status_code=409,
            content={
                "success": False,
                "error": "source_type_mismatch",
                "message": (
                    "A local video camera can only be replaced by a source of "
                    "the same type. Delete the camera and create it again to "
                    "change the source type."
                ),
            },
        )

    if os.path.realpath(path) == os.path.realpath(current["source_path"]):
        return {
            "success": True,
            "applied": False,
            "source_type": source_type,
            "source_path": str(path),
            "playlist": str(playlist),
            "restart_required": False,
            "message": "The camera already uses this source.",
        }

    ffmpeg = request.app.frigate_config.ffmpeg
    go2rtc_streams = get_go2rtc_streams(request.app.frigate_config)
    update_go2rtc_stream = (
        camera not in go2rtc_streams
        or is_managed_local_video_go2rtc_stream(
            camera, camera_config, go2rtc_streams[camera]
        )
    )
    backup = loop_dir.with_name(f".{loop_dir.name}.backup")
    try:
        if backup.exists() or backup.is_symlink():
            shutil.rmtree(backup, ignore_errors=True)
        os.replace(loop_dir, backup)
    except OSError:
        logger.exception("Failed to preserve the previous local video loop")
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "source_prepare_failed",
                "message": "The previous source could not be preserved.",
            },
        )

    try:
        new_playlist, video = _probe_replacement_source(
            ffmpeg, camera, path, source_type
        )
        detect_width, detect_height = calculate_detect_dimensions(
            int(video.get("width") or 0), int(video.get("height") or 0)
        )
        detect_data = camera_config.detect.model_dump(mode="json", exclude_none=True)
        detect_data.update(
            {
                "width": detect_width,
                "height": detect_height,
                "fps": DEFAULT_DETECT_FPS,
            }
        )
        config_data: dict[str, Any] = {
            "cameras": {
                camera: {
                    "detect": detect_data,
                    "ffmpeg": {
                        "inputs": _updated_local_video_inputs(
                            camera_config, camera, new_playlist
                        )
                    },
                }
            }
        }
        if update_go2rtc_stream:
            config_data["go2rtc"] = {
                "streams": {camera: build_local_video_go2rtc_source(new_playlist)}
            }
        body_config = AppConfigSetBody(
            config_data=config_data,
            requires_restart=1,
            update_topic=f"config/cameras/{camera}/detect",
        )
        response = apply_config_set(request, body_config)
    except (LocalVideoError, local_video_directory.LocalVideoDirectoryError) as err:
        _restore_local_video_loop(loop_dir, backup)
        return local_video_error_response(err)
    except Exception:
        logger.exception("Failed to save replacement local video source")
        _restore_local_video_loop(loop_dir, backup)
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "config_write_failed",
                "message": "The camera configuration could not be saved.",
            },
        )

    if response.status_code != 200:
        _restore_local_video_loop(loop_dir, backup)
        return response

    if backup.exists() or backup.is_symlink():
        shutil.rmtree(backup, ignore_errors=True)

    logger.info(
        "Replaced local video source for camera %s with %s source",
        camera,
        source_type,
    )
    return {
        "success": True,
        "applied": True,
        "source_type": source_type,
        "source_path": str(path),
        "playlist": str(new_playlist),
        "go2rtc_stream_reused": not update_go2rtc_stream,
        "restart_required": True,
        "message": "Camera source updated. Restart myVision to apply all changes.",
    }


@router.get(
    "/local_videos",
    dependencies=[
        Depends(allow_any_authenticated()),
        Depends(require_role(["admin"])),
    ],
    summary="List local video files and folders",
    description=(
        "List supported video files and first-level subdirectories in the "
        "Frigate media root so an admin can add one as a camera."
    ),
)
def local_videos() -> dict:
    root = get_media_root()

    return {
        "success": True,
        "media_root": str(root),
        "supported_extensions": sorted(LOCAL_VIDEO_EXTENSIONS),
        "videos": list_local_videos(),
        "directories": list_local_directories(),
    }
