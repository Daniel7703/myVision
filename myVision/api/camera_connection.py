"""Read-only source and connection details for cameras."""

import json
import logging
import os
import re
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import requests
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from myVision.api.auth import require_role
from myVision.api.config_write import apply_config_set
from myVision.api.defs.request.app_body import (
    AppConfigSetBody,
    CameraConnectionUpdateBody,
)
from myVision.api.defs.tags import Tags
from myVision.brand_camera.config import SharedStreamError, change_brand_binding
from myVision.brand_camera.errors import BrandCameraError
from myVision.brand_camera.registry import get_provider
from myVision.brand_camera.state import BrandCameraBinding, BrandCameraStateStore
from myVision.const import (
    REDACTED_CREDENTIAL_SENTINEL,
    REGEX_CREDENTIAL_QUERY_KEY,
    REGEX_CREDENTIAL_QUERY_PARAM,
    REGEX_URL_USERINFO,
)
from myVision.local_camera.config import (
    DEFAULT_DETECT_FPS,
    DEFAULT_DEVICE_HEIGHT,
    DEFAULT_DEVICE_WIDTH,
    LocalCameraGo2rtcError,
    _capture_fps,
    go2rtc_source,
    restart_go2rtc,
)
from myVision.local_camera.devices import LocalCameraDeviceError, probe_device
from myVision.local_camera.state import LocalCameraStateStore
from myVision.phone_camera.state import PhoneCameraStateStore
from myVision.util.builtin import clean_camera_user_pass, is_masked_camera_path
from myVision.util.local_video_directory import (
    LOCAL_VIDEO_MANIFEST_NAME,
    read_directory_manifest,
)
from myVision.util.local_video_loop import (
    infer_source_from_playlist,
    managed_loop_camera,
    read_source_metadata,
)
from myVision.util.services import ffprobe_stream

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.camera])

GO2RTC_STREAMS_URL = "http://127.0.0.1:1984/api/streams"
_RESTREAM_PATTERN = re.compile(
    r"^rtsps?://(?:127\.0\.0\.1|localhost)(?::8554)?/([^/?#]+)", re.IGNORECASE
)
_DEVICE_PATTERN = re.compile(r"(?:^|\s)-i\s+(/dev/video[0-9]+)(?=\s|$)")
_NETWORK_SCHEMES = ("rtsp://", "rtsps://", "http://", "https://")
_NETWORK_PROTOCOLS = ("rtsp", "rtsps", "http", "https")
_LOCAL_VIDEO_SCHEMES = ("file://",)


def _error(message: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"success": False, "message": message},
    )


def _streams(request: Request) -> dict:
    go2rtc = request.app.frigate_config.go2rtc
    return getattr(go2rtc, "streams", None) or {}


def _local_store(request: Request) -> LocalCameraStateStore:
    store = getattr(request.app.state, "local_camera_state_store", None)
    if store is None:
        store = LocalCameraStateStore()
        request.app.state.local_camera_state_store = store

    return store


def _phone_store(request: Request) -> PhoneCameraStateStore:
    store = getattr(request.app.state, "phone_camera_state_store", None)
    if store is None:
        store = PhoneCameraStateStore()
        request.app.state.phone_camera_state_store = store

    return store


def _brand_store(request: Request) -> BrandCameraStateStore:
    """Return the brand binding store of this app, creating the default once."""
    store = getattr(request.app.state, "brand_camera_state_store", None)
    if store is None:
        store = BrandCameraStateStore()
        request.app.state.brand_camera_state_store = store

    return store


def _brand_detail(
    request: Request, binding: BrandCameraBinding, mask: bool
) -> dict | None:
    """Return the brand binding of one camera, with credentials masked by default.

    Args:
        request: The request the details belong to.
        binding: Stored binding of the camera.
        mask: Whether credential values are replaced by the redaction sentinel.

    Returns:
        The brand block, or None when the bound account is no longer configured.
    """
    accounts = getattr(
        getattr(request.app.frigate_config, "brand_cameras", None), "accounts", {}
    )
    account = (accounts or {}).get(binding.account)

    if account is None:
        return None

    values = account.credential_values()
    provider = get_provider(binding.provider)
    credentials = {
        name: (REDACTED_CREDENTIAL_SENTINEL if mask and value else value)
        for name, value in values.items()
    }

    return {
        "provider": binding.provider,
        "provider_name": provider.display_name if provider else binding.provider,
        "account": binding.account,
        "device_id": binding.device_id,
        "device_name": binding.device_name,
        "stream_name": binding.stream_name,
        "credentials": credentials,
        "last_error": binding.last_error,
        "last_error_code": binding.last_error_code,
        "last_error_at": binding.last_error_at,
    }


def _online_cameras() -> set[str]:
    try:
        response = requests.get(GO2RTC_STREAMS_URL, timeout=1)
    except requests.RequestException:
        return set()

    if response.status_code != 200:
        return set()

    try:
        streams = response.json()
    except ValueError:
        return set()

    if not isinstance(streams, dict):
        return set()

    return {
        name
        for name, stream in streams.items()
        if isinstance(stream, dict) and stream.get("producers")
    }


def _mask_path(path: str, mask: bool) -> str:
    return clean_camera_user_pass(path) if mask else path


def _restream_name(path: str) -> str | None:
    match = _RESTREAM_PATTERN.match(path)
    if not match:
        return None

    return unquote(match.group(1))


def _stream_entries(stream: object) -> list[str]:
    if isinstance(stream, str):
        return [stream]

    if isinstance(stream, list | tuple):
        return [entry for entry in stream if isinstance(entry, str)]

    if isinstance(stream, dict):
        for key in ("url", "source"):
            value = stream.get(key)
            if isinstance(value, str):
                return [value]
            if isinstance(value, list):
                return [entry for entry in value if isinstance(entry, str)]

    return []


def _stream_source_type(stream: object, brand: bool = False) -> str:
    """Return the source type of a go2rtc stream.

    Args:
        stream: Stored go2rtc stream value.
        brand: Whether the stream belongs to a brand camera. A brand stream is
            never reported as a network or custom source, even though its
            resolved source is an address.

    Returns:
        The source type.
    """
    if brand:
        return "brand"

    entries = _stream_entries(stream)
    if not entries:
        return "browser"

    if any(entry.lower().startswith("exec:") for entry in entries):
        return "device"

    if all(entry.lower().startswith(_NETWORK_SCHEMES) for entry in entries):
        return "network"

    return "custom"


def _stream_device(stream: object) -> str | None:
    for entry in _stream_entries(stream):
        match = _DEVICE_PATTERN.search(entry)
        if match:
            return match.group(1)

    return None


def _restream_for_camera(camera_config, streams: dict) -> str | None:
    for camera_input in camera_config.ffmpeg.inputs:
        name = _restream_name(camera_input.path)
        if name is not None and name in streams:
            return name

    return None


def _stream_references(camera: str, stream_name: str, cameras: dict) -> list[str]:
    references = []

    for name, camera_config in cameras.items():
        for camera_input in camera_config.ffmpeg.inputs:
            if _restream_name(camera_input.path) == stream_name:
                references.append(name)
                break

    if camera in references:
        references.remove(camera)
        references.insert(0, camera)

    return sorted(set(references), key=lambda value: (value != camera, value))


def _inputs(camera_config, streams: dict, source_type: str, mask: bool) -> list[dict]:
    result = []

    for camera_input in camera_config.ffmpeg.inputs:
        path = camera_input.path
        restream_name = _restream_name(path)
        restream = restream_name is not None and restream_name in streams
        network_direct = (
            source_type == "network"
            and not restream
            and path.lower().startswith(_NETWORK_SCHEMES)
        )

        result.append(
            {
                "path": _mask_path(path, mask),
                "roles": [
                    role.value if hasattr(role, "value") else str(role)
                    for role in camera_input.roles
                ],
                "restream": restream,
                "restream_name": restream_name if restream else None,
                "editable": network_direct,
            }
        )

    return result


def _local_video_metadata(camera: str, camera_config) -> dict | None:
    source_directory = None
    playlist = None

    for camera_input in camera_config.ffmpeg.inputs:
        if managed_loop_camera(camera_input.path) == camera:
            source_directory = Path(camera_input.path).parent
            playlist = Path(camera_input.path)
            break

    if source_directory is None:
        return None

    metadata = read_source_metadata(source_directory)
    if metadata is not None:
        return metadata

    manifest = read_directory_manifest(source_directory / LOCAL_VIDEO_MANIFEST_NAME)
    if manifest is not None:
        return {
            "source_path": manifest["source_path"],
            "source_type": "directory",
            "created_at": manifest.get("updated_at"),
        }

    if playlist is not None:
        return infer_source_from_playlist(playlist)

    return None


def _direct_network_input(camera_config) -> str | None:
    for camera_input in camera_config.ffmpeg.inputs:
        if camera_input.path.lower().startswith(_NETWORK_SCHEMES):
            return camera_input.path

    return None


def _local_path_type(camera_config) -> str | None:
    for camera_input in camera_config.ffmpeg.inputs:
        path = camera_input.path

        if path.lower().startswith(_NETWORK_SCHEMES):
            continue

        if path.lower().startswith(_LOCAL_VIDEO_SCHEMES):
            path = path[7:]

        if not os.path.isabs(path):
            continue

        try:
            if os.path.isdir(path):
                return "local_video_directory"
            if os.path.isfile(path):
                return "local_video_file"
        except OSError:
            return None

    return None


def _resolve_source(
    camera: str,
    camera_config,
    local_state,
    phone_state,
    metadata: dict | None,
    restream_name: str | None,
    streams: dict,
    brand_binding: BrandCameraBinding | None = None,
) -> tuple[str, str | None, float | None]:
    """Return the source type, upstream and last publish time of one camera.

    The brand binding is read after the managed local and phone states and
    before any inference: a camera a provider resolved is a brand source even
    when its stream holds a plain network address, and it must never fall back
    to the custom source type.
    """
    if local_state is not None:
        return local_state.kind, local_state.device, local_state.last_publish_at

    if phone_state is not None:
        return "phone", None, phone_state.last_publish_at

    if brand_binding is not None:
        return "brand", None, None

    if metadata is not None:
        return (
            "local_video_file"
            if metadata["source_type"] == "file"
            else "local_video_directory",
            metadata["source_path"],
            None,
        )

    if restream_name is not None:
        stream = streams.get(restream_name)
        stream_type = _stream_source_type(stream)

        if stream_type == "device":
            return "device", _stream_device(stream), None

        return (
            stream_type if stream_type == "network" else "custom",
            _stream_entries(stream)[0] if _stream_entries(stream) else None,
            None,
        )

    network_input = _direct_network_input(camera_config)
    if network_input is not None:
        return "network", network_input, None

    path_type = _local_path_type(camera_config)
    if path_type is not None:
        return path_type, camera_config.ffmpeg.inputs[0].path, None

    path = camera_config.ffmpeg.inputs[0].path if camera_config.ffmpeg.inputs else None
    return "custom", path, None


def _capabilities(
    source_type: str, restream_name: str | None, shared: bool = False
) -> dict:
    """Return what the connection dialog may do with one camera.

    Args:
        source_type: Resolved source type of the camera.
        restream_name: go2rtc stream the camera consumes, when it consumes one.
        shared: Whether other cameras consume the same go2rtc stream. A shared
            brand stream cannot be rebound from a single camera dialog.
    """
    editable = source_type in (
        "network",
        "local_video_file",
        "local_video_directory",
        "device",
    )

    return {
        "edit_source": editable,
        "edit_binding": source_type == "brand" and not shared,
        "read_only": not editable and source_type != "brand",
        "credentials": source_type in ("network", "brand"),
        "clear_credential": source_type == "network",
        "manage_pairing": source_type == "phone",
        "manage_publish": source_type == "browser",
        "requires_restart": source_type
        in ("device", "local_video_file", "local_video_directory", "brand")
        or (source_type == "network" and restream_name is not None),
    }


def _has_credentials(source: str) -> bool:
    """Return whether a source URL still contains credentials."""
    try:
        parsed = urlsplit(source)
        if parsed.username is not None or parsed.password is not None:
            return True
        for key, _ in parse_qsl(parsed.query, keep_blank_values=True):
            if re.match(REGEX_CREDENTIAL_QUERY_KEY, f"?{key}="):
                return True
    except ValueError:
        return False

    return False


def _strip_credentials(source: str) -> str:
    """Remove URL userinfo and credential query values from a source."""
    parsed = urlsplit(source)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"

    netloc = host
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"

    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not re.match(REGEX_CREDENTIAL_QUERY_KEY, f"?{key}=")
    ]

    return urlunsplit(
        (
            parsed.scheme,
            netloc,
            parsed.path,
            urlencode(query, doseq=True),
            parsed.fragment,
        )
    )


def _restore_masked_source(source: str, saved: str | None) -> str:
    """Restore masked credentials in a submitted source from the saved value."""
    if not saved or not is_masked_camera_path(source):
        return source

    restored = source
    old_userinfo = re.search(REGEX_URL_USERINFO, saved)
    masked_userinfo = re.search(r"(?i)://\*:\*@", restored)
    if masked_userinfo:
        if old_userinfo:
            restored = re.sub(
                REGEX_URL_USERINFO,
                lambda match: f"://{old_userinfo.group(1)}@{match.group(2)}",
                restored,
                count=1,
            )
        else:
            restored = re.sub(
                REGEX_URL_USERINFO,
                lambda match: f"://{match.group(2)}",
                restored,
                count=1,
            )

    old_query = dict(parse_qsl(urlsplit(saved).query, keep_blank_values=True))

    def restore_query(match: re.Match) -> str:
        if not match.group(0).endswith("*"):
            return match.group(0)

        key = match.group(1).lstrip("?&")[:-1].lower()
        for old_key, old_value in old_query.items():
            if old_key.lower() == key:
                return f"{match.group(1)}{old_value}"

        return match.group(1)

    return re.sub(REGEX_CREDENTIAL_QUERY_PARAM, restore_query, restored)


def _validate_network_source(source: str) -> str | None:
    """Validate a network source URL, returning a readable error or None."""
    if not source:
        return "Enter a source URL"

    if any(character.isspace() for character in source):
        return "The source URL must not contain whitespace"

    try:
        parsed = urlsplit(source)
        parsed.port
    except ValueError:
        return "The source URL is not valid"

    if parsed.scheme.lower() not in _NETWORK_PROTOCOLS:
        return "Use an rtsp, rtsps, http, or https source"

    if not parsed.hostname:
        return "The source URL must include a host"

    return None


def _probe_network_source(request: Request, source: str) -> str | None:
    """Probe a network source, returning a readable failure or None."""
    try:
        probe = ffprobe_stream(request.app.frigate_config.ffmpeg, source)
    except Exception:
        logger.exception("Failed to probe a camera source")
        return "The source could not be probed"

    if probe.returncode == 0:
        return None

    stderr = probe.stderr
    if isinstance(stderr, bytes):
        stderr = stderr.decode(errors="replace")

    detail = clean_camera_user_pass(stderr or "").strip().splitlines()
    return detail[-1][:400] if detail else "The source could not be probed"


def _connection_target(
    camera: str, detail: dict, input_index: int | None
) -> tuple[str, str, str | None] | JSONResponse:
    """Resolve the editable source target, or return an error response."""
    if detail["source_type"] == "brand":
        go2rtc_stream = detail["go2rtc_stream"]
        if go2rtc_stream is None:
            return JSONResponse(
                content={
                    "success": False,
                    "code": "read_only_source",
                    "message": "This brand camera does not have a go2rtc stream",
                },
                status_code=409,
            )

        if go2rtc_stream["shared"]:
            return JSONResponse(
                content={
                    "success": False,
                    "code": "shared_stream",
                    "message": "This go2rtc stream is shared by other cameras",
                    "cameras": go2rtc_stream["cameras"],
                },
                status_code=409,
            )

        # a brand upstream is only ever rebound to another account and device,
        # never edited as an address
        return "brand", go2rtc_stream["name"], None

    if detail["source_type"] == "device":
        go2rtc_stream = detail["go2rtc_stream"]
        if go2rtc_stream is None:
            return JSONResponse(
                content={
                    "success": False,
                    "code": "read_only_source",
                    "message": "This device does not have a go2rtc stream",
                },
                status_code=409,
            )

        if go2rtc_stream["shared"]:
            return JSONResponse(
                content={
                    "success": False,
                    "code": "shared_stream",
                    "message": "This go2rtc stream is shared by other cameras",
                    "cameras": go2rtc_stream["cameras"],
                },
                status_code=409,
            )

        if go2rtc_stream["source_type"] != "device":
            return JSONResponse(
                content={
                    "success": False,
                    "code": "read_only_source",
                    "message": "This go2rtc stream is not a device source",
                },
                status_code=409,
            )

        sources = go2rtc_stream["source"]
        if len(sources) != 1:
            return JSONResponse(
                content={
                    "success": False,
                    "code": "read_only_source",
                    "message": "The device stream does not have a single source",
                },
                status_code=409,
            )

        return "device", go2rtc_stream["name"], sources[0]

    if detail["source_type"] != "network":
        return JSONResponse(
            content={
                "success": False,
                "code": "read_only_source",
                "message": "This camera source is not editable from this dialog",
            },
            status_code=409,
        )

    go2rtc_stream = detail["go2rtc_stream"]
    if go2rtc_stream is not None:
        if go2rtc_stream["shared"]:
            return JSONResponse(
                content={
                    "success": False,
                    "code": "shared_stream",
                    "message": "This go2rtc stream is shared by other cameras",
                    "cameras": go2rtc_stream["cameras"],
                },
                status_code=409,
            )

        if go2rtc_stream["source_type"] != "network":
            return JSONResponse(
                content={
                    "success": False,
                    "code": "read_only_source",
                    "message": "This go2rtc stream is not a network source",
                },
                status_code=409,
            )

        sources = go2rtc_stream["source"]
        return (
            "restream",
            go2rtc_stream["name"],
            sources[0] if len(sources) == 1 else None,
        )

    editable = [
        (index, item) for index, item in enumerate(detail["inputs"]) if item["editable"]
    ]

    if input_index is not None:
        if input_index < 0 or input_index >= len(detail["inputs"]):
            return JSONResponse(
                content={
                    "success": False,
                    "code": "invalid_input",
                    "message": "The selected ffmpeg input does not exist",
                },
                status_code=400,
            )

        item = detail["inputs"][input_index]
        if not item["editable"]:
            return JSONResponse(
                content={
                    "success": False,
                    "code": "invalid_input",
                    "message": "The selected ffmpeg input is not a direct network input",
                },
                status_code=400,
            )

        return "direct", str(input_index), item["path"]

    if len(editable) != 1:
        return JSONResponse(
            content={
                "success": False,
                "code": "invalid_input",
                "message": "Choose which direct network input to update",
            },
            status_code=400,
        )

    index, item = editable[0]
    return "direct", str(index), item["path"]


def _update_device_source(
    request: Request,
    camera: str,
    stream_name: str,
    old_source: str | None,
    device: str,
) -> dict | JSONResponse:
    """Update a managed device camera's stream and detect parameters."""
    store = _local_store(request)
    state = store.get(camera)
    if state is None or state.kind != "device":
        return JSONResponse(
            content={
                "success": False,
                "code": "read_only_source",
                "message": "This camera is not a managed device camera",
            },
            status_code=409,
        )

    if old_source is None:
        return JSONResponse(
            content={
                "success": False,
                "code": "read_only_source",
                "message": "The device stream does not have a restorable source",
            },
            status_code=409,
        )

    owner = store.owned_device(device)
    if owner is not None and owner != camera:
        return JSONResponse(
            content={
                "success": False,
                "code": "device_in_use",
                "message": f"{device} is already used by {owner}",
            },
            status_code=409,
        )

    camera_config = request.app.frigate_config.cameras[camera]
    try:
        probed = probe_device(device, request.app.frigate_config.ffmpeg)
    except LocalCameraDeviceError as error:
        return JSONResponse(
            content={
                "success": False,
                "code": error.code,
                "message": error.message,
            },
            status_code=error.status_code,
        )

    width = probed.width or DEFAULT_DEVICE_WIDTH
    height = probed.height or DEFAULT_DEVICE_HEIGHT
    capture_fps = _capture_fps(probed.fps)
    try:
        new_source = go2rtc_source(
            device, width, height, capture_fps, pixel_format=probed.pixel_format
        )
    except ValueError as error:
        return JSONResponse(
            content={
                "success": False,
                "code": "invalid_source",
                "message": str(error),
            },
            status_code=400,
        )

    if state.device == device and old_source == new_source:
        return _connection_result(request, camera, False, False, [])

    old_detect = camera_config.detect.model_dump(mode="json", exclude_none=True)
    detect_data = dict(old_detect)
    detect_data.update({"width": width, "height": height, "fps": DEFAULT_DETECT_FPS})

    response = apply_config_set(
        request,
        AppConfigSetBody(
            config_data={
                "go2rtc": {"streams": {stream_name: new_source}},
                "cameras": {camera: {"detect": detect_data}},
            },
            requires_restart=0,
            update_topic=f"config/cameras/{camera}/detect",
        ),
    )
    if response.status_code != 200:
        return response

    try:
        store.put(camera, replace(state, device=device))
    except Exception:
        logger.exception("Failed to record the device for camera %s", camera)
        rollback = apply_config_set(
            request,
            AppConfigSetBody(
                config_data={
                    "go2rtc": {"streams": {stream_name: old_source}},
                    "cameras": {camera: {"detect": old_detect}},
                },
                requires_restart=0,
                update_topic=f"config/cameras/{camera}/detect",
            ),
        )
        if rollback.status_code != 200:
            logger.error("Failed to restore the previous device for %s", camera)
        return _error("Unable to update the camera device", 500)

    try:
        restart_go2rtc()
    except LocalCameraGo2rtcError:
        logger.exception("Failed to restart go2rtc for %s", camera)
        store.put(camera, state)
        rollback = apply_config_set(
            request,
            AppConfigSetBody(
                config_data={
                    "go2rtc": {"streams": {stream_name: old_source}},
                    "cameras": {camera: {"detect": old_detect}},
                },
                requires_restart=0,
                update_topic=f"config/cameras/{camera}/detect",
            ),
        )
        if rollback.status_code != 200:
            logger.error("Failed to restore the previous device for %s", camera)

        try:
            restart_go2rtc()
        except LocalCameraGo2rtcError:
            logger.error("Failed to restart go2rtc after rolling back %s", camera)

        return _error("go2rtc could not be restarted; the old device was restored", 503)

    logger.info(
        "Camera device source updated: camera=%s source_type=device fields=go2rtc_source,detect",
        camera,
    )
    result = _connection_result(request, camera, True, True, [])
    result["go2rtc_restarted"] = True
    return result


def _update_brand_binding(
    request: Request, camera: str, body: CameraConnectionUpdateBody
) -> dict | JSONResponse:
    """Rebind a brand camera to another account and device.

    Only the binding is editable: the upstream address the provider resolved is
    never accepted from the client. The new source is re-resolved, written
    through the shared config writer and loaded by a go2rtc restart, and a
    failure keeps the previous binding and configuration.
    """
    if not body.account or not body.device_id:
        return JSONResponse(
            content={
                "success": False,
                "code": "invalid_request",
                "message": "Choose a brand account and a device",
            },
            status_code=400,
        )

    if body.source is not None:
        return JSONResponse(
            content={
                "success": False,
                "code": "read_only_source",
                "message": "A brand camera upstream cannot be edited as an address",
            },
            status_code=409,
        )

    try:
        change_brand_binding(
            request, _brand_store(request), camera, body.account, body.device_id
        )
    except SharedStreamError as error:
        return JSONResponse(
            content={
                "success": False,
                "code": "shared_stream",
                "message": "This go2rtc stream is shared by other cameras",
                "cameras": error.cameras,
            },
            status_code=409,
        )
    except BrandCameraError as error:
        logger.warning(
            "Brand binding change refused: camera=%s source_type=brand code=%s",
            camera,
            error.code,
        )
        return JSONResponse(
            content={
                "success": False,
                "code": error.code,
                "message": error.message,
            },
            status_code=error.status_code,
        )

    logger.info(
        "Camera connection source updated: camera=%s source_type=brand "
        "fields=go2rtc_source,brand_binding target=restream",
        camera,
    )
    result = _connection_result(request, camera, True, True, [])
    result["go2rtc_restarted"] = True
    return result


def _connection_result(
    request: Request,
    camera: str,
    applied: bool,
    restart_required: bool,
    warnings: list[str],
) -> dict:
    return {
        "success": True,
        "applied": applied,
        "restart_required": restart_required,
        "warnings": warnings,
        "camera": _detail(request, camera, mask=True),
    }


def _detail(request: Request, camera: str, mask: bool) -> dict:
    frigate_config = request.app.frigate_config
    camera_config = frigate_config.cameras[camera]
    streams = _streams(request)
    local_state = _local_store(request).get(camera)
    phone_state = _phone_store(request).get(camera)
    brand_binding = _brand_store(request).get(camera)
    metadata = _local_video_metadata(camera, camera_config)
    restream_name = _restream_for_camera(camera_config, streams)

    source_type, upstream, last_publish_at = _resolve_source(
        camera,
        camera_config,
        local_state,
        phone_state,
        metadata,
        restream_name,
        streams,
        brand_binding,
    )

    brand_stream = brand_binding is not None and (
        restream_name == brand_binding.stream_name
    )
    go2rtc_stream = None
    shared = False
    if restream_name is not None:
        stream = streams.get(restream_name)
        references = _stream_references(camera, restream_name, frigate_config.cameras)
        stream_type = _stream_source_type(stream, brand=brand_stream)
        shared = len(references) > 1
        go2rtc_stream = {
            "name": restream_name,
            "source_type": stream_type,
            "source": [_mask_path(entry, mask) for entry in _stream_entries(stream)],
            "shared": shared,
            "cameras": references,
            "editable": len(references) == 1 and stream_type == "network",
        }

    online: bool | None = None
    if restream_name is not None:
        online = restream_name in _online_cameras()

    status = {
        "configured": True,
        "online": online,
        "last_publish_at": last_publish_at or None,
        "never_published": last_publish_at == 0,
        "error": None,
    }

    if source_type == "device" and upstream and not os.path.exists(upstream):
        status["error"] = f"Device {upstream} is not present"

    if phone_state is not None:
        now = time.time()
        status.update(
            {
                "paired": phone_state.pairing_used,
                "pairing_active": bool(
                    phone_state.pairing_code_hash
                    and not phone_state.pairing_used
                    and phone_state.pairing_expires_at > now
                ),
                "pairing_expires_at": phone_state.pairing_expires_at or None,
            }
        )

    return {
        "camera": camera,
        "source_type": source_type,
        "upstream": _mask_path(upstream, mask) if upstream else None,
        "inputs": _inputs(camera_config, streams, source_type, mask),
        "go2rtc_stream": go2rtc_stream,
        "brand": _brand_detail(request, brand_binding, mask)
        if brand_binding is not None
        else None,
        "webui_url": _mask_path(camera_config.webui_url, mask)
        if camera_config.webui_url
        else None,
        "onvif_host": camera_config.onvif.host if camera_config.onvif.host else None,
        "status": status,
        "capabilities": _capabilities(source_type, restream_name, shared),
    }


@router.get(
    "/cameras/{camera}/connection",
    dependencies=[Depends(require_role(["admin"]))],
)
def get_camera_connection(request: Request, camera: str):
    """Return masked connection details for one camera."""
    if camera not in request.app.frigate_config.cameras:
        return _error("Camera not found", 404)

    return _detail(request, camera, mask=True)


@router.get(
    "/cameras/{camera}/connection/raw",
    dependencies=[Depends(require_role(["admin"]))],
)
def get_camera_connection_raw(request: Request, camera: str):
    """Return unmasked connection details for an explicit admin reveal."""
    if camera not in request.app.frigate_config.cameras:
        return _error("Camera not found", 404)

    return Response(
        content=json.dumps(_detail(request, camera, mask=False)),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@router.put(
    "/cameras/{camera}/connection",
    dependencies=[Depends(require_role(["admin"]))],
)
def update_camera_connection(
    request: Request, camera: str, body: CameraConnectionUpdateBody
):
    """Update the upstream source, or the brand binding, for one camera."""
    if camera not in request.app.frigate_config.cameras:
        return _error("Camera not found", 404)

    detail = _detail(request, camera, mask=False)
    target = _connection_target(camera, detail, body.input_index)
    if isinstance(target, JSONResponse):
        return target

    mode, target_id, old_source = target

    if mode == "brand":
        return _update_brand_binding(request, camera, body)

    if not body.source:
        return JSONResponse(
            content={
                "success": False,
                "code": "invalid_source",
                "message": "Enter a source URL",
            },
            status_code=400,
        )

    source = body.source.strip()

    if mode == "device":
        return _update_device_source(request, camera, target_id, old_source, source)

    if body.clear_credential:
        try:
            source = _strip_credentials(source)
        except ValueError:
            return JSONResponse(
                content={
                    "success": False,
                    "code": "invalid_source",
                    "message": "The source URL is not valid",
                },
                status_code=400,
            )
    elif old_source:
        source = _restore_masked_source(source, old_source)
    elif is_masked_camera_path(source):
        return JSONResponse(
            content={
                "success": False,
                "code": "invalid_source",
                "message": "There is no saved credential to restore",
            },
            status_code=400,
        )

    if body.clear_credential and _has_credentials(source):
        return JSONResponse(
            content={
                "success": False,
                "code": "invalid_source",
                "message": "The source still contains credentials",
            },
            status_code=400,
        )

    error = _validate_network_source(source)
    if error is not None:
        return JSONResponse(
            content={
                "success": False,
                "code": "invalid_source",
                "message": error,
            },
            status_code=400,
        )

    if old_source is not None and source == old_source:
        return _connection_result(request, camera, False, False, [])

    warnings: list[str] = []
    probe_error = _probe_network_source(request, source)
    if probe_error is not None:
        if not body.confirm_probe_failure:
            return JSONResponse(
                content={
                    "success": False,
                    "code": "probe_failed",
                    "message": probe_error,
                    "can_confirm": True,
                },
                status_code=400,
            )

        warnings.append(
            "The new source could not be probed. The camera may remain offline."
        )

    if mode == "restream":
        old_value = _streams(request).get(target_id)
        response = apply_config_set(
            request,
            AppConfigSetBody(
                config_data={"go2rtc": {"streams": {target_id: source}}},
                requires_restart=0,
            ),
        )
        if response.status_code != 200:
            return response

        try:
            restart_go2rtc()
        except LocalCameraGo2rtcError:
            logger.exception("Failed to restart go2rtc for %s", camera)
            rollback = apply_config_set(
                request,
                AppConfigSetBody(
                    config_data={"go2rtc": {"streams": {target_id: old_value}}},
                    requires_restart=0,
                ),
            )
            if rollback.status_code != 200:
                logger.error("Failed to restore the previous source for %s", camera)

            try:
                restart_go2rtc()
            except LocalCameraGo2rtcError:
                logger.error("Failed to restart go2rtc after rolling back %s", camera)

            return _error(
                "go2rtc could not be restarted; the old source was restored", 503
            )

        logger.info(
            "Camera connection source updated: camera=%s source_type=network fields=go2rtc_source target=restream",
            camera,
        )
        result = _connection_result(request, camera, True, True, warnings)
        result["go2rtc_restarted"] = True
        return result

    input_index = int(target_id)
    ffmpeg = request.app.frigate_config.cameras[camera].ffmpeg.model_dump(
        mode="json", exclude_none=True
    )
    ffmpeg["inputs"][input_index]["path"] = source
    response = apply_config_set(
        request,
        AppConfigSetBody(
            config_data={"cameras": {camera: {"ffmpeg": ffmpeg}}},
            requires_restart=0,
            update_topic=f"config/cameras/{camera}/ffmpeg",
        ),
    )
    if response.status_code != 200:
        return response

    logger.info(
        "Camera connection source updated: camera=%s source_type=network fields=ffmpeg_input target=ffmpeg",
        camera,
    )
    return _connection_result(request, camera, True, False, warnings)
