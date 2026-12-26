"""Lazy materialization of edge-owned media into local control-plane paths."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from myVision.const import CLIPS_DIR, THUMB_DIR
from myVision.scale.media_index import CameraAccessPolicy, SqliteMediaLocator

logger = logging.getLogger(__name__)

_CONTROL_PLANE_SUBJECT = "control-plane"
_DOWNLOAD_TIMEOUT_SECONDS = 30.0
_PATH_LOCKS: dict[str, threading.Lock] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _path_lock(path: Path) -> threading.Lock:
    key = str(path)
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def _safe_component(value: object, fallback: str = "unknown") -> str:
    if not isinstance(value, str) or not value:
        return fallback
    cleaned = Path(value).name
    return cleaned or fallback


def _file_ready(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _signed_media_url(
    media_locator: SqliteMediaLocator, media_id: str, camera_id: str
) -> str | None:
    try:
        decision = media_locator.query_playback(
            media_id,
            _CONTROL_PLANE_SUBJECT,
            CameraAccessPolicy([camera_id]),
            ttl_seconds=300,
        )
    except Exception:
        logger.debug("Unable to authorize edge media %s", media_id)
        return None
    if not decision.authorized or decision.grant is None:
        return None
    url = decision.grant.url
    if not isinstance(url, str) or not url:
        return None
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return url


def _download_to_path(url: str, target: Path) -> bool:
    if _file_ready(target):
        return True
    lock = _path_lock(target)
    with lock:
        if _file_ready(target):
            return True
        temp_name: str | None = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=str(target.parent),
            )
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "myVision-control-plane"},
            )
            with os.fdopen(fd, "wb") as output:
                with urllib.request.urlopen(
                    request, timeout=_DOWNLOAD_TIMEOUT_SECONDS
                ) as response:
                    status = getattr(response, "status", 200)
                    if status >= 400:
                        return False
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
                output.flush()
            if not _file_ready(Path(temp_name)):
                return False
            os.replace(temp_name, target)
            temp_name = None
            return True
        except Exception:
            logger.debug("Failed to materialize edge media file %s", target.name)
            return False
        finally:
            if temp_name is not None:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass


def _recording_id(recording: Any) -> str | None:
    value = getattr(recording, "id", None)
    if isinstance(value, str) and value:
        return value
    path = getattr(recording, "path", None)
    if not isinstance(path, str) or not path:
        return None
    try:
        from myVision.models import Recordings

        row = Recordings.select(Recordings.id).where(Recordings.path == path).first()
    except Exception:
        return None
    if row is None:
        return None
    resolved = getattr(row, "id", None)
    return resolved if isinstance(resolved, str) and resolved else None


def materialize_edge_recording(
    media_locator: SqliteMediaLocator | None, recording: Any
) -> bool:
    """Download an edge recording to its local path if needed."""
    if media_locator is None:
        return False
    raw_path = getattr(recording, "path", None)
    if not isinstance(raw_path, str) or not raw_path:
        return False
    target = Path(raw_path)
    if _file_ready(target):
        return True
    segment_id = _recording_id(recording)
    if segment_id is None:
        return False
    media_id = f"recording:{segment_id}"
    location = media_locator.get(media_id)
    if location is None:
        return False
    if not location.available:
        return False
    url = _signed_media_url(media_locator, media_id, location.camera_id)
    if url is None:
        return False
    return _download_to_path(url, target)


def _event_snapshot_id(event: Any) -> str | None:
    data = getattr(event, "data", None)
    if not isinstance(data, dict):
        return None
    snapshot_id = data.get("snapshot_id")
    if isinstance(snapshot_id, str) and snapshot_id:
        return snapshot_id
    representative = data.get("representative")
    if isinstance(representative, dict):
        snapshot_id = representative.get("snapshot_id")
        if isinstance(snapshot_id, str) and snapshot_id:
            return snapshot_id
    return None


def _snapshot_location(media_locator: SqliteMediaLocator, event: Any):
    snapshot_id = _event_snapshot_id(event)
    if snapshot_id:
        location = media_locator.get(f"snapshot:{snapshot_id}")
        if location is not None:
            return location
    event_id = getattr(event, "id", None)
    if not isinstance(event_id, str) or not event_id:
        return None
    try:
        locations = media_locator.list_locations(event_id=event_id, kind="snapshot")
    except Exception:
        return None
    for location in locations:
        if location.available:
            return location
    return locations[0] if locations else None


def materialize_edge_event_snapshot(
    media_locator: SqliteMediaLocator | None, event: Any
) -> Path | None:
    """Download an edge event snapshot to the local snapshot path."""
    if media_locator is None:
        return None
    camera = _safe_component(getattr(event, "camera", None))
    event_id = _safe_component(getattr(event, "id", None))
    target = Path(CLIPS_DIR) / f"{camera}-{event_id}.jpg"
    if _file_ready(target):
        return target
    location = _snapshot_location(media_locator, event)
    if location is None or not location.available:
        return None
    url = _signed_media_url(media_locator, location.media_id, location.camera_id)
    if url is None:
        return None
    return target if _download_to_path(url, target) else None


def materialize_edge_event_thumbnail(
    media_locator: SqliteMediaLocator | None, event: Any
) -> Path | None:
    """Create a local thumbnail file from an edge event snapshot."""
    if media_locator is None:
        return None
    camera = _safe_component(getattr(event, "camera", None))
    event_id = _safe_component(getattr(event, "id", None))
    target = Path(THUMB_DIR) / camera / f"{event_id}.webp"
    if _file_ready(target):
        return target
    snapshot_path = materialize_edge_event_snapshot(media_locator, event)
    if snapshot_path is None:
        return None
    try:
        import cv2

        image = cv2.imread(str(snapshot_path), cv2.IMREAD_COLOR)
        if image is not None:
            success, encoded = cv2.imencode(
                ".webp",
                image,
                [int(cv2.IMWRITE_WEBP_QUALITY), 60],
            )
            if success and encoded.size > 0:
                lock = _path_lock(target)
                with lock:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    fd, temp_name = tempfile.mkstemp(
                        prefix=f".{target.name}.",
                        suffix=".tmp",
                        dir=str(target.parent),
                    )
                    try:
                        with os.fdopen(fd, "wb") as output:
                            output.write(encoded.tobytes())
                        os.replace(temp_name, target)
                        temp_name = ""
                    finally:
                        if temp_name:
                            try:
                                os.unlink(temp_name)
                            except OSError:
                                pass
                return target
        data = snapshot_path.read_bytes()
        if not data:
            return None
        lock = _path_lock(target)
        with lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=str(target.parent),
            )
            try:
                with os.fdopen(fd, "wb") as output:
                    output.write(data)
                os.replace(temp_name, target)
                temp_name = ""
            finally:
                if temp_name:
                    try:
                        os.unlink(temp_name)
                    except OSError:
                        pass
        return target
    except Exception:
        logger.debug("Failed to create edge thumbnail for %s", event_id)
        return None
