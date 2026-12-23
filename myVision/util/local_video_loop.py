"""Utilities for generating and migrating local video loop playlists."""

import json
import math
import os
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from myVision.const import CONFIG_DIR

LOCAL_VIDEO_LOOP_INPUT_ARGS = "-f concat -safe 0 -re"
LOCAL_VIDEO_GAP_SECONDS = 5
LOCAL_VIDEO_LOOP_TARGET_SECONDS = 7 * 24 * 60 * 60
LOCAL_VIDEO_LOOP_MAX_REPETITIONS = 100_000
LOCAL_VIDEO_LOOP_MIGRATION_REPETITIONS = 5_000
LOCAL_VIDEO_SOURCE_NAME = "source.json"
LOCAL_VIDEO_SOURCE_VERSION = 1
LOCAL_VIDEO_SOURCE_TYPES = ("file", "directory")

_STREAM_LOOP_PATTERN = re.compile(
    r"(?:^|\s)-stream_loop(?:\s+(?:\"[^\"]*\"|'[^']*'|\S+))?(?=\s|$)"
)


def default_loop_root() -> Path:
    """Return the default directory that stores managed loop playlists."""
    return Path(CONFIG_DIR) / ".local_video_loop"


def calculate_loop_repetitions(source_duration: float | None) -> int:
    """Return how many source and gap cycles cover the target duration."""
    try:
        duration = float(source_duration)
    except (TypeError, ValueError):
        return LOCAL_VIDEO_LOOP_MIGRATION_REPETITIONS

    if not math.isfinite(duration) or duration <= 0:
        return LOCAL_VIDEO_LOOP_MIGRATION_REPETITIONS

    cycle = duration + LOCAL_VIDEO_GAP_SECONDS
    repetitions = math.ceil(LOCAL_VIDEO_LOOP_TARGET_SECONDS / cycle)
    return max(1, min(repetitions, LOCAL_VIDEO_LOOP_MAX_REPETITIONS))


def calculate_sequence_repetitions(
    file_durations: Iterable[float | None],
) -> int:
    """Return how many file-plus-gap cycles cover the target duration.

    Every file is followed by a gap, so the cycle duration is the sum of the
    file durations plus the gap duration for every file.
    """
    try:
        durations = list(file_durations)
    except TypeError:
        return LOCAL_VIDEO_LOOP_MIGRATION_REPETITIONS

    if not durations:
        return LOCAL_VIDEO_LOOP_MIGRATION_REPETITIONS

    total = 0.0

    for value in durations:
        try:
            duration = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return LOCAL_VIDEO_LOOP_MIGRATION_REPETITIONS

        if not math.isfinite(duration) or duration <= 0:
            return LOCAL_VIDEO_LOOP_MIGRATION_REPETITIONS

        total += duration

    cycle = total + len(durations) * LOCAL_VIDEO_GAP_SECONDS
    repetitions = math.ceil(LOCAL_VIDEO_LOOP_TARGET_SECONDS / cycle)
    return max(1, min(repetitions, LOCAL_VIDEO_LOOP_MAX_REPETITIONS))


def quote_concat_path(value: str) -> str:
    """Quote a path for an ffconcat playlist."""
    if "\n" in value or "\r" in value:
        raise ValueError("concat paths cannot contain line breaks")

    return "'" + value.replace("'", "'\\''") + "'"


def write_loop_playlist(
    destination: Path,
    source_path: Path,
    gap_path: Path,
    repetitions: int,
) -> None:
    """Write a playlist that repeats the source and gap entries."""
    if repetitions < 1:
        raise ValueError("repetitions must be at least one")

    source = quote_concat_path(str(source_path))
    gap = quote_concat_path(str(gap_path))

    with destination.open("w", encoding="utf-8") as playlist:
        playlist.write("ffconcat version 1.0\n")
        for _ in range(repetitions):
            playlist.write(f"file {source}\n")
            playlist.write(f"file {gap}\n")


def write_sequence_playlist(
    destination: Path,
    file_paths: Iterable[Path],
    gap_path: Path,
    repetitions: int,
) -> None:
    """Write a playlist with every file followed by the gap, repeated.

    The playlist follows the directory playback order. A gap follows the last
    file too, so looping back to the first file also starts with a pause.
    """
    paths = list(file_paths)

    if not paths:
        raise ValueError("file_paths must contain at least one entry")

    if repetitions < 1:
        raise ValueError("repetitions must be at least one")

    files = [quote_concat_path(str(path)) for path in paths]
    gap = quote_concat_path(str(gap_path))

    with destination.open("w", encoding="utf-8") as playlist:
        playlist.write("ffconcat version 1.0\n")
        for _ in range(repetitions):
            for entry in files:
                playlist.write(f"file {entry}\n")
                playlist.write(f"file {gap}\n")


def expand_standard_playlist(playlist_path: Path, repetitions: int) -> bool:
    """Atomically repeat a standard two-entry managed playlist.

    Returns True when the playlist was rewritten, and False when it is not the
    standard generated format or cannot be written.
    """
    if repetitions < 1:
        return False

    try:
        lines = [
            line.strip()
            for line in playlist_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except OSError:
        return False

    if len(lines) != 3 or lines[0] != "ffconcat version 1.0":
        return False

    file_lines = lines[1:]
    if len(file_lines) != 2 or not all(line.startswith("file ") for line in file_lines):
        return False

    temp_path = playlist_path.with_name(f"{playlist_path.name}.tmp")
    try:
        with temp_path.open("w", encoding="utf-8") as playlist:
            playlist.write("ffconcat version 1.0\n")
            for _ in range(repetitions):
                for line in file_lines:
                    playlist.write(f"{line}\n")

        os.replace(temp_path, playlist_path)
    except OSError:
        temp_path.unlink(missing_ok=True)
        return False

    return True


def is_managed_loop_path(path: str | Path, loop_root: Path | None = None) -> bool:
    """Return whether a path is a managed loop playlist."""
    return managed_loop_camera(path, loop_root) is not None


def managed_loop_camera(path: str | Path, loop_root: Path | None = None) -> str | None:
    """Return the camera name for a managed loop playlist, if it is one."""
    root = loop_root if loop_root is not None else default_loop_root()

    try:
        candidate = Path(path).resolve(strict=False)
        resolved_root = Path(root).resolve(strict=False)
    except (OSError, RuntimeError):
        return None

    if candidate.name != "loop.ffconcat":
        return None

    if candidate.parent == resolved_root:
        return None

    if candidate.parent.parent != resolved_root:
        return None

    return candidate.parent.name


def write_source_metadata(directory: Path, source_path: Path, source_type: str) -> Path:
    """Write the original local video source metadata into a loop directory.

    The metadata is written atomically so a directory replaced or deleted by
    the loop generation flow never exposes a partially written file.
    """
    if source_type not in LOCAL_VIDEO_SOURCE_TYPES:
        raise ValueError("source_type must be file or directory")

    destination = directory / LOCAL_VIDEO_SOURCE_NAME
    payload = {
        "version": LOCAL_VIDEO_SOURCE_VERSION,
        "source_path": str(source_path),
        "source_type": source_type,
        "created_at": datetime.now(UTC).isoformat(),
    }
    temp_path = destination.with_name(f".{destination.name}.tmp")

    try:
        with temp_path.open("w", encoding="utf-8") as metadata_file:
            json.dump(payload, metadata_file, indent=2, sort_keys=True)
            metadata_file.write("\n")
            metadata_file.flush()
            os.fsync(metadata_file.fileno())
        os.replace(temp_path, destination)
    except OSError:
        temp_path.unlink(missing_ok=True)
        raise

    return destination


def read_source_metadata(directory: Path) -> dict | None:
    """Read valid local video source metadata, or return None."""
    try:
        with (directory / LOCAL_VIDEO_SOURCE_NAME).open(encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError):
        return None

    if not isinstance(data, dict):
        return None

    version = data.get("version", LOCAL_VIDEO_SOURCE_VERSION)
    if isinstance(version, bool) or version != LOCAL_VIDEO_SOURCE_VERSION:
        return None

    source_path = data.get("source_path")
    if (
        not isinstance(source_path, str)
        or not source_path
        or not os.path.isabs(source_path)
    ):
        return None

    source_type = data.get("source_type")
    if source_type not in LOCAL_VIDEO_SOURCE_TYPES:
        return None

    created_at = data.get("created_at")

    return {
        "source_path": source_path,
        "source_type": source_type,
        "created_at": created_at if isinstance(created_at, str) else None,
    }


def _unquote_concat_path(value: str) -> str:
    """Remove ffconcat single quoting from a file entry."""
    if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("'\\''", "'")

    return value


def infer_source_from_playlist(playlist_path: Path) -> dict | None:
    """Infer a single-file source path from a legacy managed playlist.

    Only playlists that reference one unique non-gap file are treated as
    single-file sources. Directory playlists reference multiple intermediates,
    and guessing one of them would misreport the original source folder.
    """
    try:
        lines = playlist_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None

    if not lines or lines[0].strip() != "ffconcat version 1.0":
        return None

    entries: list[Path] = []

    for line in lines[1:]:
        stripped = line.strip()
        if not stripped.startswith("file "):
            continue

        raw_path = _unquote_concat_path(stripped[5:].strip())
        if not raw_path:
            continue

        try:
            entry_path = Path(raw_path)
            if not entry_path.is_absolute():
                entry_path = playlist_path.parent / entry_path
            entry = entry_path.resolve(strict=False)
        except (OSError, RuntimeError):
            continue

        if entry.parent == playlist_path.parent and entry.name.startswith("gap."):
            continue

        if entry.parent.name == "media" and entry.parent.parent == playlist_path.parent:
            return None

        entries.append(entry)

    unique = list(dict.fromkeys(entries))
    if len(unique) != 1:
        return None

    return {
        "source_path": str(unique[0]),
        "source_type": "file",
        "created_at": None,
    }


def has_stream_loop_arg(input_args: str) -> bool:
    """Return whether ffmpeg input args still configure stream looping."""
    return "-stream_loop" in input_args.split()


def remove_stream_loop_arg(input_args: str) -> str:
    """Remove -stream_loop and its value from ffmpeg input args."""
    return " ".join(_STREAM_LOOP_PATTERN.sub(" ", input_args).split())
