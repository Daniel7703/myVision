"""Reusable, validated writes to the Frigate YAML configuration.

`PUT /config/set` and the local video camera creator both need the same
locking, validation, rollback, runtime swap, and update-topic behavior. Keep
that path here so a new endpoint cannot accidentally write a config that the
running process never sees.
"""

import logging
import os
import shutil
import traceback
import urllib
from datetime import UTC, datetime
from typing import Any

import ruamel.yaml
from fastapi import Request
from fastapi.responses import JSONResponse
from filelock import FileLock, Timeout
from pydantic import ValidationError

from myVision.api.config_util import (
    publish_camera_section_updates,
    swap_runtime_config,
)
from myVision.api.defs.request.app_body import AppConfigSetBody
from myVision.config import FrigateConfig
from myVision.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateTopic,
)
from myVision.const import REDACTED_CREDENTIAL_SENTINEL
from myVision.util.builtin import (
    ConfigUpdateError,
    clean_camera_user_pass,
    flatten_config_data,
    is_masked_camera_path,
    process_config_query_string,
    split_config_key_path,
    update_yaml_file_bulk,
)
from myVision.util.env import candidate_env_vars, substitute_frigate_vars
from myVision.util.live_streams import generated_transcode_streams
from myVision.util.services import (
    Go2rtcStreamIssue,
    find_restricted_go2rtc_exec_changes,
    find_restricted_go2rtc_stream_changes,
)

logger = logging.getLogger(__name__)


def _go2rtc_config(raw_config: str) -> tuple[dict[str, Any], Any]:
    """Load the go2rtc section and environment_vars with the same loader Frigate
    and go2rtc startup use.

    Raises ruamel.yaml.YAMLError when the config cannot be parsed.
    """
    loaded = ruamel.yaml.YAML().load(raw_config)
    if not isinstance(loaded, dict):
        return {}, None

    go2rtc = loaded.get("go2rtc")
    return go2rtc if isinstance(go2rtc, dict) else {}, loaded.get("environment_vars")


def _restricted_go2rtc_response(
    old_raw_config: str, new_raw_config: str
) -> JSONResponse | None:
    """Reject config changes that add restricted go2rtc sources or options."""
    try:
        new_go2rtc, new_env_vars = _go2rtc_config(new_raw_config)
    except ruamel.yaml.YAMLError:
        logger.warning("Rejected config change that could not be parsed")
        return JSONResponse(
            content={"success": False, "message": "Unable to parse config"},
            status_code=400,
        )

    try:
        old_go2rtc, _ = _go2rtc_config(old_raw_config)
    except ruamel.yaml.YAMLError:
        # with no readable saved config, every source is treated as new
        old_go2rtc = {}

    issues = find_restricted_go2rtc_stream_changes(
        old_go2rtc.get("streams"), new_go2rtc.get("streams"), new_env_vars
    )
    exec_keys = find_restricted_go2rtc_exec_changes(old_go2rtc, new_go2rtc)
    if not issues and not exec_keys:
        return None

    messages = []
    if exec_keys:
        messages.append(f"Restricted go2rtc option: {', '.join(exec_keys)}")
    for issue, label in (
        (Go2rtcStreamIssue.restricted, "Restricted go2rtc stream source in"),
        (Go2rtcStreamIssue.unknown_variable, "Unknown variable in go2rtc stream"),
        (
            Go2rtcStreamIssue.invalid_placeholder,
            "Invalid variable placeholder in go2rtc stream",
        ),
        (Go2rtcStreamIssue.invalid_name, "Invalid go2rtc stream name"),
    ):
        names = [name for name, found in issues.items() if found == issue]
        if names:
            messages.append(f"{label}: {', '.join(names)}")

    logger.warning("Rejected config change: %s", "; ".join(messages))
    return JSONResponse(
        content={"success": False, "message": "; ".join(messages)},
        status_code=400,
    )


def _restore_masked_camera_paths(
    config_data: dict, saved: dict, shown_env_vars: dict[str, str]
) -> str | None:
    """Substitute incoming masked camera paths with the saved ones."""
    cameras = config_data.get("cameras")
    if not isinstance(cameras, dict):
        return None

    saved_cameras = saved.get("cameras")
    if not isinstance(saved_cameras, dict):
        saved_cameras = {}

    for camera_name, camera_data in cameras.items():
        if not isinstance(camera_data, dict):
            continue
        inputs = camera_data.get("ffmpeg", {}).get("inputs")
        if not isinstance(inputs, list):
            continue

        saved_camera = saved_cameras.get(camera_name)
        saved_ffmpeg = (
            saved_camera.get("ffmpeg") if isinstance(saved_camera, dict) else None
        )
        saved_inputs = [
            inp
            for inp in (
                saved_ffmpeg.get("inputs") if isinstance(saved_ffmpeg, dict) else None
            )
            or []
            if isinstance(inp, dict) and isinstance(inp.get("path"), str)
        ]

        for index, input_obj in enumerate(inputs):
            if not isinstance(input_obj, dict):
                continue
            path = input_obj.get("path")
            if not isinstance(path, str) or not is_masked_camera_path(path):
                continue
            with candidate_env_vars(shown_env_vars):
                candidates = [
                    inp
                    for inp in saved_inputs
                    if clean_camera_user_pass(_resolve_frigate_vars(inp["path"]))
                    == path
                ]
            if len({inp["path"] for inp in candidates}) > 1:
                candidates = [
                    inp
                    for inp in candidates
                    if inp.get("roles") == input_obj.get("roles")
                ]
            real_paths = {inp["path"] for inp in candidates}
            if len(real_paths) != 1:
                return (
                    f"Input {index} of camera {camera_name} has masked credentials "
                    "that could not be matched; resend it with real credentials"
                )
            input_obj["path"] = real_paths.pop()

    return None


def _resolve_frigate_vars(value: str) -> str:
    """Resolve {FRIGATE_*} placeholders the way /config shows them."""
    try:
        return substitute_frigate_vars(value)
    except ValueError:
        return value


def _saved_config_from_memory(config: FrigateConfig) -> dict[str, Any]:
    """Shape the in-memory camera inputs like the saved YAML."""
    return {
        "cameras": {
            name: {
                "ffmpeg": {
                    "inputs": [
                        {"path": inp.path, "roles": [role.value for role in inp.roles]}
                        for inp in camera.ffmpeg.inputs
                    ]
                }
            }
            for name, camera in config.cameras.items()
        },
    }


def _config_data_to_updates(
    config_data: dict, saved: dict[str, Any], running: FrigateConfig
) -> tuple[dict[str, Any], str | None]:
    """Flatten a /config/set payload after restoring masked credentials."""
    error = _restore_masked_camera_paths(config_data, saved, running.environment_vars)
    if error:
        return {}, error

    updates = flatten_config_data(config_data)
    # Convert None values to empty strings for deletion (e.g., when deleting masks)
    updates = {k: ("" if v is None else v) for k, v in updates.items()}
    # Drop sentinel-valued fields so untouched credential placeholders don't
    # clobber the saved YAML value.
    updates = {k: v for k, v in updates.items() if v != REDACTED_CREDENTIAL_SENTINEL}

    error = _find_masked_update(updates)
    if error:
        return {}, error

    return updates, None


def _holds_masked_value(value: Any) -> bool:
    if isinstance(value, str):
        return REDACTED_CREDENTIAL_SENTINEL in value or is_masked_camera_path(value)
    if isinstance(value, dict):
        return any(_holds_masked_value(v) for v in value.values())
    if isinstance(value, list):
        return any(_holds_masked_value(v) for v in value)
    return False


def _find_masked_update(updates: dict[str, Any]) -> str | None:
    """Return an error naming the first update that still holds a masked value."""
    for key, value in updates.items():
        if _holds_masked_value(value):
            return (
                f"{key} contains masked or saved credentials; "
                "resend it with real values"
            )
    return None


def _config_path_exists(data: Any, key_path: str) -> bool:
    """Return whether a dotted config path is present in parsed yaml."""
    for key in split_config_key_path(key_path):
        if not isinstance(data, dict) or key not in data:
            return False

        data = data[key]

    return True


_BACKUP_KEEP = 5


def _backup_config_file(config_file: str) -> str:
    """Copy the config beside itself and keep only the newest backups.

    Raises:
        OSError: The copy failed and no update may be written.

    Returns:
        The path of the new backup.
    """
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    backup_path = f"{config_file}.bak.{stamp}"
    shutil.copy2(config_file, backup_path)

    directory = os.path.dirname(config_file) or "."
    prefix = os.path.basename(config_file) + ".bak."
    backups = sorted(
        os.path.join(directory, name)
        for name in os.listdir(directory)
        if name.startswith(prefix)
    )

    for stale in backups[:-_BACKUP_KEEP]:
        try:
            os.remove(stale)
        except OSError:
            logger.warning("Failed to remove old config backup %s", stale)

    return backup_path


def apply_config_set(
    request: Request,
    body: AppConfigSetBody,
    *,
    backup: bool = False,
    backup_out: list[str] | None = None,
) -> JSONResponse:
    """Apply a validated config update with rollback and runtime synchronization.

    This is the shared implementation behind `PUT /config/set` and the local
    video camera creation endpoint.

    Args:
        request: The request the update was made with.
        body: The update to apply.
        backup: Copy the config file before writing it. Internal callers that
            apply a reviewed patch use this.
        backup_out: Optional list that receives the backup path on success.
    """
    # Resolve through the app module so existing test patches on
    # myVision.api.app.find_config_file continue to cover this shared path.
    from myVision.api import app as app_module

    config_file = app_module.find_config_file()

    if body.skip_save:
        from myVision.api.app import _config_set_in_memory

        return _config_set_in_memory(request, body)

    lock = FileLock(f"{config_file}.lock", timeout=5)

    try:
        with lock:
            with open(config_file) as f:
                old_raw_config = f.read()

            try:
                updates = {}

                # process query string parameters (takes precedence over body.config_data)
                parsed_url = urllib.parse.urlparse(str(request.url))
                query_string = urllib.parse.parse_qs(
                    parsed_url.query, keep_blank_values=True
                )

                # Filter out empty keys but keep blank values for non-empty keys
                query_string = {k: v for k, v in query_string.items() if k}

                error = None

                if query_string:
                    updates = process_config_query_string(query_string)
                    error = _find_masked_update(updates)
                elif body.config_data:
                    try:
                        saved_config = ruamel.yaml.YAML(typ="safe").load(old_raw_config)
                    except ruamel.yaml.YAMLError:
                        saved_config = None
                    updates, error = _config_data_to_updates(
                        body.config_data,
                        saved_config if isinstance(saved_config, dict) else {},
                        request.app.frigate_config,
                    )

                if error:
                    return JSONResponse(
                        content={"success": False, "message": error},
                        status_code=400,
                    )

                if not updates:
                    return JSONResponse(
                        content={
                            "success": False,
                            "message": "No configuration data provided",
                        },
                        status_code=400,
                    )

                # delete replaced paths first so their maps are rewritten in
                # the order sent; update_yaml would otherwise keep old order
                if body.replace_paths:
                    old_yaml = ruamel.yaml.YAML(typ="safe").load(old_raw_config) or {}
                    updates = {
                        **{
                            path: ""
                            for path in body.replace_paths
                            if _config_path_exists(old_yaml, path)
                        },
                        **updates,
                    }

                # apply all updates in a single operation
                backup_path: str | None = None
                if backup:
                    try:
                        backup_path = _backup_config_file(config_file)
                    except OSError:
                        logger.exception(
                            "Failed to back up config before update; nothing written"
                        )
                        return JSONResponse(
                            content={
                                "success": False,
                                "message": (
                                    "Unable to back up the config; "
                                    "no changes were written."
                                ),
                            },
                            status_code=500,
                        )

                update_yaml_file_bulk(config_file, updates)

                # validate the updated config
                with open(config_file) as f:
                    new_raw_config = f.read()

                try:
                    config = FrigateConfig.parse(new_raw_config)
                except ValidationError as e:
                    with open(config_file, "w") as f:
                        f.write(old_raw_config)
                        f.close()
                    logger.error(
                        "Config Validation Error:\n\n%s", traceback.format_exc()
                    )
                    error_messages = []
                    for err in e.errors():
                        msg = err.get("msg", "")
                        # Strip pydantic "Value error, " prefix for cleaner display
                        if msg.startswith("Value error, "):
                            msg = msg[len("Value error, ") :]
                        error_messages.append(msg)
                    message = (
                        "; ".join(error_messages)
                        if error_messages
                        else "Check logs for error message."
                    )
                    return JSONResponse(
                        content={
                            "success": False,
                            "message": f"Error saving config: {message}",
                        },
                        status_code=400,
                    )
                except Exception:
                    with open(config_file, "w") as f:
                        f.write(old_raw_config)
                        f.close()
                    logger.error("\nConfig Error:\n\n%s", traceback.format_exc())
                    return JSONResponse(
                        content={
                            "success": False,
                            "message": "Error parsing config. Check logs for error message.",
                        },
                        status_code=400,
                    )
                restricted_response = _restricted_go2rtc_response(
                    old_raw_config, new_raw_config
                )
                if restricted_response is not None:
                    with open(config_file, "w") as f:
                        f.write(old_raw_config)
                    return restricted_response
            except ConfigUpdateError as e:
                logger.error("Error updating config at %s: %s", e.key_path, e.reason)
                return JSONResponse(
                    content={
                        "success": False,
                        "message": (
                            f"Error updating config at {e.key_path}: {e.reason}"
                        ),
                    },
                    status_code=400,
                )
            except Exception as e:
                logger.error("Error updating config: %s", e)
                return JSONResponse(
                    content={"success": False, "message": "Error updating config"},
                    status_code=500,
                )

            # drop runtime overrides for any fields the user just rewrote in
            # yaml so a stale override doesn't silently win after restart
            if request.app.dispatcher is not None:
                request.app.dispatcher.clear_runtime_state_for_yaml_keys(updates.keys())

            go2rtc_synced = True

            if body.requires_restart == 0 or body.update_topic:
                old_config: FrigateConfig = request.app.frigate_config
                swap_runtime_config(request.app, config)
                go2rtc_synced = app_module.sync_transcode_streams(
                    generated_transcode_streams(old_config),
                    generated_transcode_streams(config),
                )

                if body.update_topic:
                    if body.update_topic.startswith("config/cameras/"):
                        _, _, camera, field = body.update_topic.split("/")

                        if camera == "*":
                            # Wildcard: fan out update to all cameras
                            enum_value = CameraConfigUpdateEnum[field]
                            for camera_name in config.cameras:
                                settings = config.get_nested_object(
                                    f"config/cameras/{camera_name}/{field}"
                                )
                                request.app.config_publisher.publish_update(
                                    CameraConfigUpdateTopic(enum_value, camera_name),
                                    settings,
                                )
                        else:
                            if field == "add":
                                settings = config.cameras[camera]
                            elif field == "remove":
                                settings = old_config.cameras[camera]
                            else:
                                settings = config.get_nested_object(body.update_topic)

                            request.app.config_publisher.publish_update(
                                CameraConfigUpdateTopic(
                                    CameraConfigUpdateEnum[field], camera
                                ),
                                settings,
                            )
                    else:
                        # Generic handling for global config updates
                        settings = config.get_nested_object(body.update_topic)

                        # Publish None for removal, actual config for add/update
                        request.app.config_publisher.publisher.publish(
                            body.update_topic, settings
                        )

                        # a config/cameras/* topic publishes camera copies, a
                        # global topic the global object. FrigateConfig.parse
                        # folds some global sections down into every camera,
                        # and workers read both objects, so any such section
                        # needs its camera copies sent alongside the global
                        # publish above.
                        if body.update_topic == "config/birdseye":
                            publish_camera_section_updates(
                                request.app, config, CameraConfigUpdateEnum.birdseye
                            )
                        elif body.update_topic == "config/lpr":
                            publish_camera_section_updates(
                                request.app, config, CameraConfigUpdateEnum.lpr
                            )

            mcp_restart = any(
                key in updates
                for key in ("chat.harness.mcp_host", "chat.harness.mcp_port")
            )
            response: dict[str, Any] = {
                "success": True,
                "message": (
                    "Config successfully updated"
                    if body.requires_restart == 0
                    else "Config successfully updated, restart to apply"
                ),
                "go2rtc_synced": go2rtc_synced,
                "restart_required": mcp_restart,
            }
            if mcp_restart:
                response["restart_message"] = (
                    "Restart myVision to apply the MCP host or port change."
                )

            if backup_path is not None and backup_out is not None:
                backup_out.append(backup_path)

            return JSONResponse(content=response, status_code=200)
    except Timeout:
        return JSONResponse(
            content={
                "success": False,
                "message": "Another process is currently updating the config. Please try again in a few seconds.",
            },
            status_code=503,
        )
