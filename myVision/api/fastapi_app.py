import asyncio
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse
from joserfc.jwk import OctKey
from playhouse.sqliteq import SqliteQueueDatabase
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette_context import middleware, plugins
from starlette_context.plugins import Plugin

from myVision.api import (
    analytics,
    auth,
    brand_camera,
    camera,
    camera_connection,
    camera_tuning,
    chat,
    chat_artifacts,
    chat_settings,
    classification,
    debug_replay,
    detection_datasets,
    detection_evaluation,
    detection_models,
    detection_training,
    event,
    export,
    flow,
    frame_privacy,
    hardware,
    local_camera,
    local_video,
    media,
    motion_search,
    notices,
    notification,
    notification_channels,
    phone_camera,
    preview,
    record,
    review,
    tracked_targets,
)
from myVision.api import app as main_app
from myVision.api.auth import get_jwt_secret, limiter, require_admin_by_default
from myVision.api.detection_training import build_training_manager
from myVision.comms.dispatcher import Dispatcher
from myVision.comms.event_metadata_updater import (
    EventMetadataPublisher,
)
from myVision.config import FrigateConfig
from myVision.config.camera.updater import CameraConfigUpdatePublisher
from myVision.config.holder import ConfigHolder
from myVision.config.profile_manager import ProfileManager
from myVision.debug_replay import DebugReplayManager, debug_replay_auto_stop_watchdog
from myVision.embeddings import EmbeddingsContext
from myVision.frame_privacy.status import install_stats_channel_from_tracking
from myVision.genai import GenAIClientManager
from myVision.genai.skill_tools import (
    ProcessSkillTools,
    reconcile_process_skill_tools,
    stop_process_skill_tools,
)
from myVision.notices.registry import NoticeRegistry
from myVision.notification_channels.inbound import (
    clear_agent_runtime,
    record_agent_runtime,
)
from myVision.object_detection.lifecycle import ModelLifecycleManager
from myVision.ptz.onvif import OnvifController
from myVision.scale.background_tasks import (
    BackgroundTaskCoordinator,
    BackgroundTaskRunner,
    BackgroundTaskService,
    lease_expiry_task,
)
from myVision.scale.bus import EventBus, SqliteEventBus
from myVision.scale.config_state import ConfigState
from myVision.scale.desired_state import DesiredStateManager
from myVision.scale.ingest import IdempotentBatchIngestor
from myVision.scale.leases import CameraLeaseManager
from myVision.scale.media_access import build_media_access_adapter
from myVision.scale.media_index import SqliteMediaLocator
from myVision.scale.metrics_cache import MetricsAggregationCache
from myVision.scale.node_registry import NodeRegistry
from myVision.scale.semantic_index import SemanticIndexScopeRegistry
from myVision.stats.emitter import StatsEmitter
from myVision.storage import StorageMaintainer

logger = logging.getLogger(__name__)


def check_csrf(request: Request) -> bool:
    if request.method in ["GET", "HEAD", "OPTIONS", "TRACE"]:
        return True
    if "origin" in request.headers and "x-csrf-token" not in request.headers:
        return False

    return True


# Used to retrieve the remote-user header: https://starlette-context.readthedocs.io/en/latest/plugins.html#easy-mode
class RemoteUserPlugin(Plugin):
    key = "Remote-User"


def create_fastapi_app(
    frigate_config: FrigateConfig,
    database: SqliteQueueDatabase,
    embeddings: EmbeddingsContext | None,
    detected_frames_processor,
    storage_maintainer: StorageMaintainer,
    onvif: OnvifController,
    stats_emitter: StatsEmitter,
    event_metadata_updater: EventMetadataPublisher,
    config_publisher: CameraConfigUpdatePublisher,
    replay_manager: DebugReplayManager,
    dispatcher: Dispatcher | None = None,
    profile_manager: ProfileManager | None = None,
    enforce_default_admin: bool = True,
    config_holder: ConfigHolder | None = None,
    notice_registry: NoticeRegistry | None = None,
    model_lifecycle: ModelLifecycleManager | None = None,
    node_registry: NodeRegistry | None = None,
    desired_state_manager: DesiredStateManager | None = None,
    batch_ingestor: IdempotentBatchIngestor | None = None,
    media_locator: SqliteMediaLocator | None = None,
    semantic_index_registry: SemanticIndexScopeRegistry | None = None,
    config_state: ConfigState | None = None,
    lease_manager: CameraLeaseManager | None = None,
    background_task_coordinator: BackgroundTaskCoordinator | None = None,
    background_task_runner: BackgroundTaskRunner | None = None,
    event_bus: EventBus | None = None,
    replica_id: str | None = None,
):
    owns_node_registry = node_registry is None
    database_path = getattr(database, "database", None)
    persistent_database_path = (
        database_path
        if isinstance(database_path, str) and database_path not in ("", ":memory:")
        else None
    )
    if node_registry is None:
        node_registry = NodeRegistry(persistent_database_path or ":memory:")
    resolved_node_registry = node_registry
    owns_desired_state_manager = desired_state_manager is None
    if desired_state_manager is None:
        desired_state_manager = DesiredStateManager(
            persistent_database_path or ":memory:",
            node_registry=resolved_node_registry,
        )
    resolved_desired_state_manager = desired_state_manager
    if resolved_desired_state_manager is not None:
        resolved_desired_state_manager.set_node_registry(resolved_node_registry)
    owns_batch_ingestor = batch_ingestor is None
    if batch_ingestor is None:
        batch_ingestor = IdempotentBatchIngestor(persistent_database_path or ":memory:")
    resolved_batch_ingestor = batch_ingestor
    owns_media_locator = media_locator is None
    if media_locator is None:
        access_config = frigate_config.deployment.media_access
        access_adapter = build_media_access_adapter(
            access_config.mode,
            signing_key=access_config.signing_key,
            public_base_url=access_config.public_base_url,
            gateway_url=access_config.gateway_url,
            gateway_token=access_config.gateway_token,
        )
        media_locator = SqliteMediaLocator(
            persistent_database_path or ":memory:",
            url_builder=None if access_adapter is None else access_adapter.build_url,
        )
    resolved_media_locator = media_locator
    if semantic_index_registry is None:
        semantic_index_registry = SemanticIndexScopeRegistry()
    resolved_semantic_index_registry = semantic_index_registry
    owns_config_state = config_state is None
    if config_state is None:
        config_state = ConfigState(
            frigate_config,
            store_path=persistent_database_path,
        )
    resolved_config_state = config_state
    owns_lease_manager = lease_manager is None
    if lease_manager is None:
        lease_manager = CameraLeaseManager(persistent_database_path or ":memory:")
    resolved_lease_manager = lease_manager
    owns_event_bus = event_bus is None
    if event_bus is None:
        event_bus = SqliteEventBus(persistent_database_path or ":memory:")
    resolved_event_bus = event_bus
    owns_background_task_coordinator = background_task_coordinator is None
    if background_task_coordinator is None:
        background_task_coordinator = BackgroundTaskCoordinator(
            persistent_database_path or ":memory:"
        )
    resolved_background_task_coordinator = background_task_coordinator
    resolved_replica_id = (
        replica_id
        or os.environ.get("CONTROL_PLANE_REPLICA_ID")
        or f"control-plane-{uuid.uuid4().hex[:12]}"
    )
    if background_task_runner is None:
        background_task_runner = BackgroundTaskRunner(
            resolved_background_task_coordinator,
            owner_id=resolved_replica_id,
            tasks={
                "camera_lease_expiry": lease_expiry_task(resolved_lease_manager),
            },
        )
    resolved_background_task_runner = background_task_runner
    background_task_service = BackgroundTaskService(resolved_background_task_runner)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("FastAPI started")
        # an inbound channel receiver starts with the channel layer, which runs
        # before this app exists, so it reads the loop it drives the chat agent
        # on from here
        record_agent_runtime(app, asyncio.get_running_loop())
        asyncio.create_task(
            debug_replay_auto_stop_watchdog(
                replay_manager, lambda: app.frigate_config, config_publisher
            )
        )
        background_task_service.start()

        try:
            await reconcile_process_skill_tools(app)
        except Exception:
            # A skill layer failure must never keep the API from serving.
            logger.exception("The executable skill runtime could not start its skills")

        try:
            # Creating the manager marks the jobs a restart interrupted as
            # failed and cleans up their workspaces.
            app.state.detection_training_manager = build_training_manager(app)
        except Exception:
            # Training must never keep the API from serving.
            logger.exception("The detection training manager could not be started")

        try:
            yield
        finally:
            clear_agent_runtime()
            await stop_process_skill_tools(app)
            background_task_service.stop()
            if owns_node_registry:
                resolved_node_registry.close()
            if owns_desired_state_manager:
                resolved_desired_state_manager.close()
            if owns_batch_ingestor:
                resolved_batch_ingestor.close()
            if owns_media_locator:
                resolved_media_locator.close()
            if owns_config_state:
                resolved_config_state.close()
            if owns_lease_manager:
                resolved_lease_manager.close()
            if owns_background_task_coordinator:
                resolved_background_task_coordinator.close()
            if owns_event_bus:
                resolved_event_bus.close()

    logger.info("Starting FastAPI app")
    app = FastAPI(
        debug=False,
        lifespan=lifespan,
        swagger_ui_parameters={"apisSorter": "alpha", "operationsSorter": "alpha"},
        dependencies=[Depends(require_admin_by_default())]
        if enforce_default_admin
        else [],
    )

    # update the request_address with the x-forwarded-for header from nginx
    # https://starlette-context.readthedocs.io/en/latest/plugins.html#forwarded-for
    app.add_middleware(
        middleware.ContextMiddleware,
        plugins=(plugins.ForwardedForPlugin(),),
    )

    # Middleware to connect to DB before and close connection after request
    # https://github.com/fastapi/full-stack-fastapi-template/issues/224#issuecomment-737423886
    # https://fastapi.tiangolo.com/tutorial/middleware/#before-and-after-the-response
    @app.middleware("http")
    async def frigate_middleware(request: Request, call_next):
        # Before request
        if not check_csrf(request):
            return JSONResponse(
                content={"success": False, "message": "Missing CSRF header"},
                status_code=401,
            )

        if database.is_closed():
            database.connect()

        config_state = getattr(request.app, "config_state", None)
        if isinstance(config_state, ConfigState):
            synced_config = config_state.config
            if synced_config is not request.app.frigate_config:
                request.app.frigate_config = synced_config

        response = await call_next(request)

        # After request https://stackoverflow.com/a/75487519
        if not database.is_closed():
            database.close()
        return response

    # Rate limiter (used for login endpoint)
    if frigate_config.auth.failed_login_rate_limit is None:
        limiter.enabled = False
    else:
        auth.rateLimiter.set_limit(frigate_config.auth.failed_login_rate_limit)

    app.state.limiter = limiter
    app.state.running_deployment_mode = frigate_config.deployment.mode.value
    app.state.edge_channel_enabled = False
    app.state.deployment_mode_override = None
    app.state.deployment_mode_override_source = None
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    @app.exception_handler(StarletteHTTPException)
    async def _placement_http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ):
        path = request.url.path
        if path.startswith("/placements") or path.startswith("/api/placements"):
            code = {
                400: "validation_error",
                401: "unauthorized",
                403: "forbidden",
                404: "not_found",
            }.get(exc.status_code, "error")
            message = str(exc.detail)
            return JSONResponse(
                status_code=exc.status_code,
                content={
                    "success": False,
                    "message": message,
                    "error": {"code": code, "message": message},
                },
            )
        return await http_exception_handler(request, exc)

    app.add_middleware(SlowAPIMiddleware)

    # Routes
    # Order of include_router matters: https://fastapi.tiangolo.com/tutorial/path-params/#order-matters
    app.include_router(analytics.router)
    app.include_router(auth.router)
    app.include_router(camera.router)
    app.include_router(camera_connection.router)
    app.include_router(local_video.router)
    app.include_router(local_camera.router)
    app.include_router(chat.router)
    app.include_router(chat_artifacts.router)
    app.include_router(camera_tuning.router)
    app.include_router(chat_settings.router)
    app.include_router(classification.router)
    app.include_router(review.router)
    app.include_router(tracked_targets.router)
    app.include_router(main_app.router)
    app.include_router(detection_models.router)
    app.include_router(detection_datasets.router)
    app.include_router(detection_training.router)
    app.include_router(detection_evaluation.router)
    app.include_router(preview.router)
    app.include_router(notification.router)
    app.include_router(notification_channels.router)
    app.include_router(phone_camera.router)
    app.include_router(brand_camera.router)
    app.include_router(export.router)
    app.include_router(flow.router)
    app.include_router(frame_privacy.router)
    app.include_router(hardware.router)
    app.include_router(notices.router)
    app.include_router(event.router)
    app.include_router(media.router)
    app.include_router(motion_search.router)
    app.include_router(record.router)
    app.include_router(debug_replay.router)
    # App Properties
    app.frigate_config = frigate_config
    app.replica_id = resolved_replica_id
    app.config_state = resolved_config_state
    app.lease_manager = resolved_lease_manager
    app.event_bus = resolved_event_bus
    app.background_task_coordinator = resolved_background_task_coordinator
    app.background_task_runner = resolved_background_task_runner
    app.background_task_service = background_task_service
    app.node_registry = resolved_node_registry
    app.metrics_cache = MetricsAggregationCache()
    app.desired_state_manager = resolved_desired_state_manager
    app.batch_ingestor = resolved_batch_ingestor
    app.media_locator = resolved_media_locator
    app.semantic_index_registry = resolved_semantic_index_registry
    # snapshot the port nginx bound at startup, the live config can be swapped
    app.auth_internal_port = frigate_config.networking.listen.internal_port
    app.genai_manager = GenAIClientManager(frigate_config)
    app.embeddings = embeddings
    app.detected_frames_processor = detected_frames_processor
    app.storage_maintainer = storage_maintainer
    app.camera_error_image = None
    app.onvif = onvif
    app.stats_emitter = stats_emitter
    # every producer of this process, the single frame endpoints, the export
    # jobs and the vision model input threads, reports what the frame privacy
    # transform actually applied through the shared camera metrics the status
    # endpoint reads
    install_stats_channel_from_tracking(getattr(stats_emitter, "stats_tracking", None))
    app.notice_registry = notice_registry
    app.event_metadata_updater = event_metadata_updater
    app.config_publisher = config_publisher
    app.replay_manager = replay_manager
    app.dispatcher = dispatcher
    app.profile_manager = profile_manager
    app.config_holder = config_holder
    app.model_lifecycle = model_lifecycle
    app.process_skill_tools = ProcessSkillTools()

    if frigate_config.auth.enabled:
        secret = get_jwt_secret()
        key_bytes = None
        if isinstance(secret, str):
            # If the secret looks like hex (e.g., generated by secrets.token_hex), use raw bytes
            if len(secret) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]+", secret or ""):
                try:
                    key_bytes = bytes.fromhex(secret)
                except ValueError:
                    key_bytes = secret.encode("utf-8")
            else:
                key_bytes = secret.encode("utf-8")
        elif isinstance(secret, (bytes, bytearray)):
            key_bytes = bytes(secret)
        else:
            key_bytes = str(secret).encode("utf-8")

        app.jwt_token = OctKey.import_key(key_bytes)
        app.user_sessions = auth.load_user_sessions()
        app.user_sessions_shared = bool(persistent_database_path)
    else:
        app.jwt_token = None
        app.user_sessions = {}
        app.user_sessions_shared = False

    return app
