"""Runtime entrypoints for all-in-one, control-plane, and edge-agent modes."""

from __future__ import annotations

import asyncio
import copy
import datetime
import json
import logging
import os
import re
import secrets
import shutil
import socket
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from peewee import SqliteDatabase
from peewee_migrate import Router
from playhouse.sqliteq import SqliteQueueDatabase

from myVision.api.app import get_ownership_coordinator_for_app
from myVision.api.auth import hash_password
from myVision.api.fastapi_app import create_fastapi_app
from myVision.config import FrigateConfig
from myVision.config.holder import ConfigHolder
from myVision.config.scale import DeploymentModeEnum
from myVision.const import CACHE_DIR, CLIPS_DIR, RECORD_DIR
from myVision.debug_replay import DebugReplayManager
from myVision.models import (
    CameraPlacement,
    CapacityBudget,
    ChatArtifact,
    ChatAttachment,
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
    EdgeNode,
    Event,
    EventVector,
    Export,
    FlowCount,
    NodeLease,
    Notice,
    NoticeStats,
    Previews,
    Recordings,
    RecordingsToDelete,
    Regions,
    ReviewSegment,
    Site,
    Timeline,
    TrackedTarget,
    TrackedTargetHit,
    Trigger,
    User,
)
from myVision.notices import install_registry
from myVision.notices.registry import NoticeRegistry
from myVision.scale.config_query import ConfigQueryError
from myVision.scale.config_state import ConfigState
from myVision.scale.desired_state import (
    DesiredStateError,
    DesiredStateManager,
    InvalidDesiredStateError,
    StaleDesiredStateError,
)
from myVision.scale.edge_agent import DetectorCallback, EdgeAgent
from myVision.scale.edge_capabilities import build_edge_registration
from myVision.scale.edge_capture import EdgeCaptureManager
from myVision.scale.edge_commands import EdgeCommandBroker
from myVision.scale.edge_detector import build_edge_detector_pool
from myVision.scale.edge_projection import EdgeIngestProjector
from myVision.scale.edge_protocol import (
    EdgeControlPlaneReceiver,
    InvalidEdgeProtocolError,
)
from myVision.scale.edge_semantic import build_edge_semantic_runtime
from myVision.scale.genai_reviews import ControlPlaneGenAIReviewService
from myVision.scale.ingest import IdempotentBatchIngestor
from myVision.scale.leases import LeaseError
from myVision.scale.media_access import build_media_access_adapter
from myVision.scale.media_index import SqliteMediaLocator
from myVision.scale.node_registry import (
    InvalidNodeRegistrationError,
    NodeCapabilities,
    NodeNotFoundError,
    NodeRegistration,
    NodeRegistry,
)
from myVision.scale.ownership import OwnershipError
from myVision.stats.util import camera_governance_stats
from myVision.util.services import calculate_shm_requirements, get_fs_type
from myVision.version import VERSION

logger = logging.getLogger(__name__)

MAX_STATS_POINTS = 80
EDGE_STATS_GRACE_SECONDS = 60.0

_BOUND_MODELS = [
    CameraPlacement,
    CapacityBudget,
    ChatArtifact,
    ChatAttachment,
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
    EdgeNode,
    Event,
    EventVector,
    Export,
    FlowCount,
    NodeLease,
    Notice,
    NoticeStats,
    Previews,
    Recordings,
    RecordingsToDelete,
    Regions,
    ReviewSegment,
    Site,
    Timeline,
    TrackedTarget,
    TrackedTargetHit,
    User,
    Trigger,
]


def resolve_deployment_mode(
    config: object,
    requested_mode: str | DeploymentModeEnum | None = None,
) -> DeploymentModeEnum:
    """Resolve the deployment mode from CLI, environment, or configuration."""
    value: object = requested_mode
    if value is None:
        environment_mode = os.environ.get("FRIGATE_DEPLOYMENT_MODE")
        if environment_mode is not None and environment_mode.strip():
            value = environment_mode.strip()
    if value is None:
        deployment = getattr(config, "deployment", None)
        value = getattr(deployment, "mode", None)
    if value is None:
        return DeploymentModeEnum.all_in_one
    if isinstance(value, DeploymentModeEnum):
        return value
    try:
        return DeploymentModeEnum(str(value))
    except ValueError as err:
        raise ValueError(f"unsupported deployment mode: {value}") from err


def run_all_in_one(
    config: FrigateConfig,
    manager: Any,
    stop_event: Any,
) -> None:
    """Run the existing single-node runtime without extra services."""
    from myVision.app import FrigateApp

    FrigateApp(config, manager, stop_event).start()


class _ControlPlaneHardwareStats:
    """Minimal hardware stats adapter for the control-plane process."""

    def __init__(self, config: FrigateConfig) -> None:
        self.config = config

    def set_config(self, config: FrigateConfig) -> None:
        self.config = config


class ControlPlaneStatsEmitter:
    """Stats facade so the HTTP API works without worker processes."""

    def __init__(self, config: FrigateConfig) -> None:
        self.config = config
        self.stats_tracking = None
        self.hardware_stats = _ControlPlaneHardwareStats(config)
        self.stats_history: list[dict[str, Any]] = []
        self._started = time.time()
        self.edge_app: Any | None = None
        self._edge_camera_stats_cache: dict[str, tuple[str, float, dict[str, Any]]] = {}

    def get_latest_stats(self) -> dict[str, Any]:
        snapshot = self._snapshot()
        self.stats_history.append(snapshot)
        if len(self.stats_history) > MAX_STATS_POINTS:
            del self.stats_history[:-MAX_STATS_POINTS]
        return snapshot

    def get_stats_history(self, keys: list[str] | None = None) -> list[dict[str, Any]]:
        if not keys:
            return list(self.stats_history)

        top_level_keys: list[str] = []
        nested_keys: dict[str, list[str]] = {}
        for key in keys:
            if "." in key:
                parent_key, child_key = key.split(".", 1)
                nested_keys.setdefault(parent_key, []).append(child_key)
            else:
                top_level_keys.append(key)

        selected_stats: list[dict[str, Any]] = []
        for stats in self.stats_history:
            selected: dict[str, Any] = {}
            for key in top_level_keys:
                selected[key] = stats.get(key)
            for parent_key, child_keys in nested_keys.items():
                parent = stats.get(parent_key)
                if not isinstance(parent, dict):
                    selected[parent_key] = parent
                    continue
                first_value = next(iter(parent.values()), None)
                if isinstance(first_value, dict):
                    selected[parent_key] = {
                        entry_key: {
                            field: value
                            for field in child_keys
                            if (value := entry.get(field)) is not None
                        }
                        for entry_key, entry in parent.items()
                    }
                else:
                    target = selected.setdefault(parent_key, {})
                    for child_key in child_keys:
                        target[child_key] = parent.get(child_key)
            selected_stats.append(selected)
        return selected_stats

    def _cached_edge_camera_stats(
        self, camera_name: str, now: float, owner_node: str | None = None
    ) -> dict[str, Any] | None:
        cached = self._edge_camera_stats_cache.get(camera_name)
        if cached is None:
            return None
        cached_owner, cached_at, cached_stats = cached
        if owner_node is not None and cached_owner != owner_node:
            self._edge_camera_stats_cache.pop(camera_name, None)
            return None
        if now - cached_at > EDGE_STATS_GRACE_SECONDS:
            self._edge_camera_stats_cache.pop(camera_name, None)
            return None
        return dict(cached_stats)

    def _clear_edge_camera_stats_cache(self, camera_name: str) -> None:
        self._edge_camera_stats_cache.pop(camera_name, None)

    def _edge_camera_stats(self, camera_name: str, now: float) -> dict[str, Any] | None:
        app = self.edge_app
        if app is None:
            return self._cached_edge_camera_stats(camera_name, now)
        receiver = getattr(app, "edge_protocol_receiver", None)
        if not isinstance(receiver, EdgeControlPlaneReceiver):
            return self._cached_edge_camera_stats(camera_name, now)
        config_obj = getattr(app, "frigate_config", None)
        if not isinstance(config_obj, FrigateConfig):
            return self._cached_edge_camera_stats(camera_name, now)
        try:
            coordinator = get_ownership_coordinator_for_app(app)
        except Exception:  # noqa: BLE001 - stats must stay available
            logger.debug("Unable to resolve edge ownership for stats", exc_info=True)
            return self._cached_edge_camera_stats(camera_name, now)
        owner_node: str | None = None
        for node_id in config_obj.edge_nodes:
            try:
                if camera_name in coordinator.active_owned_cameras(node_id):
                    owner_node = node_id
                    break
            except (LeaseError, OwnershipError):
                continue
        if owner_node is None:
            return self._cached_edge_camera_stats(camera_name, now)
        latest = receiver.latest_status(owner_node)
        if latest is None:
            return self._cached_edge_camera_stats(camera_name, now, owner_node)
        if now - latest.received_at > 30.0 or latest.received_at - now > 5.0:
            return self._cached_edge_camera_stats(camera_name, now, owner_node)
        summary = latest.summary
        if summary.get("online") is False:
            self._clear_edge_camera_stats_cache(camera_name)
            return None
        capture = summary.get("capture")
        if not isinstance(capture, Mapping):
            self._clear_edge_camera_stats_cache(camera_name)
            return None
        cameras = capture.get("cameras")
        if not isinstance(cameras, Mapping):
            self._clear_edge_camera_stats_cache(camera_name)
            return None
        camera_capture = cameras.get(camera_name)
        if not isinstance(camera_capture, Mapping):
            self._clear_edge_camera_stats_cache(camera_name)
            return None
        camera_stats = camera_capture.get("stats")
        if not isinstance(camera_stats, Mapping):
            self._clear_edge_camera_stats_cache(camera_name)
            return None
        raw_fps = camera_stats.get("fps")
        if isinstance(raw_fps, bool) or not isinstance(raw_fps, (int, float)):
            self._clear_edge_camera_stats_cache(camera_name)
            return None
        fps = float(raw_fps)
        if fps <= 0.0:
            self._clear_edge_camera_stats_cache(camera_name)
            return None
        streams = camera_capture.get("streams")
        if isinstance(streams, Mapping):
            frames_stream = streams.get(f"{camera_name}:frames")
            if isinstance(frames_stream, Mapping):
                phase = frames_stream.get("phase")
                if isinstance(phase, str) and phase != "running":
                    self._clear_edge_camera_stats_cache(camera_name)
                    return None
        reconnect_count = 0
        if isinstance(streams, Mapping):
            for stream in streams.values():
                if isinstance(stream, Mapping):
                    raw_reconnects = stream.get("reconnect_count")
                    if isinstance(raw_reconnects, int) and not isinstance(
                        raw_reconnects, bool
                    ):
                        reconnect_count += max(0, raw_reconnects)
        stats = {
            "camera_fps": fps,
            "process_fps": fps,
            "detection_fps": fps,
            "connection_quality": "good",
            "reconnects_last_hour": reconnect_count,
        }
        self._edge_camera_stats_cache[camera_name] = (owner_node, now, dict(stats))
        return stats

    def _snapshot(self) -> dict[str, Any]:
        now = time.time()
        cameras: dict[str, Any] = {}
        total_camera_fps = 0.0
        total_process_fps = 0.0
        total_detection_fps = 0.0
        for name, camera_config in self.config.cameras.items():
            camera_stats: dict[str, Any] = {
                "camera_fps": 0.0,
                "process_fps": 0.0,
                "skipped_fps": 0.0,
                "skipped_pct": 0.0,
                "dropped_fps": 0.0,
                "dropped_pct": 0.0,
                "detection_fps": 0.0,
                "detection_enabled": camera_config.detect.enabled,
                "pid": None,
                "capture_pid": None,
                "ffmpeg_pid": None,
                "audio_rms": 0.0,
                "audio_dBFS": 0.0,
                "governance": camera_governance_stats(camera_config, None, False),
                "connection_quality": "unusable",
                "expected_fps": camera_config.detect.fps,
                "reconnects_last_hour": 0,
                "stalls_last_hour": 0,
                "ffmpeg_cpu": None,
                "capture_cpu": None,
                "detect_cpu": None,
            }
            edge_stats = self._edge_camera_stats(name, now)
            if edge_stats is not None:
                camera_stats.update(edge_stats)
                if not camera_config.detect.enabled:
                    camera_stats["detection_fps"] = 0.0
            total_camera_fps += float(camera_stats["camera_fps"])
            total_process_fps += float(camera_stats["process_fps"])
            total_detection_fps += float(camera_stats["detection_fps"])
            cameras[name] = camera_stats

        service: dict[str, Any] = {
            "uptime": int(now - self._started),
            "version": VERSION,
            "latest_version": VERSION,
            "storage": {},
            "last_updated": int(time.time()),
            "retention_unmet": False,
        }
        for path in [RECORD_DIR, CLIPS_DIR, CACHE_DIR]:
            try:
                storage_stats = shutil.disk_usage(path)
            except (FileNotFoundError, OSError):
                service["storage"][path] = {}
                continue
            service["storage"][path] = {
                "total": round(storage_stats.total / pow(2, 20), 1),
                "used": round(storage_stats.used / pow(2, 20), 1),
                "free": round(storage_stats.free / pow(2, 20), 1),
                "mount_type": get_fs_type(path),
            }
        service["storage"]["/dev/shm"] = calculate_shm_requirements(self.config)

        return {
            "cameras": cameras,
            "detectors": {},
            "camera_fps": total_camera_fps,
            "process_fps": total_process_fps,
            "skipped_fps": 0.0,
            "dropped_fps": 0.0,
            "detection_fps": total_detection_fps,
            "embeddings": {},
            "service": service,
            "processes": {},
            "cpu_usages": {},
        }


class ControlPlaneConfigPublisher:
    """No-op config publisher for a single-process control plane."""

    def __init__(self) -> None:
        self.publisher = self
        self.published: list[tuple[str, Any]] = []

    def publish(
        self, topic: Any, payload: Any = None, *args: Any, **kwargs: Any
    ) -> None:
        self.published.append((str(topic), payload))

    def publish_update(self, topic: Any, payload: Any = None) -> None:
        self.published.append((str(topic), payload))

    def stop(self) -> None:
        return


class ControlPlaneEventMetadataPublisher:
    """No-op event metadata publisher for a single-process control plane."""

    def __init__(self) -> None:
        self.published: list[tuple[Any, str]] = []

    def publish(self, payload: Any, sub_topic: str = "") -> None:
        self.published.append((payload, sub_topic))

    def stop(self) -> None:
        return


def ensure_control_plane_database(
    config: FrigateConfig,
    database_path: str | os.PathLike[str] | None = None,
    *,
    migrations_dir: str | os.PathLike[str] | None = None,
) -> SqliteQueueDatabase:
    """Migrate and bind the local SQLite database used by a control plane."""
    path = Path(database_path or config.database.path)
    path.parent.mkdir(parents=True, exist_ok=True)
    logging.getLogger("peewee_migrate").handlers.clear()
    migrate_database = SqliteDatabase(str(path))
    try:
        if migrations_dir is not None:
            Router(migrate_database, migrate_dir=str(migrations_dir)).run()
        else:
            Router(migrate_database).run()
    finally:
        migrate_database.close()

    database = SqliteQueueDatabase(
        str(path),
        pragmas={
            "auto_vacuum": "FULL",
            "cache_size": -512000,
            "synchronous": "NORMAL",
        },
        timeout=max(60, 10 * len(config.cameras)),
    )
    database.bind(_BOUND_MODELS)
    return database


def ensure_bootstrap_admin(config: FrigateConfig) -> None:
    """Create the default admin row using the single-node auth rules."""
    if config.auth.enabled:
        if (
            User.select().count() == 0
            or User.select()
            .where((User.username == "admin") & (User.password_hash == ""))
            .exists()
        ):
            password = secrets.token_hex(16)
            password_hash = hash_password(
                password, iterations=config.auth.hash_iterations
            )
            User.insert(
                {
                    User.username: "admin",
                    User.role: "admin",
                    User.password_hash: password_hash,
                    User.notification_tokens: [],
                }
            ).on_conflict(
                conflict_target=[User.username],
                update={User.password_hash: password_hash},
            ).execute()
            config.auth.admin_first_time_login = True
            logger.info("Created default admin user for the control plane")
        elif config.auth.reset_admin_password:
            password = secrets.token_hex(16)
            password_hash = hash_password(
                password, iterations=config.auth.hash_iterations
            )
            User.replace(
                username="admin",
                role="admin",
                password_hash=password_hash,
                password_changed_at=datetime.datetime.now(),
                notification_tokens=[],
            ).execute()
            logger.info("Reset admin password for the control plane")
    elif User.select().count() == 0:
        User.insert(
            {
                User.username: "admin",
                User.role: "admin",
                User.password_hash: "",
                User.notification_tokens: [],
            }
        ).execute()


def _app_node_registry(app: FastAPI) -> NodeRegistry:
    app_any = cast(Any, app)
    registry = getattr(app_any, "node_registry", None)
    if not isinstance(registry, NodeRegistry):
        registry = NodeRegistry(":memory:")
        app_any.node_registry = registry
    return registry


def _edge_capabilities(value: Any) -> NodeCapabilities:
    if value is None:
        return NodeCapabilities()
    if not isinstance(value, Mapping):
        raise InvalidNodeRegistrationError("capabilities must be a mapping")
    return NodeCapabilities.from_mapping(value)


def _edge_desired_state_for_app(app: FastAPI, node_id: str) -> dict[str, Any] | None:
    config_obj = cast(FrigateConfig, cast(Any, app).frigate_config)
    if node_id not in config_obj.edge_nodes:
        return None
    manager = getattr(app, "desired_state_manager", None)
    config_state = getattr(app, "config_state", None)
    if not isinstance(manager, DesiredStateManager):
        return None
    if not isinstance(config_state, ConfigState):
        return None
    try:
        coordinator = get_ownership_coordinator_for_app(app)
        owned_cameras = coordinator.active_owned_cameras(node_id)
        return manager.get_or_generate(
            node_id,
            config_state,
            owned_cameras=owned_cameras,
        )
    except (
        ConfigQueryError,
        DesiredStateError,
        InvalidDesiredStateError,
        LeaseError,
        OwnershipError,
    ):
        logger.debug("Unable to render desired state for %s", node_id)
        return None


def _recover_edge_node_leases(app: FastAPI, node_id: str) -> None:
    coordinator = get_ownership_coordinator_for_app(app)
    try:
        coordinator.renew_node_leases(node_id)
        reacquired = coordinator.reacquire_expired_node_leases(node_id)
        if reacquired:
            logger.info(
                "Reacquired %d expired camera lease(s) for node %s",
                len(reacquired),
                node_id,
            )
    except (LeaseError, OwnershipError) as err:
        logger.warning("Unable to renew camera leases for node %s: %s", node_id, err)


def _app_edge_command_broker(app: FastAPI) -> EdgeCommandBroker | None:
    broker = getattr(cast(Any, app), "edge_command_broker", None)
    return broker if isinstance(broker, EdgeCommandBroker) else None


def _app_edge_receiver(app: FastAPI, ingestor: Any) -> EdgeControlPlaneReceiver:
    app_any = cast(Any, app)
    receiver = getattr(app_any, "edge_protocol_receiver", None)
    if isinstance(receiver, EdgeControlPlaneReceiver) and receiver.ingestor is ingestor:
        return receiver
    receiver = EdgeControlPlaneReceiver(ingestor)
    app_any.edge_protocol_receiver = receiver
    return receiver


async def _handle_edge_channel_message(
    app: FastAPI,
    websocket: WebSocket,
    node_id: str | None,
    message: Mapping[str, Any],
) -> str | None:
    message_type = message.get("type")
    if message_type == "register":
        raw_node_id = message.get("node_id")
        if not isinstance(raw_node_id, str) or not raw_node_id.strip():
            await websocket.send_json(
                {
                    "type": "error",
                    "code": "invalid_registration",
                    "message": "node_id must be a non-empty string",
                }
            )
            return None
        site_id = message.get("site_id")
        if site_id is not None and not isinstance(site_id, str):
            site_id = None
        version = message.get("version")
        if not isinstance(version, str) or not version:
            version = "0.0.0"
        try:
            capabilities = _edge_capabilities(message.get("capabilities"))
            _app_node_registry(app).register_node(
                raw_node_id,
                site_id=site_id,
                version=version,
                capabilities=capabilities,
            )
        except InvalidNodeRegistrationError as err:
            await websocket.send_json(
                {
                    "type": "error",
                    "code": "invalid_registration",
                    "message": str(err),
                }
            )
            return None
        broker = _app_edge_command_broker(app)
        if broker is not None:
            if node_id is not None and node_id != raw_node_id:
                broker.unregister(node_id, websocket=websocket)
            broker.register(raw_node_id, websocket)
        await websocket.send_json(
            {
                "type": "registered",
                "node_id": raw_node_id,
                "session_id": uuid.uuid4().hex,
            }
        )
        _recover_edge_node_leases(app, raw_node_id)
        desired_state = _edge_desired_state_for_app(app, raw_node_id)
        if desired_state is not None:
            await websocket.send_json(
                {
                    "type": "desired_state",
                    "desired_state": desired_state,
                }
            )
        return raw_node_id

    if message_type == "heartbeat":
        heartbeat_node = message.get("node_id")
        target_id = heartbeat_node if isinstance(heartbeat_node, str) else node_id
        if not isinstance(target_id, str) or not target_id.strip():
            await websocket.send_json(
                {
                    "type": "error",
                    "code": "invalid_heartbeat",
                    "message": "heartbeat requires a registered node_id",
                }
            )
            return node_id
        applied = message.get("applied_desired_version")
        runtime_status: dict[str, Any] = {}
        if isinstance(applied, int) and not isinstance(applied, bool) and applied >= 0:
            runtime_status["applied_desired_version"] = applied
        try:
            _app_node_registry(app).heartbeat(
                target_id,
                runtime_status=runtime_status or None,
            )
        except NodeNotFoundError:
            await websocket.send_json(
                {
                    "type": "error",
                    "code": "unknown_node",
                    "message": f"node is not registered: {target_id}",
                }
            )
            return node_id
        _recover_edge_node_leases(app, target_id)
        await websocket.send_json(
            {
                "type": "heartbeat_ack",
                "node_id": target_id,
                "sent_at": message.get("sent_at"),
            }
        )
        desired_state = _edge_desired_state_for_app(app, target_id)
        if desired_state is not None:
            desired_version = desired_state.get("desired_version")
            applied_version = (
                applied
                if isinstance(applied, int) and not isinstance(applied, bool)
                else None
            )
            if (
                isinstance(desired_version, int)
                and not isinstance(desired_version, bool)
                and applied_version is not None
                and desired_version > applied_version
            ):
                await websocket.send_json(
                    {
                        "type": "desired_state",
                        "desired_state": desired_state,
                    }
                )
        return node_id

    if message_type == "ping":
        await websocket.send_json({"type": "pong", "sent_at": message.get("sent_at")})
        return node_id

    if message_type in ("ingest_batch", "status_summary"):
        target_id = node_id
        message_node = message.get("node_id")
        if isinstance(message_node, str) and message_node:
            target_id = message_node
        if not target_id:
            await websocket.send_json(
                {
                    "type": "error",
                    "code": "invalid_message",
                    "message": "ingest message requires a registered node_id",
                }
            )
            return node_id
        ingestor = getattr(app, "batch_ingestor", None)
        if ingestor is None:
            await websocket.send_json(
                {
                    "type": "error",
                    "code": "unavailable",
                    "message": "ingest pipeline is not configured",
                }
            )
            return node_id
        receiver = _app_edge_receiver(app, ingestor)
        try:
            response = receiver.handle_message(target_id, message)
        except InvalidEdgeProtocolError as err:
            await websocket.send_json(
                {
                    "type": "error",
                    "code": "invalid_message",
                    "message": str(err),
                }
            )
            return node_id
        if response is not None:
            await websocket.send_json(response)
        return node_id

    if message_type == "desired_state_report":
        manager = getattr(app, "desired_state_manager", None)
        if isinstance(manager, DesiredStateManager):
            report_node = message.get("node_id")
            target_id = report_node if isinstance(report_node, str) else node_id
            desired_version = message.get("desired_version")
            applied_version = message.get("applied_version")
            state = message.get("state")
            if state is None and message.get("outcome") == "applied":
                state = "converged"
            if (
                target_id
                and isinstance(desired_version, int)
                and not isinstance(desired_version, bool)
                and desired_version >= 1
                and isinstance(state, str)
            ):
                error_value = message.get("error")
                try:
                    manager.report(
                        target_id,
                        version=desired_version,
                        state=state,
                        applied_version=(
                            applied_version
                            if isinstance(applied_version, int)
                            and not isinstance(applied_version, bool)
                            and applied_version >= 0
                            else None
                        ),
                        error=error_value if isinstance(error_value, str) else None,
                    )
                except StaleDesiredStateError:
                    logger.debug(
                        "Ignoring stale desired state report for %s version %s",
                        target_id,
                        desired_version,
                    )
                except InvalidDesiredStateError as err:
                    await websocket.send_json(
                        {
                            "type": "error",
                            "code": "invalid_report",
                            "message": str(err),
                        }
                    )
        return node_id

    if message_type == "command_result":
        broker = _app_edge_command_broker(app)
        if broker is not None and node_id is not None:
            message_node = message.get("node_id")
            if message_node is None or message_node == node_id:
                broker.handle_result(node_id, message, websocket=websocket)
        return node_id

    await websocket.send_json(
        {
            "type": "error",
            "code": "invalid_message",
            "message": f"unsupported edge message type: {message_type}",
        }
    )
    return node_id


def register_edge_channel(app: FastAPI) -> None:
    """Attach the outbound edge-agent WebSocket channel to the control plane."""
    app.state.edge_channel_enabled = True

    @app.websocket("/edge/connect")
    async def edge_connect(websocket: WebSocket) -> None:
        await websocket.accept()
        connected_node_id: str | None = None
        try:
            while True:
                raw_message = await websocket.receive_text()
                try:
                    parsed = json.loads(raw_message)
                except json.JSONDecodeError:
                    await websocket.send_json(
                        {
                            "type": "error",
                            "code": "invalid_json",
                            "message": "message must be valid JSON",
                        }
                    )
                    continue
                if not isinstance(parsed, Mapping):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "code": "invalid_message",
                            "message": "message must be a JSON object",
                        }
                    )
                    continue
                try:
                    connected_node_id = await _handle_edge_channel_message(
                        app, websocket, connected_node_id, parsed
                    )
                except (InvalidNodeRegistrationError, InvalidDesiredStateError) as err:
                    await websocket.send_json(
                        {
                            "type": "error",
                            "code": "invalid_message",
                            "message": str(err),
                        }
                    )
                except Exception:  # noqa: BLE001 - protocol errors must not kill the channel
                    logger.exception("Failed to handle edge channel message")
                    await websocket.send_json(
                        {
                            "type": "error",
                            "code": "internal_error",
                            "message": "failed to process edge message",
                        }
                    )
        except WebSocketDisconnect:
            return
        finally:
            broker = _app_edge_command_broker(app)
            if broker is not None and connected_node_id is not None:
                broker.unregister(connected_node_id, websocket=websocket)


class ControlPlaneRuntime:
    """Self-contained control-plane runtime using local SQLite state."""

    def __init__(
        self,
        config: FrigateConfig,
        *,
        database_path: str | os.PathLike[str] | None = None,
        migrations_dir: str | os.PathLike[str] | None = None,
        replica_id: str | None = None,
        enforce_default_admin: bool = False,
        override_mode: str | None = None,
        override_source: str | None = None,
    ) -> None:
        self.config = config
        self.database_path = database_path
        self.migrations_dir = migrations_dir
        self.replica_id = replica_id
        self.enforce_default_admin = enforce_default_admin
        self.override_mode = override_mode
        self.override_source = override_source
        self.database: SqliteQueueDatabase | None = None
        self.app: FastAPI | None = None
        self.stats_emitter: ControlPlaneStatsEmitter | None = None
        self.config_publisher: ControlPlaneConfigPublisher | None = None
        self.event_metadata_publisher: ControlPlaneEventMetadataPublisher | None = None
        self.notice_registry: NoticeRegistry | None = None
        self.batch_ingestor: IdempotentBatchIngestor | None = None
        self.media_locator: SqliteMediaLocator | None = None
        self.projector: EdgeIngestProjector | None = None
        self.genai_review_service: ControlPlaneGenAIReviewService | None = None
        self.edge_command_broker: EdgeCommandBroker | None = None

    def build_app(self) -> FastAPI:
        """Migrate SQLite, wire API dependencies, and return the FastAPI app."""
        if self.app is not None:
            return self.app
        database = ensure_control_plane_database(
            self.config,
            self.database_path,
            migrations_dir=self.migrations_dir,
        )
        try:
            ensure_bootstrap_admin(self.config)
        except Exception:
            database.close()
            raise
        stats_emitter = ControlPlaneStatsEmitter(self.config)
        config_publisher = ControlPlaneConfigPublisher()
        event_metadata_publisher = ControlPlaneEventMetadataPublisher()
        notice_registry = NoticeRegistry()
        install_registry(notice_registry)
        config_path = (
            str(self.database_path)
            if self.database_path is not None
            else self.config.database.path
        )
        resolved_database_path = str(
            Path(self.database_path or self.config.database.path)
        )
        batch_ingestor: IdempotentBatchIngestor | None = None
        media_locator: SqliteMediaLocator | None = None
        projector: EdgeIngestProjector | None = None
        genai_review_service: ControlPlaneGenAIReviewService | None = None
        edge_command_broker = EdgeCommandBroker()
        try:
            access_config = self.config.deployment.media_access
            access_adapter = build_media_access_adapter(
                access_config.mode,
                signing_key=access_config.signing_key,
                public_base_url=access_config.public_base_url,
                gateway_url=access_config.gateway_url,
                gateway_token=access_config.gateway_token,
            )
            media_locator = SqliteMediaLocator(
                resolved_database_path,
                url_builder=None
                if access_adapter is None
                else access_adapter.build_url,
            )
            projector = EdgeIngestProjector(
                self.config,
                media_locator,
                database_path=resolved_database_path,
            )
            batch_ingestor = IdempotentBatchIngestor(
                resolved_database_path,
                appliers=projector.appliers(),
            )
            app = create_fastapi_app(
                self.config,
                database,
                None,
                None,
                cast(Any, None),
                cast(Any, None),
                cast(Any, stats_emitter),
                cast(Any, event_metadata_publisher),
                cast(Any, config_publisher),
                DebugReplayManager(),
                config_holder=ConfigHolder(self.config),
                notice_registry=notice_registry,
                config_state=ConfigState(self.config, store_path=config_path),
                batch_ingestor=batch_ingestor,
                media_locator=media_locator,
                replica_id=self.replica_id,
                enforce_default_admin=self.enforce_default_admin,
            )
            app = cast(FastAPI, app)
            app_any = cast(Any, app)
            genai_review_service = ControlPlaneGenAIReviewService(
                self.config,
                resolved_database_path,
                app_any.genai_manager,
                media_locator,
            )
            app_any.genai_review_service = genai_review_service
            genai_review_service.start()
            app_any.edge_command_broker = edge_command_broker
            register_edge_channel(app)
            stats_emitter.edge_app = app
            app.state.running_deployment_mode = "control-plane"
            app.state.deployment_mode_override = self.override_mode
            app.state.deployment_mode_override_source = self.override_source
        except Exception:
            edge_command_broker.close()
            if genai_review_service is not None:
                try:
                    genai_review_service.stop()
                except Exception:
                    logger.debug(
                        "Ignoring GenAI review service stop error", exc_info=True
                    )
            if batch_ingestor is not None:
                batch_ingestor.close()
            if projector is not None:
                projector.close()
            if media_locator is not None:
                media_locator.close()
            config_publisher.stop()
            event_metadata_publisher.stop()
            install_registry(None)
            database.close()
            raise
        self.database = database
        self.stats_emitter = stats_emitter
        self.config_publisher = config_publisher
        self.event_metadata_publisher = event_metadata_publisher
        self.notice_registry = notice_registry
        self.batch_ingestor = batch_ingestor
        self.media_locator = media_locator
        self.projector = projector
        self.genai_review_service = genai_review_service
        self.edge_command_broker = edge_command_broker
        self.app = app
        return app

    def start(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
    ) -> None:
        """Run the control-plane HTTP and edge-channel server until shutdown."""
        app = self.build_app()
        resolved_host = host or os.environ.get("FRIGATE_API_HOST", "0.0.0.0")
        resolved_port = (
            port
            if port is not None
            else int(os.environ.get("FRIGATE_API_PORT", "5001"))
        )
        try:
            uvicorn.run(
                app,
                host=resolved_host,
                port=resolved_port,
                log_level="error",
                timeout_keep_alive=75,
                timeout_graceful_shutdown=10,
            )
        finally:
            self.close()

    def close(self) -> None:
        if self.edge_command_broker is not None:
            self.edge_command_broker.close()
            self.edge_command_broker = None
        if self.genai_review_service is not None:
            try:
                self.genai_review_service.stop()
            except Exception:  # noqa: BLE001 - best effort shutdown
                logger.debug("Ignoring GenAI review service stop error", exc_info=True)
            self.genai_review_service = None
        if self.config_publisher is not None:
            self.config_publisher.stop()
        if self.event_metadata_publisher is not None:
            self.event_metadata_publisher.stop()
        if self.batch_ingestor is not None:
            try:
                self.batch_ingestor.close()
            except Exception:  # noqa: BLE001 - best effort shutdown
                logger.debug("Ignoring batch ingestor close error", exc_info=True)
            self.batch_ingestor = None
        if self.projector is not None:
            try:
                self.projector.close()
            except Exception:  # noqa: BLE001 - best effort shutdown
                logger.debug("Ignoring edge projector close error", exc_info=True)
            self.projector = None
        if self.media_locator is not None:
            try:
                self.media_locator.close()
            except Exception:  # noqa: BLE001 - best effort shutdown
                logger.debug("Ignoring media locator close error", exc_info=True)
            self.media_locator = None
        if self.database is not None:
            try:
                self.database.stop()
            except Exception:  # noqa: BLE001 - best effort shutdown
                logger.debug(
                    "Ignoring control-plane database stop error", exc_info=True
                )
            self.database = None
        install_registry(None)
        self.app = None


def _sanitize_identifier(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip(".-")
    return cleaned[:64] or "edge-local"


def _default_node_id(config: FrigateConfig) -> str:
    environment_id = os.environ.get("FRIGATE_NODE_ID")
    if environment_id and environment_id.strip():
        return _sanitize_identifier(environment_id)
    configured = config.deployment.node_id
    if configured and configured.strip():
        return _sanitize_identifier(configured)
    hostname = socket.gethostname().split(".")[0]
    return _sanitize_identifier(hostname or "edge-local")


def _default_site_id(config: FrigateConfig, node_id: str) -> str:
    node_config = config.edge_nodes.get(node_id)
    if node_config is not None and node_config.site:
        return node_config.site
    camera_sites = {
        camera.site for camera in config.cameras.values() if camera.site is not None
    }
    if len(camera_sites) == 1:
        return next(iter(camera_sites))
    return "default"


def build_edge_desired_state(
    config: FrigateConfig,
    node_id: str,
    site_id: str,
) -> dict[str, Any]:
    """Build an initial desired state from local configuration."""
    if node_id in config.edge_nodes:
        config_state = ConfigState(copy.deepcopy(config))
        rendered = config_state.render_desired_state(node_id)
        rendered["desired_version"] = 1
        rendered["camera_allocations"] = [
            {
                "camera_id": camera["camera_id"],
                "site_id": camera.get("site_id", site_id),
                "policies": camera.get("policies", {}),
            }
            for camera in rendered.get("cameras", [])
        ]
        config_state.close()
        return rendered

    cameras: list[dict[str, Any]] = []
    for camera_name, camera in sorted(config.cameras.items()):
        if camera.site is not None and camera.site != site_id:
            continue
        camera_payload = camera.model_dump(
            mode="json", warnings="none", exclude_none=True
        )
        cameras.append(
            {
                "camera_id": camera_name,
                "site_id": camera.site or site_id,
                "config": camera_payload,
                "policies": {},
            }
        )
    return {
        "node_id": node_id,
        "site_id": site_id,
        "desired_version": 1,
        "config_version": 1,
        "etag": "edge-local-1",
        "node": {"version": VERSION},
        "cameras": cameras,
        "camera_allocations": [
            {
                "camera_id": camera["camera_id"],
                "site_id": camera["site_id"],
                "policies": camera["policies"],
            }
            for camera in cameras
        ],
    }


class EdgeAgentRuntime:
    """Run an edge agent from a parsed Frigate configuration."""

    def __init__(
        self,
        config: FrigateConfig,
        *,
        root_dir: str | os.PathLike[str] | None = None,
        node_id: str | None = None,
        site_id: str | None = None,
        control_plane_url: str | None = None,
        detector: DetectorCallback | None = None,
        media_host: str | None = None,
        media_port: int | None = None,
    ) -> None:
        self.config = config
        resolved_node_id = _sanitize_identifier(
            node_id or os.environ.get("FRIGATE_NODE_ID") or _default_node_id(config)
        )
        resolved_site_id = site_id or _default_site_id(config, resolved_node_id)
        resolved_media_host = media_host
        if resolved_media_host is None:
            resolved_media_host = (
                os.environ.get("FRIGATE_EDGE_MEDIA_HOST", "127.0.0.1").strip()
                or "127.0.0.1"
            )
        resolved_media_port = media_port
        if resolved_media_port is None:
            raw_media_port = os.environ.get("FRIGATE_EDGE_MEDIA_PORT")
            if raw_media_port is not None and raw_media_port.strip():
                try:
                    resolved_media_port = int(raw_media_port.strip())
                except ValueError as err:
                    raise ValueError(
                        "FRIGATE_EDGE_MEDIA_PORT must be an integer"
                    ) from err
            else:
                resolved_media_port = 0
        root_dir_value = root_dir or os.environ.get("FRIGATE_EDGE_ROOT_DIR")
        if root_dir_value is None:
            root_dir_value = Path(config.database.path).parent / "edge"
        if control_plane_url is not None:
            resolved_url: str | None = control_plane_url
        else:
            environment_url = os.environ.get("FRIGATE_CONTROL_PLANE_URL")
            resolved_url = (
                environment_url.strip()
                if environment_url is not None and environment_url.strip()
                else config.deployment.control_plane_url
            )
        media_signing_key = config.deployment.media_access.signing_key
        self.node_id = resolved_node_id
        self.site_id = resolved_site_id
        self.root_dir = Path(root_dir_value)
        self.control_plane_url = resolved_url
        self.detector = detector

        configured_capabilities: tuple[str, ...] = ()
        edge_node_config = getattr(config, "edge_nodes", {}).get(resolved_node_id)
        if edge_node_config is not None:
            configured_capabilities = tuple(edge_node_config.capabilities)
        try:
            registration = build_edge_registration(
                resolved_node_id,
                resolved_site_id,
                config=config,
                configured_capabilities=configured_capabilities,
                root_dir=self.root_dir,
            )
        except Exception as err:
            logger.warning("Unable to detect edge capabilities: %s", err)
            registration = NodeRegistration(
                resolved_node_id,
                site_id=resolved_site_id,
            )

        detector_pool = None
        if detector is None:
            try:
                detector_pool = build_edge_detector_pool(config)
            except Exception as err:
                logger.warning("Unable to initialize edge detector pool: %s", err)
                detector_pool = None
            if detector_pool is None:
                logger.warning(
                    "Edge detector pool is unavailable; detection is disabled"
                )

        semantic_runtime = None
        try:
            semantic_runtime = build_edge_semantic_runtime(
                config,
                root_dir=self.root_dir,
            )
        except Exception as err:
            logger.warning("Unable to initialize edge semantic runtime: %s", err)
            semantic_runtime = None

        agent_holder: list[EdgeAgent | None] = [None]

        def _on_capture_frame(camera_id: str, data: bytes, timestamp: float) -> None:
            agent = agent_holder[0]
            if agent is not None:
                agent.handle_capture_frame(camera_id, data, timestamp)

        def _on_capture_segment(
            camera_id: str,
            path: str,
            start_time: float,
            end_time: float,
        ) -> None:
            agent = agent_holder[0]
            if agent is not None:
                agent.handle_capture_segment(camera_id, path, start_time, end_time)

        capture_manager = EdgeCaptureManager(
            resolved_node_id,
            self.root_dir,
            on_frame=_on_capture_frame,
            on_segment=_on_capture_segment,
        )

        vector_embedder = None
        vector_model = None
        if (
            semantic_runtime is not None
            and semantic_runtime.semantic_enabled
            and semantic_runtime.model_version is not None
        ):
            vector_embedder = semantic_runtime
            vector_model = semantic_runtime.model_version

        self.registration = registration
        self.detector_pool = detector_pool
        self.semantic_runtime = semantic_runtime
        self.capture_manager = capture_manager
        try:
            self.agent = EdgeAgent(
                resolved_node_id,
                resolved_site_id,
                self.root_dir,
                registration=registration,
                detector=detector,
                vector_embedder=vector_embedder,
                vector_model=vector_model,
                media_signing_key=media_signing_key,
                public_base_url=config.deployment.media_access.public_base_url,
                control_plane_url=resolved_url,
                media_host=resolved_media_host,
                media_port=resolved_media_port,
                capture_manager=capture_manager,
                detector_pool=detector_pool,
                semantic_runtime=semantic_runtime,
            )
        except Exception:
            for resource in (capture_manager, detector_pool, semantic_runtime):
                if resource is not None:
                    try:
                        resource.close()
                    except Exception as err:
                        logger.debug(
                            "Unable to close edge resource after init failure: %s",
                            err,
                        )
            raise
        agent_holder[0] = self.agent
        if semantic_runtime is not None and hasattr(
            semantic_runtime, "attach_state_store"
        ):
            semantic_runtime.attach_state_store(self.agent.state_store)
        self._started = False

    def desired_state(self) -> dict[str, Any]:
        return build_edge_desired_state(self.config, self.node_id, self.site_id)

    def start(self) -> EdgeAgent:
        if not self._started:
            self.agent.start()
            self._started = True
        self.agent.apply_desired_state(self.desired_state())
        return self.agent

    async def run(
        self,
        stop_event: Any | None = None,
    ) -> None:
        self.start()
        connected = False
        if self.control_plane_url:
            await self.agent.connect(control_plane_url=self.control_plane_url)
            connected = True
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    return
                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            raise
        finally:
            if connected:
                await self.agent.stop()
            elif self._started:
                self.agent.close()
            self._started = False

    async def stop(self, timeout: float = 2.0) -> None:
        await self.agent.stop(timeout=timeout)
        self._started = False


def run_control_plane(
    config: FrigateConfig,
    *,
    host: str | None = None,
    port: int | None = None,
    database_path: str | os.PathLike[str] | None = None,
    replica_id: str | None = None,
    override_mode: str | None = None,
    override_source: str | None = None,
) -> None:
    runtime = ControlPlaneRuntime(
        config,
        database_path=database_path,
        replica_id=replica_id,
        override_mode=override_mode,
        override_source=override_source,
    )
    runtime.start(host=host, port=port)


async def run_edge_agent(
    config: FrigateConfig,
    stop_event: Any | None = None,
    *,
    root_dir: str | os.PathLike[str] | None = None,
    node_id: str | None = None,
    site_id: str | None = None,
    control_plane_url: str | None = None,
    detector: DetectorCallback | None = None,
) -> None:
    runtime = EdgeAgentRuntime(
        config,
        root_dir=root_dir,
        node_id=node_id,
        site_id=site_id,
        control_plane_url=control_plane_url,
        detector=detector,
    )
    await runtime.run(stop_event=stop_event)
