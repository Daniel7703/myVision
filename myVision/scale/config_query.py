"""Configuration query contract shared by single-node and cluster adapters."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


class ConfigQueryError(RuntimeError):
    """Raised when a configuration query cannot be served."""


@dataclass(frozen=True)
class ConfigScope:
    """Optional resource scope for a configuration query."""

    site_id: str | None = None
    camera_id: str | None = None


@runtime_checkable
class ConfigQuery(Protocol):
    """Read a deployment configuration view within an optional scope."""

    def query_config(self, scope: ConfigScope = ConfigScope()) -> dict[str, Any]:
        """Return a copy of the configuration visible in ``scope``."""
        ...

    def close(self) -> None:
        """Release adapter resources."""
        ...


class InMemoryConfigQueryAdapter:
    """Reference in-memory configuration query adapter."""

    def __init__(
        self,
        *,
        deployment_mode: str = "all-in-one",
        sites: Mapping[str, Mapping[str, Any]] | None = None,
        edge_nodes: Mapping[str, Mapping[str, Any]] | None = None,
        cameras: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self._deployment_mode = deployment_mode
        self._sites = {
            key: deepcopy(dict(value)) for key, value in (sites or {}).items()
        }
        self._edge_nodes = {
            key: deepcopy(dict(value)) for key, value in (edge_nodes or {}).items()
        }
        self._cameras = {
            key: deepcopy(dict(value)) for key, value in (cameras or {}).items()
        }
        self._closed = False

    def query_config(self, scope: ConfigScope = ConfigScope()) -> dict[str, Any]:
        if self._closed:
            raise ConfigQueryError("configuration query adapter is closed")

        selected_sites = dict(self._sites)
        selected_nodes = dict(self._edge_nodes)
        selected_cameras = dict(self._cameras)

        if scope.camera_id is not None:
            camera_config = self._cameras.get(scope.camera_id)
            if camera_config is None:
                raise ConfigQueryError(f"unknown camera '{scope.camera_id}'")
            camera_site = camera_config.get("site")
            if scope.site_id is not None and camera_site != scope.site_id:
                raise ConfigQueryError(
                    f"camera '{scope.camera_id}' does not belong to site "
                    f"'{scope.site_id}'"
                )
            selected_cameras = {scope.camera_id: camera_config}
            if camera_site is not None:
                if camera_site in self._sites:
                    selected_sites = {camera_site: self._sites[camera_site]}
                else:
                    selected_sites = {}
                selected_nodes = {
                    node_id: node
                    for node_id, node in self._edge_nodes.items()
                    if node.get("site") == camera_site
                }
            else:
                selected_sites = {}
                selected_nodes = {}

        if scope.site_id is not None:
            site_config = self._sites.get(scope.site_id)
            if site_config is None:
                raise ConfigQueryError(f"unknown site '{scope.site_id}'")
            if scope.camera_id is None:
                selected_sites = {scope.site_id: site_config}
                selected_nodes = {
                    node_id: node
                    for node_id, node in self._edge_nodes.items()
                    if node.get("site") == scope.site_id
                }
                selected_cameras = {
                    camera_id: camera
                    for camera_id, camera in self._cameras.items()
                    if camera.get("site") == scope.site_id
                }

        return {
            "deployment": {"mode": self._deployment_mode},
            "sites": deepcopy(selected_sites),
            "edge_nodes": deepcopy(selected_nodes),
            "cameras": deepcopy(selected_cameras),
        }

    def close(self) -> None:
        self._closed = True
