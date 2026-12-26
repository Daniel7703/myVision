"""FFmpeg camera capture and recording adoption for edge agents."""

from __future__ import annotations

import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from myVision.ffmpeg_presets import (
    parse_preset_hardware_acceleration_decode,
    parse_preset_input,
)
from myVision.scale.stream_supervisor import (
    StreamPhase,
    StreamSpec,
    StreamSupervisor,
)
from myVision.util.builtin import (
    escape_special_characters,
    get_ffmpeg_arg_list,
)

logger = logging.getLogger(__name__)

_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"
_SEGMENT_TIME_RE = re.compile(r"(\d{14})")
_MAX_JPEG_BUFFER = 32 * 1024 * 1024
_ACTIVITY_WINDOW_SECONDS = 5.0
_ACTIVITY_TIMESTAMP_LIMIT = 128


class StreamingJpegParser:
    """Extract concatenated JPEG frames from a byte stream."""

    def __init__(self, max_buffer: int = _MAX_JPEG_BUFFER) -> None:
        self._buffer = bytearray()
        self._max_buffer = max_buffer

    def feed(self, chunk: bytes) -> list[bytes]:
        if not chunk:
            return []
        self._buffer.extend(chunk)
        frames: list[bytes] = []
        while True:
            start = self._buffer.find(_JPEG_SOI)
            if start < 0:
                if len(self._buffer) > 1:
                    del self._buffer[:-1]
                break
            if start > 0:
                del self._buffer[:start]
            end = self._buffer.find(_JPEG_EOI, 2)
            if end < 0:
                if len(self._buffer) > self._max_buffer:
                    self._buffer.clear()
                break
            end += 2
            frames.append(bytes(self._buffer[:end]))
            del self._buffer[:end]
        return frames

    def reset(self) -> None:
        self._buffer.clear()


def _ffmpeg_binary(ffmpeg_cfg: Mapping[str, Any]) -> str:
    raw_path = ffmpeg_cfg.get("path")
    if isinstance(raw_path, str) and raw_path and raw_path != "default":
        path = Path(raw_path).expanduser()
        if path.is_dir():
            candidate = path / "ffmpeg"
            if candidate.exists():
                return str(candidate)
            return shutil.which("ffmpeg") or "ffmpeg"
        if path.exists():
            return str(path)
        resolved = shutil.which(raw_path)
        if resolved:
            return resolved
        return raw_path
    return shutil.which("ffmpeg") or "ffmpeg"


def _arg_list(value: Any, *, fps: int | None = None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item)]
    if not isinstance(value, str):
        return []
    if not value.strip():
        return []
    parsed = parse_preset_input(value, fps) if fps is not None else None
    if parsed:
        return [str(item) for item in parsed if str(item)]
    return get_ffmpeg_arg_list(value)


def _first_input(
    camera_config: Mapping[str, Any], role: str
) -> Mapping[str, Any] | None:
    ffmpeg = camera_config.get("ffmpeg") or {}
    inputs = ffmpeg.get("inputs") or []
    for item in inputs:
        if isinstance(item, Mapping) and role in (item.get("roles") or ()):
            return item
    if role == "detect" and inputs and isinstance(inputs[0], Mapping):
        return inputs[0]
    return None


def _input_path(ffmpeg_input: Mapping[str, Any]) -> str:
    path = ffmpeg_input.get("path")
    if not isinstance(path, str) or not path:
        raise ValueError("camera input path is missing")
    return path


def _shared_ffmpeg_args(
    camera_config: Mapping[str, Any],
    ffmpeg_input: Mapping[str, Any],
    *,
    fps: int,
) -> tuple[list[str], list[str], list[str]]:
    ffmpeg = camera_config.get("ffmpeg") or {}
    global_value = ffmpeg_input.get("global_args") or ffmpeg.get("global_args")
    global_args = _arg_list(global_value) or [
        "-hide_banner",
        "-loglevel",
        "warning",
        "-threads",
        "2",
    ]

    input_value = ffmpeg_input.get("input_args") or ffmpeg.get("input_args")
    input_args = _arg_list(input_value, fps=fps)

    hwaccel_value = ffmpeg_input.get("hwaccel_args") or ffmpeg.get("hwaccel_args")
    hwaccel_args: list[str] = []
    if isinstance(hwaccel_value, (list, tuple)):
        hwaccel_args = _arg_list(hwaccel_value)
    elif isinstance(hwaccel_value, str) and hwaccel_value != "auto":
        detect = camera_config.get("detect") or {}
        width = int(detect.get("width") or 0)
        height = int(detect.get("height") or 0)
        preset = parse_preset_hardware_acceleration_decode(
            hwaccel_value, fps, width, height, int(ffmpeg.get("gpu") or 0)
        )
        hwaccel_args = preset or _arg_list(hwaccel_value)
    return global_args, hwaccel_args, input_args


def build_frame_command(
    camera_config: Mapping[str, Any],
    *,
    ffmpeg_path: str | None = None,
) -> list[str]:
    """Build an ffmpeg command that emits MJPEG frames to stdout."""
    detect = camera_config.get("detect") or {}
    fps = int(detect.get("fps") or 5)
    ffmpeg_input = _first_input(camera_config, "detect")
    if ffmpeg_input is None:
        raise ValueError("camera has no detect input")
    global_args, hwaccel_args, input_args = _shared_ffmpeg_args(
        camera_config, ffmpeg_input, fps=fps
    )
    filters = [f"fps={fps}"]
    width = detect.get("width")
    height = detect.get("height")
    if width and height:
        filters.append(
            f"scale={int(width)}:{int(height)}:force_original_aspect_ratio=decrease"
        )
    ffmpeg = camera_config.get("ffmpeg") or {}
    binary = ffmpeg_path or _ffmpeg_binary(ffmpeg)
    return [
        binary,
        *global_args,
        *hwaccel_args,
        *input_args,
        "-i",
        escape_special_characters(_input_path(ffmpeg_input)),
        "-an",
        "-vf",
        ",".join(filters),
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-q:v",
        "3",
        "pipe:1",
    ]


def build_record_command(
    camera_config: Mapping[str, Any],
    staging_dir: str | Path,
    *,
    segment_seconds: float = 10.0,
    ffmpeg_path: str | None = None,
) -> list[str]:
    """Build an ffmpeg command that writes MP4 segments into staging_dir."""
    ffmpeg_input = _first_input(camera_config, "record")
    if ffmpeg_input is None:
        raise ValueError("camera has no record input")
    detect = camera_config.get("detect") or {}
    fps = int(detect.get("fps") or 5)
    global_args, _hwaccel_args, input_args = _shared_ffmpeg_args(
        camera_config, ffmpeg_input, fps=fps
    )
    ffmpeg = camera_config.get("ffmpeg") or {}
    binary = ffmpeg_path or _ffmpeg_binary(ffmpeg)
    pattern = str(Path(staging_dir) / "segment-%Y%m%d%H%M%S.mp4")
    segment_time = (
        str(int(segment_seconds))
        if float(segment_seconds).is_integer()
        else str(segment_seconds)
    )
    return [
        binary,
        *global_args,
        *input_args,
        "-i",
        escape_special_characters(_input_path(ffmpeg_input)),
        "-map",
        "0:v:0",
        "-c:v",
        "copy",
        "-an",
        "-f",
        "segment",
        "-segment_time",
        segment_time,
        "-segment_format",
        "mp4",
        "-reset_timestamps",
        "1",
        "-strftime",
        "1",
        pattern,
    ]


def derive_segment_times(
    path: str | os.PathLike[str],
    segment_seconds: float,
    *,
    end_time: float | None = None,
) -> tuple[float, float]:
    """Derive approximate recording segment start and end timestamps."""
    file_path = Path(path)
    try:
        mtime = file_path.stat().st_mtime
    except OSError:
        mtime = time.time()
    end = float(end_time if end_time is not None else mtime)
    match = _SEGMENT_TIME_RE.search(file_path.name)
    if match:
        try:
            parsed = time.mktime(time.strptime(match.group(1), "%Y%m%d%H%M%S"))
            if 0 < parsed <= end + 1.0:
                return parsed, max(parsed, end)
            if parsed > end:
                return parsed, parsed + max(float(segment_seconds), 0.1)
        except (OverflowError, ValueError):
            pass
    duration = max(float(segment_seconds), 0.1)
    return max(0.0, end - duration), end


class FfmpegFrameProcess:
    """Capture ffmpeg JPEG stdout frames and forward them to a callback."""

    def __init__(
        self,
        command: Sequence[str],
        on_frame: Callable[[bytes, float], None],
        *,
        stop_timeout: float = 5.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.command = tuple(str(item) for item in command)
        self._on_frame = on_frame
        self._stop_timeout = float(stop_timeout)
        self._clock = clock
        self._process: subprocess.Popen[bytes] | None = None
        self._reader: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self.error: str | None = None

    def start(self) -> None:
        with self._lock:
            if self._process is not None:
                return
            self._stop_event.clear()
            self._process = subprocess.Popen(
                self.command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        self._reader = threading.Thread(
            target=self._read_loop,
            name="edge-ffmpeg-frames",
            daemon=True,
        )
        self._reader.start()

    def _read_loop(self) -> None:
        parser = StreamingJpegParser()
        process = self._process
        if process is None or process.stdout is None:
            return
        try:
            while not self._stop_event.is_set():
                chunk = process.stdout.read(65536)
                if not chunk:
                    break
                for frame in parser.feed(chunk):
                    if self._stop_event.is_set():
                        return
                    try:
                        self._on_frame(frame, self._clock())
                    except Exception as err:
                        self.error = str(err)
                        logger.warning("Edge frame callback failed: %s", err)
        except (OSError, ValueError) as err:
            if not self._stop_event.is_set():
                self.error = str(err)
        finally:
            try:
                process.stdout.close()
            except OSError:
                pass

    def is_alive(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    def stop(self, timeout: float | None = None) -> None:
        with self._lock:
            process = self._process
            self._process = None
        self._stop_event.set()
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(
                        timeout=self._stop_timeout if timeout is None else timeout
                    )
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=self._stop_timeout)
                    except subprocess.TimeoutExpired:
                        pass
            if process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass
        reader = self._reader
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=self._stop_timeout)
        self._reader = None


class FfmpegSegmentProcess:
    """Capture ffmpeg MP4 segments and adopt finalized files."""

    def __init__(
        self,
        command: Sequence[str],
        staging_root: str | os.PathLike[str],
        camera_id: str,
        *,
        on_segment: Callable[[str, str, float, float], None] | None = None,
        segment_seconds: float = 10.0,
        stop_timeout: float = 5.0,
        poll_interval: float = 0.2,
        clock: Callable[[], float] = time.time,
        segment_prefix: str = "%STAGING_DIR%",
    ) -> None:
        self.command = tuple(str(item) for item in command)
        self._staging_root = Path(staging_root)
        self._camera_id = camera_id
        self._on_segment = on_segment
        self._segment_seconds = float(segment_seconds)
        self._stop_timeout = float(stop_timeout)
        self._poll_interval = float(poll_interval)
        self._clock = clock
        self._segment_prefix = segment_prefix
        self._process: subprocess.Popen[bytes] | None = None
        self._watcher: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._staging_dir: Path | None = None
        self._seen: set[str] = set()
        self.error: str | None = None

    def _resolved_command(self, staging_dir: Path) -> list[str]:
        return [
            part.replace(self._segment_prefix, str(staging_dir))
            for part in self.command
        ]

    def start(self) -> None:
        with self._lock:
            if self._process is not None:
                return
            self._stop_event.clear()
            self._staging_root.mkdir(parents=True, exist_ok=True)
            staging_dir = self._staging_root / uuid.uuid4().hex
            staging_dir.mkdir(parents=True, exist_ok=True)
            self._staging_dir = staging_dir
            self.error = None
            self._process = subprocess.Popen(
                self._resolved_command(staging_dir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        self._watcher = threading.Thread(
            target=self._watch_loop,
            name="edge-ffmpeg-segments",
            daemon=True,
        )
        self._watcher.start()

    def _list_files(self) -> list[Path]:
        staging_dir = self._staging_dir
        if staging_dir is None or not staging_dir.exists():
            return []
        files = [
            item
            for item in staging_dir.iterdir()
            if item.is_file()
            and item.suffix == ".mp4"
            and not item.name.endswith(".part")
            and item.stat().st_size > 0
        ]
        files.sort(key=lambda item: (item.name, item.stat().st_mtime))
        return files

    def _adopt(self, path: Path, *, end_time: float | None = None) -> None:
        key = str(path)
        if key in self._seen:
            return
        self._seen.add(key)
        if not path.exists() or path.stat().st_size <= 0:
            return
        start_time, end = derive_segment_times(
            path,
            self._segment_seconds,
            end_time=end_time if end_time is not None else path.stat().st_mtime,
        )
        if self._on_segment is not None:
            try:
                self._on_segment(self._camera_id, str(path), start_time, end)
            except Exception as err:
                self.error = str(err)
                logger.warning("Edge segment adoption failed for %s: %s", path, err)

    def _scan(self, *, alive: bool, final: bool = False) -> None:
        files = self._list_files()
        if not files:
            return
        adopt = files if final or not alive else files[:-1]
        for path in adopt:
            self._adopt(
                path,
                end_time=self._clock() if final else None,
            )

    def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            process = self._process
            alive = process is not None and process.poll() is None
            self._scan(alive=alive)
            if not alive:
                self._scan(alive=False, final=True)
                return
            self._stop_event.wait(self._poll_interval)

    def is_alive(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    def stop(self, timeout: float | None = None) -> None:
        with self._lock:
            process = self._process
            self._process = None
        self._stop_event.set()
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(
                        timeout=self._stop_timeout if timeout is None else timeout
                    )
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=self._stop_timeout)
                    except subprocess.TimeoutExpired:
                        pass
        watcher = self._watcher
        if watcher is not None and watcher is not threading.current_thread():
            watcher.join(timeout=self._stop_timeout)
        # Ensure the final segment is adopted after ffmpeg exits.
        self._scan(alive=False, final=True)
        self._watcher = None
        staging_dir = self._staging_dir
        if staging_dir is not None and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


class EdgeCaptureManager:
    """Own edge ffmpeg streams and forward frames/segments to callbacks."""

    def __init__(
        self,
        node_id: str,
        root_dir: str | os.PathLike[str],
        *,
        on_frame: Callable[[str, bytes, float], None],
        on_segment: Callable[[str, str, float, float], None],
        segment_seconds: float = 10.0,
        max_frame_queue: int = 64,
        frame_workers: int = 1,
        ffmpeg_path: str | None = None,
        poll_interval: float = 0.2,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.node_id = node_id
        self.root_dir = Path(root_dir).expanduser().resolve()
        self.staging_root = self.root_dir / "capture_staging"
        self._on_frame = on_frame
        self._on_segment = on_segment
        self._segment_seconds = float(segment_seconds)
        self._ffmpeg_path = ffmpeg_path
        self._poll_interval = float(poll_interval)
        self._clock = clock
        self._frame_queue: queue.Queue[tuple[str, bytes, float] | None] = queue.Queue(
            maxsize=max(1, int(max_frame_queue))
        )
        self._frame_workers = max(1, int(frame_workers))
        self._workers: list[threading.Thread] = []
        self._camera_configs: dict[str, dict[str, Any]] = {}
        self._camera_streams: dict[str, list[str]] = {}
        self._camera_errors: dict[str, str] = {}
        self._stats_lock = threading.Lock()
        self._stats: dict[str, int] = {
            "frames_received": 0,
            "frames_enqueued": 0,
            "frames_dropped": 0,
            "frames_processed": 0,
            "frame_errors": 0,
            "segments_received": 0,
            "segment_errors": 0,
        }
        self._camera_activity: dict[str, dict[str, Any]] = {}
        self._stopped = True
        self._started = False
        self._supervisor = StreamSupervisor(
            node_id,
            _EdgeCaptureFactory(
                staging_root=self.staging_root,
                on_frame=self._enqueue_frame,
                on_segment=self._handle_segment,
                segment_seconds=self._segment_seconds,
                poll_interval=self._poll_interval,
                clock=self._clock,
            ),
        )

    def _increment(self, key: str, amount: int = 1) -> None:
        with self._stats_lock:
            self._stats[key] = self._stats.get(key, 0) + amount

    def _camera_activity_entry(self, camera_id: str) -> dict[str, Any]:
        entry = self._camera_activity.get(camera_id)
        if entry is None:
            entry = {
                "frames_received": 0,
                "frames_processed": 0,
                "frames_dropped": 0,
                "frame_errors": 0,
                "last_frame_at": None,
                "timestamps": deque(maxlen=_ACTIVITY_TIMESTAMP_LIMIT),
            }
            self._camera_activity[camera_id] = entry
        return entry

    def _record_camera_frame(self, camera_id: str, timestamp: float) -> None:
        with self._stats_lock:
            self._stats["frames_received"] += 1
            entry = self._camera_activity_entry(camera_id)
            entry["frames_received"] += 1
            entry["last_frame_at"] = float(timestamp)
            entry["timestamps"].append(float(timestamp))

    def _enqueue_frame(self, camera_id: str, data: bytes, timestamp: float) -> None:
        self._record_camera_frame(camera_id, timestamp)
        try:
            self._frame_queue.put_nowait((camera_id, data, timestamp))
        except queue.Full:
            self._increment("frames_dropped")
            with self._stats_lock:
                self._camera_activity_entry(camera_id)["frames_dropped"] += 1
            return
        self._increment("frames_enqueued")

    def _frame_worker(self) -> None:
        while True:
            item = self._frame_queue.get()
            if item is None:
                self._frame_queue.task_done()
                return
            camera_id, data, timestamp = item
            try:
                self._on_frame(camera_id, data, timestamp)
            except Exception as err:
                self._increment("frame_errors")
                with self._stats_lock:
                    self._camera_activity_entry(camera_id)["frame_errors"] += 1
                logger.warning(
                    "Edge frame processing failed for %s: %s", camera_id, err
                )
            else:
                self._increment("frames_processed")
                with self._stats_lock:
                    self._camera_activity_entry(camera_id)["frames_processed"] += 1
            finally:
                self._frame_queue.task_done()

    def _handle_segment(
        self, camera_id: str, path: str, start_time: float, end_time: float
    ) -> None:
        self._increment("segments_received")
        try:
            self._on_segment(camera_id, path, start_time, end_time)
        except Exception:
            self._increment("segment_errors")
            raise

    def _build_stream_specs(
        self, camera_id: str, camera_config: Mapping[str, Any]
    ) -> list[StreamSpec]:
        specs: list[StreamSpec] = []
        detect = camera_config.get("detect") or {}
        if detect.get("enabled", True):
            command = build_frame_command(camera_config, ffmpeg_path=self._ffmpeg_path)
            specs.append(
                StreamSpec(
                    stream_id=f"{camera_id}:frames",
                    camera_id=camera_id,
                    source="frames",
                    roles=("frames",),
                    command=tuple(command),
                )
            )
        record = camera_config.get("record") or {}
        if record.get("enabled", False):
            staging_marker = "%STAGING_DIR%"
            command = build_record_command(
                camera_config,
                staging_marker,
                segment_seconds=self._segment_seconds,
                ffmpeg_path=self._ffmpeg_path,
            )
            specs.append(
                StreamSpec(
                    stream_id=f"{camera_id}:recording",
                    camera_id=camera_id,
                    source="recording",
                    roles=("recording",),
                    command=tuple(command),
                )
            )
        return specs

    def add_camera(self, camera_id: str, camera_config: Mapping[str, Any]) -> None:
        normalized = dict(camera_config) if isinstance(camera_config, Mapping) else {}
        self._remove_streams(camera_id)
        self._camera_configs[camera_id] = normalized
        with self._stats_lock:
            self._camera_activity_entry(camera_id)
        try:
            specs = self._build_stream_specs(camera_id, normalized)
        except Exception as err:
            self._camera_errors[camera_id] = str(err)
            logger.warning("Unable to configure capture for %s: %s", camera_id, err)
            return
        self._camera_errors.pop(camera_id, None)
        stream_ids: list[str] = []
        for spec in specs:
            try:
                self._supervisor.add_stream(spec)
                stream_ids.append(spec.stream_id)
            except Exception as err:
                self._camera_errors[camera_id] = str(err)
                logger.warning(
                    "Unable to add capture stream for %s: %s", camera_id, err
                )
        self._camera_streams[camera_id] = stream_ids

    def update_camera(self, camera_id: str, camera_config: Mapping[str, Any]) -> None:
        self.add_camera(camera_id, camera_config)

    def _remove_streams(self, camera_id: str) -> None:
        for stream_id in self._camera_streams.pop(camera_id, []):
            try:
                self._supervisor.remove_stream(stream_id)
            except Exception as err:
                logger.warning("Unable to remove capture stream %s: %s", stream_id, err)

    def remove_camera(self, camera_id: str) -> None:
        self._remove_streams(camera_id)
        self._camera_configs.pop(camera_id, None)
        self._camera_errors.pop(camera_id, None)
        with self._stats_lock:
            self._camera_activity.pop(camera_id, None)

    def start(self) -> None:
        if self._started and not self._stopped:
            return
        self._stopped = False
        self._started = True
        for index in range(self._frame_workers):
            thread = threading.Thread(
                target=self._frame_worker,
                name=f"edge-capture-frames-{index}",
                daemon=True,
            )
            thread.start()
            self._workers.append(thread)
        self._supervisor.start()

    def stop(self) -> None:
        if not self._started:
            return
        try:
            self._supervisor.stop()
        finally:
            self._stopped = True
            for _ in range(self._frame_workers):
                try:
                    self._frame_queue.put(None, timeout=1.0)
                except queue.Full:
                    break
            for thread in self._workers:
                thread.join(timeout=2.0)
            self._workers.clear()
            self._started = False

    def close(self) -> None:
        self.stop()
        for camera_id in list(self._camera_streams):
            self.remove_camera(camera_id)
        self._frame_queue = queue.Queue(maxsize=self._frame_queue.maxsize)

    def status(self) -> dict[str, Any]:
        statuses = self._supervisor.statuses()
        now = float(self._clock())
        with self._stats_lock:
            stats = dict(self._stats)
            camera_activity = {
                camera_id: {
                    "frames_received": entry["frames_received"],
                    "frames_processed": entry["frames_processed"],
                    "frames_dropped": entry["frames_dropped"],
                    "frame_errors": entry["frame_errors"],
                    "last_frame_at": entry["last_frame_at"],
                    "fps": round(
                        sum(
                            1
                            for timestamp in entry["timestamps"]
                            if 0.0 <= now - timestamp <= _ACTIVITY_WINDOW_SECONDS
                        )
                        / _ACTIVITY_WINDOW_SECONDS,
                        2,
                    ),
                }
                for camera_id, entry in self._camera_activity.items()
            }
        cameras: dict[str, Any] = {}
        for camera_id in self._camera_configs:
            stream_ids = self._camera_streams.get(camera_id, [])
            cameras[camera_id] = {
                "streams": {
                    stream_id: _stream_status_dict(statuses.get(stream_id))
                    for stream_id in stream_ids
                    if statuses.get(stream_id) is not None
                },
                "error": self._camera_errors.get(camera_id),
                "stats": camera_activity.get(
                    camera_id,
                    {
                        "frames_received": 0,
                        "frames_processed": 0,
                        "frames_dropped": 0,
                        "frame_errors": 0,
                        "last_frame_at": None,
                        "fps": 0.0,
                    },
                ),
            }
        return {
            "started": self._started and not self._stopped,
            "cameras": cameras,
            "staging_root": str(self.staging_root),
            "stats": stats,
        }


def _stream_status_dict(status: Any) -> dict[str, Any] | None:
    if status is None:
        return None
    return {
        "stream_id": status.stream_id,
        "camera_id": status.camera_id,
        "phase": (
            status.phase.value
            if isinstance(status.phase, StreamPhase)
            else str(status.phase)
        ),
        "generation": status.generation,
        "reconnect_count": status.reconnect_count,
        "consecutive_failures": status.consecutive_failures,
        "last_error": status.last_error,
        "updated_at": status.updated_at,
    }


class _EdgeCaptureFactory:
    """Construct frame or segment capture processes for StreamSupervisor."""

    def __init__(
        self,
        *,
        staging_root: Path,
        on_frame: Callable[[str, bytes, float], None],
        on_segment: Callable[[str, str, float, float], None],
        segment_seconds: float,
        poll_interval: float,
        clock: Callable[[], float],
    ) -> None:
        self._staging_root = staging_root
        self._on_frame = on_frame
        self._on_segment = on_segment
        self._segment_seconds = segment_seconds
        self._poll_interval = poll_interval
        self._clock = clock

    def create(self, spec: StreamSpec) -> Any:
        if "recording" in spec.roles:
            return FfmpegSegmentProcess(
                spec.command,
                self._staging_root,
                spec.camera_id,
                on_segment=self._on_segment,
                segment_seconds=self._segment_seconds,
                poll_interval=self._poll_interval,
                clock=self._clock,
            )
        return FfmpegFrameProcess(
            spec.command,
            lambda data, timestamp: self._on_frame(spec.camera_id, data, timestamp),
            clock=self._clock,
        )


__all__ = [
    "EdgeCaptureManager",
    "FfmpegFrameProcess",
    "FfmpegSegmentProcess",
    "StreamingJpegParser",
    "build_frame_command",
    "build_record_command",
    "derive_segment_times",
]
