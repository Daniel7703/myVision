"""Helpers for rewriting loopback camera sources in remote edge desired state."""

from __future__ import annotations

import copy
import ipaddress
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit


def is_loopback_host(hostname: object) -> bool:
    """Return whether a hostname refers to the local machine or unspecified."""
    if not isinstance(hostname, str):
        return False
    normalized = hostname.strip().rstrip(".").lower()
    if not normalized:
        return False
    if normalized == "localhost" or normalized.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(normalized.strip("[]"))
    except ValueError:
        return False
    return bool(address.is_loopback or address.is_unspecified)


def rewrite_loopback_source_url(url: str, target_host: str) -> str:
    """Rewrite a loopback URL host to target_host while preserving URL parts."""
    if not isinstance(url, str) or not url:
        return url
    if not isinstance(target_host, str) or not target_host.strip():
        return url
    host = target_host.strip().strip("[]")
    if not host:
        return url
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        return url
    if hostname is None or not is_loopback_host(hostname):
        return url
    formatted_host = f"[{host}]" if ":" in host else host
    userinfo = ""
    if "@" in parts.netloc:
        userinfo = parts.netloc.rsplit("@", 1)[0] + "@"
    port_suffix = f":{port}" if port is not None else ""
    netloc = f"{userinfo}{formatted_host}{port_suffix}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def control_plane_host(control_plane_url: str) -> str | None:
    """Extract the hostname used to reach the control plane."""
    if not isinstance(control_plane_url, str) or not control_plane_url:
        return None
    try:
        hostname = urlsplit(control_plane_url).hostname
    except ValueError:
        return None
    if not hostname:
        return None
    return hostname.strip("[]") or None


def rewrite_desired_state_sources(
    payload: Mapping[str, Any],
    control_plane_url: str,
) -> dict[str, Any]:
    """Copy desired state and rewrite loopback ffmpeg input paths.

    Remote edge nodes cannot reach loopback streams served by the control
    plane. Loopback source hosts are replaced with the control-plane hostname
    while explicit non-loopback sources are left unchanged.
    """
    transformed: dict[str, Any] = copy.deepcopy(dict(payload))
    target_host = control_plane_host(control_plane_url)
    if target_host is None:
        return transformed
    cameras = transformed.get("cameras")
    if not isinstance(cameras, list):
        return transformed
    for camera in cameras:
        if not isinstance(camera, dict):
            continue
        config = camera.get("config")
        if not isinstance(config, dict):
            continue
        ffmpeg = config.get("ffmpeg")
        if not isinstance(ffmpeg, dict):
            continue
        inputs = ffmpeg.get("inputs")
        if not isinstance(inputs, list):
            continue
        for ffmpeg_input in inputs:
            if not isinstance(ffmpeg_input, dict):
                continue
            path = ffmpeg_input.get("path")
            if isinstance(path, str) and path:
                ffmpeg_input["path"] = rewrite_loopback_source_url(path, target_host)
    return transformed


__all__ = [
    "control_plane_host",
    "is_loopback_host",
    "rewrite_desired_state_sources",
    "rewrite_loopback_source_url",
]
