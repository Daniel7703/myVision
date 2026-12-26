"""Shared helpers for applying a freshly parsed config to the running app."""

import logging
from typing import Any

from fastapi import FastAPI

from myVision.config import FrigateConfig
from myVision.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateTopic,
)
from myVision.scale.config_query import ConfigScope
from myVision.scale.config_state import ConfigState
from myVision.scale.ws_subscriptions import CONFIG_CHANGE_TOPIC

logger = logging.getLogger(__name__)


def publish_camera_section_updates(
    app: FastAPI, config: FrigateConfig, update_type: CameraConfigUpdateEnum
) -> None:
    """Broadcast every camera's re-resolved value for a global section.

    Global sections are folded into each camera at parse time and the camera
    copies are what workers read, so send them rather than leave a worker to
    guess which cameras were inheriting.
    """
    for camera_name, camera_config in config.cameras.items():
        settings = getattr(camera_config, update_type.name, None)

        if settings is None:
            continue

        app.config_publisher.publish_update(
            CameraConfigUpdateTopic(update_type, camera_name), settings
        )


def swap_runtime_config(app: FastAPI, config: FrigateConfig) -> None:
    """Point every long-lived collaborator at a newly parsed config object.

    Both /api/config/set and camera deletion re-parse yaml into a fresh
    FrigateConfig and must rebind the same set of references, or the API and
    the dispatcher drift onto different objects (the API reports one camera
    state while the dispatcher acts on another). Runtime toggle overrides are
    re-layered last: the swap rebuilt every camera from yaml, so without this a
    camera the user turned off would silently come back on.
    """
    app.frigate_config = config

    if app.replay_manager is not None:
        app.replay_manager.update_config(config)

    if app.config_holder is not None:
        app.config_holder.set(config)

    app.genai_manager.update_config(config)
    genai_review_service = getattr(app, "genai_review_service", None)
    if genai_review_service is not None:
        genai_review_service.update_config(config)

    if app.profile_manager is not None:
        app.profile_manager.update_config(config)

    if app.stats_emitter is not None:
        app.stats_emitter.config = config
        app.stats_emitter.hardware_stats.set_config(config)

    if app.dispatcher is not None:
        app.dispatcher.config = config

        for comm in app.dispatcher.comms:
            comm.config = config

        # workers still hold the live toggle values, so correct only the
        # config object here rather than re-broadcasting every override
        app.dispatcher.reapply_runtime_state_to_config()

    update_config_state(app, config)

    coordinator = getattr(app, "ownership_coordinator", None)
    if coordinator is not None:
        from myVision.scale.ownership import OwnershipCoordinator

        if isinstance(coordinator, OwnershipCoordinator) and not coordinator.closed:
            config_state = getattr(app, "config_state", None)
            coordinator.update_config(
                config,
                config_state if isinstance(config_state, ConfigState) else None,
            )


def _snapshot_camera_site(snapshot: dict[str, Any], camera_id: str) -> str | None:
    cameras = snapshot.get("cameras")
    if not isinstance(cameras, dict):
        return None
    camera = cameras.get(camera_id)
    if not isinstance(camera, dict):
        return None
    site = camera.get("site")
    return site if isinstance(site, str) and site else None


def _snapshot_node_site(snapshot: dict[str, Any], node_id: str) -> str | None:
    nodes = snapshot.get("edge_nodes")
    if not isinstance(nodes, dict):
        return None
    node = nodes.get(node_id)
    if not isinstance(node, dict):
        return None
    site = node.get("site")
    return site if isinstance(site, str) and site else None


def _scope_changes(
    config_state: ConfigState, previous_version: int, scope: ConfigScope
) -> dict[str, Any]:
    changes = config_state.changes_since(previous_version, scope)
    scope_payload: dict[str, Any] = {
        "version": config_state.version,
        "etag": config_state.etag(scope),
        "full_reload": bool(changes.get("full_reload")),
        "changes": changes.get("changes", []),
    }
    if scope.site_id is not None:
        scope_payload["site_id"] = scope.site_id
    if scope.camera_id is not None:
        scope_payload["camera_id"] = scope.camera_id
    return scope_payload


def publish_config_change_notification(
    app: FastAPI, config_state: ConfigState, previous_version: int
) -> None:
    """Publish scoped config change notifications to the shared event bus."""
    event_bus = getattr(app, "event_bus", None)
    if event_bus is None or config_state.version <= previous_version:
        return

    changes_result = config_state.changes_since(previous_version)
    changes = changes_result.get("changes", [])
    snapshot = config_state.snapshot
    touched_cameras: set[str] = set()
    touched_sites: set[str] = set()
    for change in changes:
        path = change.get("path")
        if not isinstance(path, str):
            continue
        parts = path.split(".")
        if len(parts) < 2:
            continue
        section, resource_id = parts[0], parts[1]
        if section == "cameras":
            touched_cameras.add(resource_id)
            site = _snapshot_camera_site(snapshot, resource_id)
            if site is not None:
                touched_sites.add(site)
        elif section == "sites":
            touched_sites.add(resource_id)
        elif section == "edge_nodes":
            site = _snapshot_node_site(snapshot, resource_id)
            if site is not None:
                touched_sites.add(site)

    notifications: list[dict[str, Any]] = []
    sites_with_camera_changes = {
        _snapshot_camera_site(snapshot, camera_id) for camera_id in touched_cameras
    }
    for camera_id in sorted(touched_cameras):
        site = _snapshot_camera_site(snapshot, camera_id)
        notifications.append(
            _scope_changes(
                config_state,
                previous_version,
                ConfigScope(site_id=site, camera_id=camera_id),
            )
        )
    for site_id in sorted(touched_sites):
        if site_id in sites_with_camera_changes:
            continue
        notifications.append(
            _scope_changes(
                config_state,
                previous_version,
                ConfigScope(site_id=site_id),
            )
        )
    if not notifications:
        notifications.append(
            _scope_changes(config_state, previous_version, ConfigScope())
        )

    for payload in notifications:
        key = payload.get("camera_id") or payload.get("site_id")
        try:
            event_bus.publish(
                CONFIG_CHANGE_TOPIC,
                {"payload": payload},
                key=key if isinstance(key, str) else None,
            )
        except Exception:
            logger.exception("Failed to publish config change notification")


def update_config_state(app: FastAPI, config: FrigateConfig) -> bool:
    """Update shared config state and notify subscribers when it changes."""
    config_state = getattr(app, "config_state", None)
    if not isinstance(config_state, ConfigState):
        return False
    previous_version = config_state.version
    changed = config_state.update(config)
    if changed:
        publish_config_change_notification(app, config_state, previous_version)
    return changed
