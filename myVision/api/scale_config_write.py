"""Locked, validated writes for Site and EdgeNode configuration.

The scale management UI manages persistent YAML configuration separately from
node runtime state. This module keeps those writes atomic, validates the full
configuration before replacing the file, and refreshes the running config so
the next desired-state request reflects the change.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import tempfile
from io import StringIO
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from filelock import FileLock, Timeout
from pydantic import ValidationError
from ruamel.yaml import YAML

from myVision.api.config_util import swap_runtime_config
from myVision.config import EdgeNodeConfig, FrigateConfig, SiteConfig
from myVision.scale.config_state import ConfigState

logger = logging.getLogger(__name__)

CONFIG_LOCK_TIMEOUT = 5.0


class ScaleConfigError(Exception):
    """An error that should be returned as a structured API response."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        field_path: str | None = None,
        field_errors: list[dict[str, str]] | None = None,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.field_path = field_path
        self.field_errors = field_errors
        self.extra = extra or {}
        self.headers = headers or {}

    def to_response(self) -> JSONResponse:
        error: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        if self.field_path:
            error["field_path"] = self.field_path
        if self.field_errors:
            error["field_errors"] = self.field_errors
        error.update(self.extra)
        return JSONResponse(
            status_code=self.status_code,
            content={
                "success": False,
                "message": self.message,
                "error": error,
            },
            headers=self.headers,
        )


def _response_headers(config_state: ConfigState) -> dict[str, str]:
    return {
        "ETag": config_state.etag(role="admin"),
        "X-Config-Version": str(config_state.version),
    }


def _config_state_for_request(request: Request) -> ConfigState:
    config_state = request.app.config_state
    if not isinstance(config_state, ConfigState):
        config_state = ConfigState(request.app.frigate_config)
        request.app.config_state = config_state
    return config_state


def _config_file_path() -> Path:
    from myVision.api import app as app_module

    return Path(app_module.find_config_file())


def _new_yaml() -> YAML:
    yaml = YAML()
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def _load_yaml_data(raw_config: str) -> dict[str, Any]:
    try:
        data = _new_yaml().load(raw_config)
    except Exception as exc:
        raise ScaleConfigError(
            500,
            "config_read_failed",
            "Unable to read the current configuration",
        ) from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ScaleConfigError(
            500,
            "config_read_failed",
            "The current configuration is not a YAML mapping",
        )
    return data


def _dump_yaml_data(data: dict[str, Any]) -> str:
    buffer = StringIO()
    _new_yaml().dump(data, buffer)
    return buffer.getvalue()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp_name, path.stat().st_mode)
        except FileNotFoundError:
            pass
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def _read_current_config(
    config_file: Path,
) -> tuple[str, FrigateConfig, dict[str, Any]]:
    try:
        raw_config = config_file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ScaleConfigError(
            500,
            "config_read_failed",
            "Unable to read the configuration file",
        ) from exc
    data = _load_yaml_data(raw_config)
    try:
        config = FrigateConfig.parse(raw_config)
    except ValidationError as exc:
        errors = _format_validation_errors(exc)
        first = errors[0]
        raise ScaleConfigError(
            400,
            "validation_error",
            _validation_message(first, errors),
            field_path=first["path"] or None,
            field_errors=errors,
        ) from exc
    except Exception as exc:
        raise ScaleConfigError(
            500,
            "config_read_failed",
            "Unable to parse the current configuration",
        ) from exc
    return raw_config, config, data


def _format_validation_errors(
    error: ValidationError, prefix: str = ""
) -> list[dict[str, str]]:
    formatted: list[dict[str, str]] = []
    for item in error.errors():
        location = [
            str(part)
            for part in item.get("loc", ())
            if str(part) not in {"__root__", ""}
        ]
        path_parts = [part for part in (prefix, *location) if part]
        path = ".".join(path_parts)
        message = str(item.get("msg", "Invalid value"))
        if message.startswith("Value error, "):
            message = message[len("Value error, ") :]
        if "retention_days is required" in message and not path.endswith(
            "retention_days"
        ):
            path = (
                f"{prefix}.retention_policy.retention_days"
                if prefix
                else "retention_policy.retention_days"
            )
        placement_site_match = re.match(
            r"^Camera (?:'([^']+)' )?placement requires site", message
        )
        if placement_site_match:
            camera_name = placement_site_match.group(1)
            if camera_name:
                path = f"cameras.{camera_name}.site"
            elif re.match(r"^cameras\.[^.]+$", path):
                path = f"{path}.site"
        placement_ref_match = re.match(
            r"^Camera '([^']+)' placement\.(required_node_id|preferred_node_id) ",
            message,
        )
        if placement_ref_match:
            path = (
                f"cameras.{placement_ref_match.group(1)}"
                f".placement.{placement_ref_match.group(2)}"
            )
        formatted.append({"path": path, "message": message})
    if not formatted:
        formatted.append({"path": prefix, "message": "Invalid configuration"})
    return formatted


def _validation_message(first: dict[str, str], errors: list[dict[str, str]]) -> str:
    path = first.get("path") or "configuration"
    message = first.get("message") or "Invalid value"
    if len(errors) > 1:
        return (
            f"Invalid configuration at {path}: {message} (and {len(errors) - 1} more)"
        )
    return f"Invalid configuration at {path}: {message}"


def _validate_identifier(value: str, field_name: str, label: str) -> str:
    if (
        not value
        or value.strip() != value
        or any(char.isspace() for char in value)
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
    ):
        message = f"Invalid {label} identifier"
        raise ScaleConfigError(
            400,
            "validation_error",
            message,
            field_path=field_name,
            field_errors=[{"path": field_name, "message": message}],
        )
    return value


def _validate_payload(
    payload: Any,
    model_cls: type[SiteConfig] | type[EdgeNodeConfig],
) -> SiteConfig | EdgeNodeConfig:
    if payload is None:
        raise ScaleConfigError(
            400,
            "empty_update",
            "Request body must be a non-empty JSON object",
        )
    if not isinstance(payload, dict):
        raise ScaleConfigError(
            400,
            "validation_error",
            "Request body must be a JSON object",
            field_errors=[],
        )
    if not payload:
        raise ScaleConfigError(
            400,
            "empty_update",
            "No configuration fields were provided",
        )
    try:
        return model_cls.model_validate(payload)
    except ValidationError as exc:
        errors = _format_validation_errors(exc)
        first = errors[0]
        raise ScaleConfigError(
            400,
            "validation_error",
            _validation_message(first, errors),
            field_path=first["path"] or None,
            field_errors=errors,
        ) from exc


def _dump_model(value: Any, *, exclude_none: bool = False) -> dict[str, Any] | None:
    if value is None or not hasattr(value, "model_dump"):
        return None
    return value.model_dump(mode="json", exclude_none=exclude_none)


def _site_config_fields(site: SiteConfig) -> dict[str, Any]:
    return {
        "name": site.name,
        "semantic_search": _dump_model(site.semantic_search),
        "retention_policy": _dump_model(site.retention_policy),
        "capacity_budget": _dump_model(site.capacity_budget, exclude_none=True),
        "capacity_alert_thresholds": _dump_model(
            site.capacity_alert_thresholds, exclude_none=True
        ),
    }


def _edge_node_config_fields(node: EdgeNodeConfig) -> dict[str, Any]:
    return {
        "site": node.site,
        "capabilities": list(node.capabilities),
        "capacity_budget": _dump_model(node.capacity_budget, exclude_none=True),
        "deployment": _dump_model(node.deployment, exclude_none=True),
    }


def edge_node_config_payload(node_id: str, node: EdgeNodeConfig) -> dict[str, Any]:
    """Return the persistent EdgeNode configuration projection."""
    return {
        "node_id": node_id,
        **_edge_node_config_fields(node),
        "configured": True,
    }


def _if_match_matches(if_match: str | None, config_state: ConfigState) -> bool:
    if if_match is None or not if_match.strip():
        return True
    current_etag = config_state.etag(role="admin")
    current_etag_unquoted = current_etag.strip('"')
    current_version = str(config_state.version)
    for token in if_match.split(","):
        candidate = token.strip()
        if not candidate:
            continue
        if candidate == "*":
            return True
        value = candidate
        if value.lower().startswith("w/"):
            value = value[2:].strip()
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            value = value[1:-1]
        if value in {current_etag, current_etag_unquoted, current_version}:
            return True
        match = re.fullmatch(r"cfg-(\d+)", value)
        if match and match.group(1) == current_version:
            return True
    return False


def _raise_version_conflict(config_state: ConfigState) -> None:
    current_etag = config_state.etag(role="admin")
    headers = _response_headers(config_state)
    raise ScaleConfigError(
        409,
        "version_conflict",
        "Configuration has changed since it was loaded",
        field_path="config_version",
        extra={
            "current_version": config_state.version,
            "current_etag": current_etag,
        },
        headers=headers,
    )


def _clear_runtime_override(request: Request, paths: list[str]) -> None:
    dispatcher = getattr(request.app, "dispatcher", None)
    clear = getattr(dispatcher, "clear_runtime_state_for_yaml_keys", None)
    if callable(clear):
        try:
            clear(paths)
        except Exception:
            logger.exception("Failed to clear runtime overrides for scale config")


def _apply_config_change(
    request: Request,
    config_file: Path,
    old_raw: str,
    old_config: FrigateConfig,
    new_raw: str,
    new_config: FrigateConfig,
    changed_paths: list[str],
) -> None:
    try:
        _atomic_write_text(config_file, new_raw)
    except Exception as exc:
        logger.exception("Failed to write scale configuration")
        raise ScaleConfigError(
            500,
            "config_write_failed",
            "Unable to write the configuration file",
        ) from exc

    try:
        _clear_runtime_override(request, changed_paths)
        swap_runtime_config(request.app, new_config)
    except Exception as exc:
        logger.exception("Failed to refresh runtime after scale config write")
        try:
            _atomic_write_text(config_file, old_raw)
        except Exception:
            logger.exception("Failed to restore configuration after runtime error")
        try:
            swap_runtime_config(request.app, old_config)
        except Exception:
            logger.exception("Failed to restore runtime configuration")
        raise ScaleConfigError(
            500,
            "runtime_refresh_failed",
            "Configuration was not applied because runtime refresh failed",
        ) from exc


def _validate_new_config(raw_config: str) -> FrigateConfig:
    try:
        return FrigateConfig.parse(raw_config)
    except ValidationError as exc:
        errors = _format_validation_errors(exc)
        first = errors[0]
        raise ScaleConfigError(
            400,
            "validation_error",
            _validation_message(first, errors),
            field_path=first["path"] or None,
            field_errors=errors,
        ) from exc
    except Exception as exc:
        raise ScaleConfigError(
            400,
            "configuration_invalid",
            "The updated configuration could not be parsed",
        ) from exc


def _success_response(
    config_state: ConfigState,
    content: dict[str, Any],
    *,
    restart_required: bool = False,
) -> JSONResponse:
    payload = {
        "success": True,
        **content,
        "config_version": config_state.version,
        "etag": config_state.etag(role="admin"),
        "restart_required": restart_required,
    }
    return JSONResponse(
        status_code=200,
        content=payload,
        headers=_response_headers(config_state),
    )


def save_site_config(
    request: Request,
    site_id: str,
    payload: Any,
    if_match: str | None = None,
) -> JSONResponse:
    """Create or replace a Site configuration entry."""
    _validate_identifier(site_id, "site_id", "site")
    site = _validate_payload(payload, SiteConfig)
    assert isinstance(site, SiteConfig)
    config_file = _config_file_path()
    try:
        with FileLock(f"{config_file}.lock", timeout=CONFIG_LOCK_TIMEOUT):
            config_state = _config_state_for_request(request)
            if not _if_match_matches(if_match, config_state):
                _raise_version_conflict(config_state)
            old_raw, old_config, data = _read_current_config(config_file)
            sites = data.get("sites")
            if sites is None:
                sites = {}
                data["sites"] = sites
            if not isinstance(sites, dict):
                raise ScaleConfigError(
                    400,
                    "validation_error",
                    "Invalid configuration at sites: expected a mapping",
                    field_path="sites",
                )
            if site_id in sites:
                del sites[site_id]
            sites[site_id] = site.model_dump(mode="json", exclude_none=True)
            new_raw = _dump_yaml_data(data)
            new_config = _validate_new_config(new_raw)
            _apply_config_change(
                request,
                config_file,
                old_raw,
                old_config,
                new_raw,
                new_config,
                [f"sites.{site_id}"],
            )
            return _success_response(
                config_state,
                {
                    "message": f"Site '{site_id}' configuration saved",
                    "site_id": site_id,
                    "configured": True,
                    **_site_config_fields(site),
                },
            )
    except Timeout as exc:
        raise ScaleConfigError(
            503,
            "config_locked",
            "Another process is currently updating the config. Please try again in a few seconds.",
        ) from exc


def save_edge_node_config(
    request: Request,
    node_id: str,
    payload: Any,
    if_match: str | None = None,
) -> JSONResponse:
    """Create or replace an EdgeNode configuration entry."""
    _validate_identifier(node_id, "node_id", "edge node")
    node = _validate_payload(payload, EdgeNodeConfig)
    assert isinstance(node, EdgeNodeConfig)
    config_file = _config_file_path()
    try:
        with FileLock(f"{config_file}.lock", timeout=CONFIG_LOCK_TIMEOUT):
            config_state = _config_state_for_request(request)
            if not _if_match_matches(if_match, config_state):
                _raise_version_conflict(config_state)
            old_raw, old_config, data = _read_current_config(config_file)
            if node.site is not None and node.site not in old_config.sites:
                message = f"Unknown site: {node.site}"
                raise ScaleConfigError(
                    400,
                    "validation_error",
                    message,
                    field_path="site",
                    field_errors=[{"path": "site", "message": message}],
                )
            edge_nodes = data.get("edge_nodes")
            if edge_nodes is None:
                edge_nodes = {}
                data["edge_nodes"] = edge_nodes
            if not isinstance(edge_nodes, dict):
                raise ScaleConfigError(
                    400,
                    "validation_error",
                    "Invalid configuration at edge_nodes: expected a mapping",
                    field_path="edge_nodes",
                )
            existing_node = old_config.edge_nodes.get(node_id)
            if existing_node is not None:
                placement_refs = sorted(
                    camera_id
                    for camera_id, camera in old_config.cameras.items()
                    if camera.placement is not None
                    and node_id
                    in {
                        camera.placement.required_node_id,
                        camera.placement.preferred_node_id,
                    }
                )
                if placement_refs and existing_node.model_dump(
                    mode="json", exclude_none=True
                ) != node.model_dump(mode="json", exclude_none=True):
                    message = (
                        f"Edge node '{node_id}' is still referenced by "
                        f"camera placement: {', '.join(placement_refs)}"
                    )
                    raise ScaleConfigError(
                        409,
                        "reference_conflict",
                        message,
                        field_path="placement",
                        extra={"references": {"cameras": placement_refs}},
                        headers=_response_headers(config_state),
                    )
            if node_id in edge_nodes:
                del edge_nodes[node_id]
            edge_nodes[node_id] = node.model_dump(mode="json", exclude_none=True)
            new_raw = _dump_yaml_data(data)
            new_config = _validate_new_config(new_raw)
            _apply_config_change(
                request,
                config_file,
                old_raw,
                old_config,
                new_raw,
                new_config,
                [f"edge_nodes.{node_id}"],
            )
            return _success_response(
                config_state,
                {
                    "message": f"Edge node '{node_id}' configuration saved",
                    "node_id": node_id,
                    "configured": True,
                    **_edge_node_config_fields(node),
                },
            )
    except Timeout as exc:
        raise ScaleConfigError(
            503,
            "config_locked",
            "Another process is currently updating the config. Please try again in a few seconds.",
        ) from exc


def delete_site_config(
    request: Request,
    site_id: str,
    if_match: str | None = None,
) -> JSONResponse:
    """Delete a Site configuration entry when nothing references it."""
    _validate_identifier(site_id, "site_id", "site")
    config_file = _config_file_path()
    try:
        with FileLock(f"{config_file}.lock", timeout=CONFIG_LOCK_TIMEOUT):
            config_state = _config_state_for_request(request)
            if not _if_match_matches(if_match, config_state):
                _raise_version_conflict(config_state)
            old_raw, old_config, data = _read_current_config(config_file)
            if site_id not in old_config.sites:
                raise ScaleConfigError(
                    404,
                    "not_found",
                    f"Unknown site: {site_id}",
                )
            camera_refs = sorted(
                camera_id
                for camera_id, camera in old_config.cameras.items()
                if getattr(camera, "site", None) == site_id
            )
            node_refs = sorted(
                node_id
                for node_id, node in old_config.edge_nodes.items()
                if node.site == site_id
            )
            if camera_refs or node_refs:
                parts: list[str] = []
                if camera_refs:
                    parts.append(f"cameras: {', '.join(camera_refs)}")
                if node_refs:
                    parts.append(f"edge nodes: {', '.join(node_refs)}")
                message = f"Site '{site_id}' is still referenced by {'; '.join(parts)}"
                raise ScaleConfigError(
                    409,
                    "reference_conflict",
                    message,
                    field_path="site",
                    extra={
                        "references": {
                            "cameras": camera_refs,
                            "edge_nodes": node_refs,
                        }
                    },
                    headers=_response_headers(config_state),
                )
            sites = data.get("sites")
            if isinstance(sites, dict):
                sites.pop(site_id, None)
                if not sites:
                    data.pop("sites", None)
            new_raw = _dump_yaml_data(data)
            new_config = _validate_new_config(new_raw)
            _apply_config_change(
                request,
                config_file,
                old_raw,
                old_config,
                new_raw,
                new_config,
                [f"sites.{site_id}"],
            )
            return _success_response(
                config_state,
                {
                    "message": f"Site '{site_id}' configuration deleted",
                    "site_id": site_id,
                    "deleted": True,
                },
            )
    except Timeout as exc:
        raise ScaleConfigError(
            503,
            "config_locked",
            "Another process is currently updating the config. Please try again in a few seconds.",
        ) from exc


def delete_edge_node_config(
    request: Request,
    node_id: str,
    if_match: str | None = None,
) -> JSONResponse:
    """Delete an EdgeNode configuration entry without touching runtime history."""
    _validate_identifier(node_id, "node_id", "edge node")
    config_file = _config_file_path()
    try:
        with FileLock(f"{config_file}.lock", timeout=CONFIG_LOCK_TIMEOUT):
            config_state = _config_state_for_request(request)
            if not _if_match_matches(if_match, config_state):
                _raise_version_conflict(config_state)
            old_raw, old_config, data = _read_current_config(config_file)
            if node_id not in old_config.edge_nodes:
                raise ScaleConfigError(
                    404,
                    "not_found",
                    f"Unknown edge node configuration: {node_id}",
                )
            placement_refs = sorted(
                camera_id
                for camera_id, camera in old_config.cameras.items()
                if camera.placement is not None
                and node_id
                in {
                    camera.placement.required_node_id,
                    camera.placement.preferred_node_id,
                }
            )
            if placement_refs:
                message = (
                    f"Edge node '{node_id}' is still referenced by camera "
                    f"placement: {', '.join(placement_refs)}"
                )
                raise ScaleConfigError(
                    409,
                    "reference_conflict",
                    message,
                    field_path="placement",
                    extra={"references": {"cameras": placement_refs}},
                    headers=_response_headers(config_state),
                )
            edge_nodes = data.get("edge_nodes")
            if isinstance(edge_nodes, dict):
                edge_nodes.pop(node_id, None)
                if not edge_nodes:
                    data.pop("edge_nodes", None)
            new_raw = _dump_yaml_data(data)
            new_config = _validate_new_config(new_raw)
            _apply_config_change(
                request,
                config_file,
                old_raw,
                old_config,
                new_raw,
                new_config,
                [f"edge_nodes.{node_id}"],
            )
            return _success_response(
                config_state,
                {
                    "message": f"Edge node '{node_id}' configuration deleted",
                    "node_id": node_id,
                    "deleted": True,
                },
            )
    except Timeout as exc:
        raise ScaleConfigError(
            503,
            "config_locked",
            "Another process is currently updating the config. Please try again in a few seconds.",
        ) from exc


def update_camera_site(
    request: Request,
    camera_id: str,
    payload: Any,
    if_match: str | None = None,
) -> JSONResponse:
    """Assign or clear a camera's Site without changing runtime leases."""
    import time

    from myVision.scale.leases import LeaseClosedError, LeaseState

    _validate_identifier(camera_id, "camera_id", "camera")
    if not isinstance(payload, dict):
        raise ScaleConfigError(
            400,
            "validation_error",
            "Request body must be a JSON object",
            field_path="site",
        )
    if "site" not in payload:
        raise ScaleConfigError(
            400,
            "validation_error",
            "site is required",
            field_path="site",
            field_errors=[{"path": "site", "message": "site is required"}],
        )
    raw_site = payload.get("site")
    if raw_site is not None and not isinstance(raw_site, str):
        raise ScaleConfigError(
            400,
            "validation_error",
            "site must be a string or null",
            field_path="site",
        )
    site = raw_site.strip() if isinstance(raw_site, str) else None
    if raw_site is not None and not site:
        raise ScaleConfigError(
            400,
            "validation_error",
            "site must not be blank",
            field_path="site",
        )
    config_file = _config_file_path()
    try:
        with FileLock(f"{config_file}.lock", timeout=CONFIG_LOCK_TIMEOUT):
            config_state = _config_state_for_request(request)
            if not _if_match_matches(if_match, config_state):
                _raise_version_conflict(config_state)
            old_raw, old_config, data = _read_current_config(config_file)
            camera_config = old_config.cameras.get(camera_id)
            if camera_config is None:
                raise ScaleConfigError(
                    404,
                    "not_found",
                    f"Unknown camera: {camera_id}",
                    field_path="camera_id",
                )
            if site is not None and site not in old_config.sites:
                message = f"Unknown site: {site}"
                raise ScaleConfigError(
                    400,
                    "validation_error",
                    message,
                    field_path=f"cameras.{camera_id}.site",
                    field_errors=[
                        {"path": f"cameras.{camera_id}.site", "message": message}
                    ],
                )
            current_site = getattr(camera_config, "site", None)
            if current_site == site:
                return _success_response(
                    config_state,
                    {
                        "message": f"Camera '{camera_id}' site updated",
                        "camera_id": camera_id,
                        "site": site,
                    },
                )
            timestamp = time.time()
            lease_manager = getattr(request.app, "lease_manager", None)
            try:
                lease = (
                    lease_manager.get_lease(camera_id, now=timestamp)
                    if lease_manager is not None
                    else None
                )
            except LeaseClosedError as exc:
                raise ScaleConfigError(
                    503,
                    "placement_unavailable_service",
                    "Camera lease service is unavailable",
                ) from exc
            if (
                lease is not None
                and lease.state is LeaseState.ACTIVE
                and timestamp < lease.expires_at
            ):
                raise ScaleConfigError(
                    409,
                    "placement_conflict",
                    f"Camera '{camera_id}' has an active placement lease",
                    field_path="site",
                    extra={
                        "camera_id": camera_id,
                        "node_id": lease.node_id,
                        "epoch": lease.epoch,
                    },
                    headers=_response_headers(config_state),
                )
            cameras = data.get("cameras")
            if not isinstance(cameras, dict) or camera_id not in cameras:
                raise ScaleConfigError(
                    404,
                    "not_found",
                    f"Unknown camera: {camera_id}",
                    field_path="camera_id",
                )
            camera_data = cameras[camera_id]
            if not isinstance(camera_data, dict):
                raise ScaleConfigError(
                    400,
                    "validation_error",
                    f"Invalid configuration at cameras.{camera_id}: expected a mapping",
                    field_path=f"cameras.{camera_id}",
                )
            if site is None:
                camera_data.pop("site", None)
            else:
                camera_data["site"] = site
            new_raw = _dump_yaml_data(data)
            new_config = _validate_new_config(new_raw)
            _apply_config_change(
                request,
                config_file,
                old_raw,
                old_config,
                new_raw,
                new_config,
                [f"cameras.{camera_id}.site"],
            )
            return _success_response(
                config_state,
                {
                    "message": f"Camera '{camera_id}' site updated",
                    "camera_id": camera_id,
                    "site": site,
                },
            )
    except Timeout as exc:
        raise ScaleConfigError(
            503,
            "config_locked",
            "Another process is currently updating the config. Please try again in a few seconds.",
        ) from exc


_DEPLOYMENT_SWITCH_MODES = ("all-in-one", "control-plane")


def _deployment_override(request: Request) -> tuple[str | None, str | None]:
    state = getattr(request.app, "state", None)
    override_source = getattr(state, "deployment_mode_override_source", None)
    override_mode = getattr(state, "deployment_mode_override", None)
    if not override_source:
        environment_mode = os.environ.get("FRIGATE_DEPLOYMENT_MODE")
        if environment_mode is not None and environment_mode.strip():
            override_source = "environment"
            override_mode = environment_mode.strip()
    if override_source not in {"cli", "environment"}:
        override_source = None
        override_mode = None
    if override_source is None:
        override_mode = None
    return override_source, override_mode


def _refresh_media_locator_builder(request: Request, config: FrigateConfig) -> None:
    locator = getattr(request.app, "media_locator", None)
    setter = getattr(locator, "set_url_builder", None)
    if not callable(setter):
        return
    from myVision.scale.media_access import build_media_access_adapter

    access_config = config.deployment.media_access
    try:
        adapter = build_media_access_adapter(
            access_config.mode,
            signing_key=access_config.signing_key,
            public_base_url=access_config.public_base_url,
            gateway_url=access_config.gateway_url,
            gateway_token=access_config.gateway_token,
        )
        setter(None if adapter is None else adapter.build_url)
    except Exception:
        logger.exception("Failed to refresh media access adapter after config change")


def ensure_deployment_signing_key(request: Request) -> FrigateConfig:
    """Generate and persist a media signing key for direct-signed deployments."""
    current_config = request.app.frigate_config
    media_access = current_config.deployment.media_access
    if media_access.mode.value != "direct-signed" or media_access.signing_key:
        return current_config

    config_file = _config_file_path()
    try:
        with FileLock(f"{config_file}.lock", timeout=CONFIG_LOCK_TIMEOUT):
            old_raw, old_config, data = _read_current_config(config_file)
            if old_config.deployment.media_access.mode.value != "direct-signed":
                return old_config
            if old_config.deployment.media_access.signing_key:
                return old_config
            deployment = data.get("deployment")
            if deployment is None:
                deployment = {}
                data["deployment"] = deployment
            if not isinstance(deployment, dict):
                raise ScaleConfigError(
                    400,
                    "validation_error",
                    "Invalid configuration at deployment: expected a mapping",
                    field_path="deployment",
                )
            edge_media_access = deployment.get("media_access")
            if edge_media_access is None:
                edge_media_access = {}
                deployment["media_access"] = edge_media_access
            if not isinstance(edge_media_access, dict):
                raise ScaleConfigError(
                    400,
                    "validation_error",
                    "Invalid configuration at deployment.media_access: expected a mapping",
                    field_path="deployment.media_access",
                )
            edge_media_access["signing_key"] = secrets.token_hex(32)
            new_raw = _dump_yaml_data(data)
            new_config = _validate_new_config(new_raw)
            _apply_config_change(
                request,
                config_file,
                old_raw,
                old_config,
                new_raw,
                new_config,
                ["deployment.media_access.signing_key"],
            )
            _refresh_media_locator_builder(request, new_config)
            logger.info(
                "Generated deployment media signing key for direct-signed edge deployments"
            )
            return new_config
    except Timeout as exc:
        raise ScaleConfigError(
            503,
            "config_locked",
            "Another process is currently updating the config. Please try again in a few seconds.",
        ) from exc


def deployment_mode_payload(request: Request) -> dict[str, Any]:
    """Return configured, running, and effective deployment mode metadata."""
    config = request.app.frigate_config
    configured_mode = config.deployment.mode.value
    state = getattr(request.app, "state", None)
    running_mode = getattr(state, "running_deployment_mode", None)
    if not isinstance(running_mode, str) or not running_mode:
        running_mode = configured_mode
    override_source, override_mode = _deployment_override(request)
    effective_mode = override_mode or configured_mode
    return {
        "configured_mode": configured_mode,
        "running_mode": running_mode,
        "effective_mode": effective_mode,
        "override_source": override_source,
        "override_mode": override_mode,
        "available_modes": list(_DEPLOYMENT_SWITCH_MODES),
        "edge_channel_enabled": bool(getattr(state, "edge_channel_enabled", False)),
        "restart_required": effective_mode != running_mode,
    }


def save_deployment_mode(
    request: Request,
    payload: Any,
    if_match: str | None = None,
) -> JSONResponse:
    """Persist the deployment mode selected from the management UI."""
    if not isinstance(payload, dict) or not payload:
        raise ScaleConfigError(
            400,
            "validation_error",
            "Request body must be a JSON object containing mode",
            field_path="mode",
            field_errors=[{"path": "mode", "message": "mode is required"}],
        )
    unexpected = sorted(set(payload) - {"mode"})
    if unexpected:
        message = f"Unsupported deployment mode field: {unexpected[0]}"
        raise ScaleConfigError(
            400,
            "validation_error",
            message,
            field_path=unexpected[0],
            field_errors=[{"path": unexpected[0], "message": message}],
        )
    mode = payload.get("mode")
    if mode not in _DEPLOYMENT_SWITCH_MODES:
        message = "mode must be all-in-one or control-plane"
        raise ScaleConfigError(
            400,
            "validation_error",
            message,
            field_path="mode",
            field_errors=[{"path": "mode", "message": message}],
        )
    config_file = _config_file_path()
    try:
        with FileLock(f"{config_file}.lock", timeout=CONFIG_LOCK_TIMEOUT):
            config_state = _config_state_for_request(request)
            if not _if_match_matches(if_match, config_state):
                _raise_version_conflict(config_state)
            old_raw, old_config, data = _read_current_config(config_file)
            deployment = data.get("deployment")
            if deployment is None:
                deployment = {}
                data["deployment"] = deployment
            if not isinstance(deployment, dict):
                raise ScaleConfigError(
                    400,
                    "validation_error",
                    "Invalid configuration at deployment: expected a mapping",
                    field_path="deployment",
                )
            deployment["mode"] = mode
            new_raw = _dump_yaml_data(data)
            new_config = _validate_new_config(new_raw)
            _apply_config_change(
                request,
                config_file,
                old_raw,
                old_config,
                new_raw,
                new_config,
                ["deployment.mode"],
            )
            mode_state = deployment_mode_payload(request)
            return _success_response(
                config_state,
                {
                    "message": f"Deployment mode saved as {mode}",
                    "mode": mode,
                    **mode_state,
                },
                restart_required=bool(mode_state["restart_required"]),
            )
    except Timeout as exc:
        raise ScaleConfigError(
            503,
            "config_locked",
            "Another process is currently updating the config. Please try again in a few seconds.",
        ) from exc
