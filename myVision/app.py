import datetime
import logging
import multiprocessing as mp
import os
import secrets
import shutil
import sys
import threading
import time
from collections.abc import Callable
from multiprocessing import Queue
from multiprocessing.managers import DictProxy, SyncManager
from multiprocessing.synchronize import Event as MpEvent
from pathlib import Path
from typing import cast

import psutil
import uvicorn
from peewee import SqliteDatabase
from peewee_migrate import Router

from myVision.analytics.reporter import AnalyticsReporter
from myVision.api.auth import hash_password
from myVision.api.chat_harness import start_mcp_endpoint
from myVision.api.fastapi_app import create_fastapi_app
from myVision.camera import CameraMetrics, PTZMetrics
from myVision.camera.maintainer import CameraMaintainer
from myVision.comms.base_communicator import Communicator
from myVision.comms.dispatcher import Dispatcher
from myVision.comms.event_metadata_updater import EventMetadataPublisher
from myVision.comms.inter_process import InterProcessCommunicator
from myVision.comms.mqtt import MqttClient
from myVision.comms.object_detector_signaler import DetectorProxy
from myVision.comms.review_updater import (
    get_review_reset_publisher,
    stop_review_reset_publisher,
)
from myVision.comms.webpush import WebPushClient
from myVision.comms.ws import WebSocketClient
from myVision.comms.zmq_proxy import ZmqProxy
from myVision.config.camera.updater import CameraConfigUpdatePublisher
from myVision.config.config import FrigateConfig
from myVision.config.holder import ConfigHolder
from myVision.config.profile_manager import ProfileManager
from myVision.const import (
    CACHE_DIR,
    CHAT_ARTIFACTS_DIR,
    CLIPS_DIR,
    CONFIG_DIR,
    EXPORT_DIR,
    FACE_DIR,
    MODEL_CACHE_DIR,
    RECORD_DIR,
    THUMB_DIR,
    TRIGGER_DIR,
)
from myVision.data_processing.types import DataProcessorMetrics
from myVision.db.sqlitevecq import SqliteVecQueueDatabase
from myVision.debug_replay import (
    DebugReplayManager,
    cleanup_replay_cameras,
)
from myVision.detectors.detector_types import api_types
from myVision.detectors.device import build_detector_config, runner_names
from myVision.embeddings import EmbeddingProcess, EmbeddingsContext
from myVision.events.audio import AudioProcessor
from myVision.events.cleanup import EventCleanup
from myVision.events.maintainer import EventProcessor
from myVision.frame_privacy import status as frame_privacy_status
from myVision.jobs.export import reap_stale_exports
from myVision.jobs.motion_search import stop_all_motion_search_jobs
from myVision.log import _stop_logging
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
from myVision.notification_channels.manager import NotificationChannelManager
from myVision.object_detection.base import ObjectDetectProcess
from myVision.object_detection.lifecycle import (
    STOP_TIMEOUT_SECONDS,
    ModelLifecycleManager,
    ModelRuntimeStatePersistence,
    model_fingerprint,
    scenes_to_start_stopped,
)
from myVision.object_detection.util import create_detection_input_shm
from myVision.output.output import OutputProcess
from myVision.ptz.autotrack import PtzAutoTracker
from myVision.ptz.onvif import OnvifController
from myVision.record.cleanup import RecordingCleanup
from myVision.record.export import migrate_exports
from myVision.record.record import RecordProcess
from myVision.review.review import ReviewProcess
from myVision.scale.bus import SqliteEventBus
from myVision.scale.config_policy import semantic_search_candidate_limit
from myVision.scale.semantic_scoring import (
    fusion_weights_from_config,
    semantic_search_model_version,
)
from myVision.stats.emitter import StatsEmitter
from myVision.stats.util import stats_init
from myVision.storage import StorageMaintainer
from myVision.timeline import TimelineProcessor
from myVision.track.flow_writer import FlowCountWriter
from myVision.track.object_processing import TrackedObjectProcessor
from myVision.util.builtin import empty_and_close_queue
from myVision.util.image import UntrackedSharedMemory
from myVision.util.ownership import chown_to_runtime, find_unwritable_database_path
from myVision.util.process import FrigateProcess
from myVision.util.runtime_deps import RuntimeDependencyError
from myVision.util.services import set_file_limit
from myVision.version import VERSION
from myVision.watchdog import FrigateWatchdog
from myVision.watchlist.client import WatchlistClient

logger = logging.getLogger(__name__)

# Long-lived streaming responses (MJPEG, clip downloads) never complete.
# Without a bound, uvicorn waits forever for those connections to close on
# shutdown, leaving the API listener closed but the process alive.
UVICORN_GRACEFUL_SHUTDOWN_SECONDS = 10


LEGACY_DB_FILENAME = "frigate.db"


def database_backup_path(db_path: str) -> str:
    """Return the pre-migration backup path for a database file.

    The backup is always written next to the database as backup.db, so a
    database with a different file name still gets a backup of its own instead
    of being copied onto itself.
    """
    return os.path.join(os.path.dirname(db_path), "backup.db")


def migrate_legacy_database_path(config: FrigateConfig) -> None:
    """Rename the legacy default database to the myVision default once."""
    if "path" in config.database.model_fields_set:
        return

    db_path = config.database.path
    legacy_path = os.path.join(os.path.dirname(db_path), LEGACY_DB_FILENAME)

    if not os.path.exists(legacy_path):
        return

    if os.path.exists(db_path):
        logger.warning(
            "Both %s and %s exist; keeping both and using %s. The legacy database file was not migrated",
            db_path,
            legacy_path,
            db_path,
        )
        return

    for suffix in ("", "-wal", "-shm"):
        source = f"{legacy_path}{suffix}"
        if os.path.exists(source):
            os.rename(source, f"{db_path}{suffix}")

    logger.info("Renamed legacy database %s to %s", legacy_path, db_path)


class FrigateApp:
    def __init__(
        self, config: FrigateConfig, manager: SyncManager, stop_event: MpEvent
    ) -> None:
        self.metrics_manager = manager
        self.audio_process: mp.Process | None = None
        self.stop_event = stop_event
        self.detection_queues: dict[str, Queue] = {
            model.scene: mp.Queue() for model in config.models
        }
        self.detectors: dict[str, ObjectDetectProcess] = {}
        self.detection_shms: list[mp.shared_memory.SharedMemory] = []
        self.log_queue: Queue = mp.Queue()
        self.camera_metrics: DictProxy = self.metrics_manager.dict()
        # scene -> paused, shared with the camera processes so a stopped model
        # does not leave each region waiting on a 5 second inference timeout
        self.model_paused: DictProxy = self.metrics_manager.dict(
            {model.scene: False for model in config.models}
        )
        self.model_lifecycle: ModelLifecycleManager | None = None

        self.embeddings_metrics = DataProcessorMetrics(self.metrics_manager)
        self.ptz_metrics: dict[str, PTZMetrics] = {}
        self.processes: dict[str, int] = {}
        self.embeddings: EmbeddingsContext | None = None
        self.config_holder = ConfigHolder(config)
        self.event_bus: SqliteEventBus | None = None

    @property
    def config(self) -> FrigateConfig:
        """The current config, not the one Frigate booted with.

        Read through the holder so the deferred watchdog factories below build
        a replacement process from the config as it is now. There is no setter
        on purpose: a plain attribute would let a caller pin this back to a
        single object and reintroduce the staleness.
        """
        return self.config_holder.config

    def ensure_dirs(self) -> None:
        dirs = [
            CONFIG_DIR,
            RECORD_DIR,
            THUMB_DIR,
            f"{CLIPS_DIR}/cache",
            CACHE_DIR,
            MODEL_CACHE_DIR,
            EXPORT_DIR,
        ]

        if self.config.chat.artifacts.enabled:
            dirs.append(CHAT_ARTIFACTS_DIR)

        if self.config.face_recognition.enabled:
            dirs.append(FACE_DIR)

        if self.config.semantic_search.enabled:
            dirs.append(TRIGGER_DIR)

        for d in dirs:
            if not os.path.exists(d) and not os.path.islink(d):
                logger.info(f"Creating directory: {d}")
                os.makedirs(d, exist_ok=True)
                chown_to_runtime(d)
            else:
                logger.debug(f"Skipping directory: {d}")

    def init_debug_replay_manager(self) -> None:
        self.replay_manager = DebugReplayManager()

    def init_camera_metrics(self) -> None:
        # create camera_metrics
        for camera_name in self.config.cameras.keys():
            self.camera_metrics[camera_name] = CameraMetrics(self.metrics_manager)
            self.ptz_metrics[camera_name] = PTZMetrics()

        # the frame privacy transform reports what it actually applied through
        # these metrics, so no separate status channel is needed
        frame_privacy_status.install_stats_channel(self.camera_metrics)

    def init_queues(self) -> None:
        # Queue for cameras to push tracked objects to
        # leaving room for 2 extra cameras to be added
        self.detected_frames_queue: Queue = mp.Queue(
            maxsize=(
                sum(
                    camera.enabled_in_config == True
                    for camera in self.config.cameras.values()
                )
                + 2
            )
            * 2
        )

        # Queue for timeline events
        self.timeline_queue: Queue = mp.Queue()

        # Queue for flow counting crossings from the camera state processor
        self.flow_count_queue: Queue = mp.Queue()

    def init_database(self) -> None:
        def vacuum_db(db: SqliteDatabase) -> None:
            logger.info("Running database vacuum")
            db.execute_sql("VACUUM;")

            try:
                with open(f"{CONFIG_DIR}/.vacuum", "w") as f:
                    f.write(str(datetime.datetime.now().timestamp()))
            except PermissionError:
                logger.error("Unable to write to /config to save DB state")

        def exit_if_unwritable(paths: tuple[str, ...]) -> None:
            unwritable = find_unwritable_database_path(paths)

            if unwritable is None:
                return

            logger.error(
                "Frigate is running as uid %s, gid %s and can't write to %s. Make "
                "sure it exists and is owned by that user, see "
                "https://docs.frigate.video/configuration/non_root#custom-database-location",
                os.getuid(),
                os.getgid(),
                unwritable,
            )
            sys.exit(1)

        db_path = self.config.database.path
        backup_path = database_backup_path(db_path)
        db_files = (db_path, f"{db_path}-wal", f"{db_path}-shm", backup_path)

        # the ownership sweep covers /config and /media/frigate only, so a
        # database kept elsewhere can still be owned by root after upgrading
        exit_if_unwritable(db_files[:3])

        migrate_legacy_database_path(self.config)

        # Migrate DB schema
        migrate_db = SqliteDatabase(db_path)

        # Run migrations
        del logging.getLogger("peewee_migrate").handlers[:]
        router = Router(migrate_db)

        if len(router.diff) > 0:
            logger.info("Making backup of DB before migrations...")
            exit_if_unwritable((backup_path,))
            shutil.copyfile(db_path, backup_path)

        router.run()

        # check if vacuum needs to be run
        if os.path.exists(f"{CONFIG_DIR}/.vacuum"):
            with open(f"{CONFIG_DIR}/.vacuum") as f:
                try:
                    timestamp = round(float(f.readline()))
                except Exception:
                    timestamp = 0

                if (
                    timestamp
                    < (
                        datetime.datetime.now() - datetime.timedelta(weeks=2)
                    ).timestamp()
                ):
                    vacuum_db(migrate_db)
        else:
            vacuum_db(migrate_db)

        migrate_db.close()

        # a root frigate service creates these as root; wal and shm recreated
        # later in the run are realigned by the per-boot /config sweep
        for db_file in db_files:
            if os.path.exists(db_file):
                chown_to_runtime(db_file)

    def cleanup_chat_artifacts(self) -> None:
        """Purge expired and orphaned chat artifact files after migrations."""
        if not self.config.chat.artifacts.enabled:
            return

        from myVision.chat_artifacts.lifecycle import cleanup_on_startup

        try:
            cleanup_on_startup()
        except Exception:
            logger.exception("Failed to clean up chat artifacts on startup")

    def cleanup_chat_attachments(self) -> None:
        """Purge expired pending and orphaned chat attachment files after migrations."""
        from myVision.chat_attachments.lifecycle import cleanup_on_startup

        try:
            cleanup_on_startup()
        except Exception:
            logger.exception("Failed to clean up chat attachments on startup")

    def start_chat_attachment_maintenance(self) -> None:
        """Start periodic cleanup for chat attachments when enabled."""
        from myVision.chat_attachments.lifecycle import ChatAttachmentMaintenance

        self.chat_attachment_maintenance = None
        attachments_config = self.config.chat.attachments
        if not attachments_config.cleanup_enabled:
            logger.info("Chat attachment maintenance disabled by config")
            return

        try:
            maintenance = ChatAttachmentMaintenance(
                attachments_config.cleanup_interval_minutes * 60,
                # The maintenance loop only calls is_set, wait, and set on the
                # event, which the multiprocessing event provides as well.
                stop_event=cast(threading.Event, self.stop_event),
            )
            maintenance.start()
            self.chat_attachment_maintenance = maintenance
        except Exception:
            logger.exception("Failed to start chat attachment maintenance")

    def init_go2rtc(self) -> None:
        for proc in psutil.process_iter(["pid", "name"]):
            if proc.info["name"] == "go2rtc":
                logger.info(f"go2rtc process pid: {proc.info['pid']}")
                self.processes["go2rtc"] = proc.info["pid"]

    def init_recording_manager(self) -> None:
        recording_process = RecordProcess(self.config, self.stop_event)
        self.recording_process = recording_process
        recording_process.start()
        self.processes["recording"] = recording_process.pid or 0
        logger.info(f"Recording process started: {recording_process.pid}")

    def init_review_segment_manager(self) -> None:
        review_segment_process = ReviewProcess(self.config, self.stop_event)
        self.review_segment_process = review_segment_process
        review_segment_process.start()
        self.processes["review_segment"] = review_segment_process.pid or 0
        logger.info(f"Review process started: {review_segment_process.pid}")

    def init_embeddings_manager(self) -> None:
        # always start the embeddings process
        embedding_process = EmbeddingProcess(
            self.config,
            self.embeddings_metrics,
            self.stop_event,
            camera_metrics=self.camera_metrics,
        )
        self.embedding_process = embedding_process
        embedding_process.start()
        self.processes["embeddings"] = embedding_process.pid or 0
        logger.info(f"Embedding process started: {embedding_process.pid}")

    def bind_database(self) -> None:
        """Bind db to the main process."""
        # NOTE: all db accessing processes need to be created before the db can be bound to the main process
        self.db = SqliteVecQueueDatabase(
            self.config.database.path,
            pragmas={
                "auto_vacuum": "FULL",  # Does not defragment database
                "cache_size": -512 * 1000,  # 512MB of cache,
                "synchronous": "NORMAL",  # Safe when using WAL https://www.sqlite.org/pragma.html#pragma_synchronous
            },
            timeout=max(
                60,
                10
                * len([c for c in self.config.cameras.values() if c.enabled_in_config]),
            ),
            load_vec_extension=True,
        )
        models = [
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
        self.db.bind(models)

    def check_db_data_migrations(self) -> None:
        # check if vacuum needs to be run
        if not os.path.exists(f"{CONFIG_DIR}/.exports"):
            try:
                with open(f"{CONFIG_DIR}/.exports", "w") as f:
                    f.write(str(datetime.datetime.now().timestamp()))
            except PermissionError:
                logger.error("Unable to write to /config to save export state")

            migrate_exports(self.config.ffmpeg, list(self.config.cameras.keys()))

    def install_notice_registry(self) -> None:
        self.notice_registry = NoticeRegistry()
        install_registry(self.notice_registry)

    def init_embeddings_client(self) -> None:
        # Create a client for other processes to use
        self.embeddings = EmbeddingsContext(
            self.db,
            candidate_limit=semantic_search_candidate_limit(self.config),
            semantic_model=semantic_search_model_version(self.config),
            fusion_weights=fusion_weights_from_config(self.config),
        )

    def init_inter_process_communicator(self) -> None:
        self.inter_process_communicator = InterProcessCommunicator()
        self.inter_config_updater = CameraConfigUpdatePublisher()
        self.event_metadata_updater = EventMetadataPublisher()
        self.inter_zmq_proxy = ZmqProxy()
        # connect the review reset publisher before any reset can be requested
        get_review_reset_publisher()
        self.detection_proxy = DetectorProxy()

    def init_onvif(self) -> None:
        self.onvif_controller = OnvifController(self.config, self.ptz_metrics)

    def init_dispatcher(self) -> None:
        comms: list[Communicator] = []

        if self.config.mqtt.enabled:
            comms.append(MqttClient(self.config))

        notification_cameras = [
            c
            for c in self.config.cameras.values()
            if c.enabled and c.notifications.enabled_in_config
        ]

        if notification_cameras:
            comms.append(WebPushClient(self.config, self.stop_event))

        comms.append(WatchlistClient(self.config, self.stop_event))
        self.event_bus = SqliteEventBus(self.config.database.path)
        comms.append(WebSocketClient(self.config, event_bus=self.event_bus))
        comms.append(self.inter_process_communicator)
        # the channel manager only reads the existing notification topics and
        # stays inert while no channel is configured
        comms.append(NotificationChannelManager(self.config, self.stop_event))

        self.dispatcher = Dispatcher(
            self.config,
            self.inter_config_updater,
            self.onvif_controller,
            self.ptz_metrics,
            comms,
            notice_registry=self.notice_registry,
        )
        self.dispatcher.start_communicators()

    def init_profile_manager(self) -> None:
        self.profile_manager = ProfileManager(
            self.config, self.inter_config_updater, self.dispatcher
        )
        self.dispatcher.profile_manager = self.profile_manager

    def ensure_detector_dependencies(self) -> None:
        """Install runtimes for the configured detector types.

        Runs before any detector process starts so one install serves them
        all and the user site is on sys.path before the forkserver copies it.
        A failure is logged and startup continues; the detector process then
        fails on its own with a clear import error.
        """
        detector_types = {
            spec.detector
            for model in self.config.models
            for spec in self.config.devices_for_model(model)
        }

        for detector_type in sorted(detector_types):
            try:
                api_types[detector_type].ensure_dependencies()
            except RuntimeDependencyError as err:
                logger.error("Unable to prepare the %s runtime: %s", detector_type, err)

    def start_detectors(self) -> None:
        persistence = ModelRuntimeStatePersistence()
        fingerprints = {
            model.scene: model_fingerprint(model) for model in self.config.models
        }
        stopped_scenes = scenes_to_start_stopped(
            self.config.models,
            fingerprints,
            persistence,
            self.config.model_auto_start,
        )

        model_cameras: dict[str, list[str]] = {
            model.scene: [] for model in self.config.models
        }

        for name in self.config.cameras.keys():
            model = self.config.model_for_camera(name)
            model_cameras[model.scene].append(name)

            shm_in = create_detection_input_shm(name, self.config.models)

            try:
                shm_out = UntrackedSharedMemory(
                    name=f"out-{name}", create=True, size=20 * 6 * 4
                )
            except FileExistsError:
                shm_out = UntrackedSharedMemory(name=f"out-{name}")

            self.detection_shms.append(shm_in)
            self.detection_shms.append(shm_out)

        # a device may be listed more than once to run additional inference
        # processes on it, so names are only unique once de-duplicated
        all_devices = [
            device
            for model in self.config.models
            for device in self.config.devices_for_model(model)
        ]
        names = iter(runner_names(all_devices))

        for model in self.config.models:
            start = model.scene not in stopped_scenes
            if not start:
                self.model_paused[model.scene] = True
                logger.info("Detection model %s remains stopped", model.scene)

            for device in self.config.devices_for_model(model):
                name = next(names)
                self.detectors[name] = ObjectDetectProcess(
                    name,
                    self.detection_queues[model.scene],
                    model_cameras[model.scene],
                    self.config,
                    build_detector_config(device, model),
                    self.stop_event,
                    start=start,
                )

        self.model_lifecycle = ModelLifecycleManager(
            self.config,
            self.detectors,
            self.detection_queues,
            self.model_paused,
            persistence,
            camera_metrics=self.camera_metrics,
        )

    def start_ptz_autotracker(self) -> None:
        self.ptz_autotracker_thread = PtzAutoTracker(
            self.config,
            self.onvif_controller,
            self.ptz_metrics,
            self.dispatcher,
            self.stop_event,
        )
        self.ptz_autotracker_thread.start()

    def start_detected_frames_processor(self) -> None:
        self.detected_frames_processor = TrackedObjectProcessor(
            self.config,
            self.dispatcher,
            self.detected_frames_queue,
            self.ptz_autotracker_thread,
            self.stop_event,
            self.flow_count_queue,
        )
        self.detected_frames_processor.start()

    def start_flow_count_writer(self) -> None:
        self.flow_count_writer = FlowCountWriter(
            self.flow_count_queue,
            self.stop_event,
            self.dispatcher,
        )
        self.flow_count_writer.start()

    def start_video_output_processor(self) -> None:
        output_processor = OutputProcess(
            self.config, self.stop_event, self.camera_metrics
        )
        self.output_processor = output_processor
        output_processor.start()
        logger.info(f"Output process started: {output_processor.pid}")

    def rebuild_local_video_directory_loops(self) -> None:
        """Rebuild managed folder playlists before camera processes start."""
        from myVision.api.local_video import rebuild_local_video_directory_cameras

        rebuilt = rebuild_local_video_directory_cameras(
            self.config.ffmpeg, self.config.cameras
        )

        if rebuilt:
            logger.info(
                "Rebuilt %s local video folder playlist(s)",
                len(rebuilt),
            )

    def start_camera_processor(self) -> None:
        self.camera_maintainer = CameraMaintainer(
            self.config,
            self.detection_queues,
            self.detected_frames_queue,
            self.camera_metrics,
            self.ptz_metrics,
            self.stop_event,
            self.metrics_manager,
            self.model_paused,
        )
        self.camera_maintainer.start()

    def start_audio_processor(self) -> None:
        self.audio_process = AudioProcessor(
            self.config, self.camera_metrics, self.embeddings_metrics, self.stop_event
        )
        self.audio_process.start()
        self.processes["audio_detector"] = self.audio_process.pid or 0

    def start_timeline_processor(self) -> None:
        self.timeline_processor = TimelineProcessor(
            self.config, self.timeline_queue, self.stop_event
        )
        self.timeline_processor.start()

    def start_event_processor(self) -> None:
        self.event_processor = EventProcessor(
            self.config,
            self.timeline_queue,
            self.stop_event,
        )
        self.event_processor.start()

    def start_event_cleanup(self) -> None:
        self.event_cleanup = EventCleanup(self.config, self.stop_event, self.db)
        self.event_cleanup.start()

    def start_record_cleanup(self) -> None:
        self.record_cleanup = RecordingCleanup(self.config, self.stop_event)
        self.record_cleanup.start()

    def start_storage_maintainer(self) -> None:
        self.storage_maintainer = StorageMaintainer(self.config, self.stop_event)
        self.storage_maintainer.start()

    def start_stats_emitter(self) -> None:
        self.stats_emitter = StatsEmitter(
            self.config,
            stats_init(
                self.config,
                self.camera_metrics,
                self.embeddings_metrics,
                self.detectors,
                self.processes,
                self.storage_maintainer,
            ),
            self.stop_event,
        )
        self.stats_emitter.start()

    def start_analytics_reporter(self) -> None:
        self.analytics_reporter = AnalyticsReporter(
            self.config_holder,
            self.stats_emitter,
            self.notice_registry,
            self.stop_event,
        )
        self.analytics_reporter.start()

    def start_watchdog(self) -> None:
        self.frigate_watchdog = FrigateWatchdog(self.detectors, self.stop_event)

        # (attribute on self, key in self.processes, factory)
        specs: list[tuple[str, str, Callable[[], FrigateProcess]]] = [
            (
                "embedding_process",
                "embeddings",
                lambda: EmbeddingProcess(
                    self.config,
                    self.embeddings_metrics,
                    self.stop_event,
                    camera_metrics=self.camera_metrics,
                ),
            ),
            (
                "recording_process",
                "recording",
                lambda: RecordProcess(self.config, self.stop_event),
            ),
            (
                "review_segment_process",
                "review_segment",
                lambda: ReviewProcess(self.config, self.stop_event),
            ),
            (
                "output_processor",
                "output",
                lambda: OutputProcess(
                    self.config, self.stop_event, self.camera_metrics
                ),
            ),
            (
                "audio_process",
                "audio_detector",
                lambda: AudioProcessor(
                    self.config,
                    self.camera_metrics,
                    self.embeddings_metrics,
                    self.stop_event,
                ),
            ),
        ]

        for attr, key, factory in specs:
            if getattr(self, attr, None) is None:
                continue

            def on_restart(
                proc: FrigateProcess, _attr: str = attr, _key: str = key
            ) -> None:
                setattr(self, _attr, proc)
                self.processes[_key] = proc.pid or 0

            self.frigate_watchdog.register(
                key, getattr(self, attr), factory, on_restart
            )

        self.frigate_watchdog.start()

    def init_auth(self) -> None:
        if self.config.auth.enabled:
            if (
                User.select().count() == 0
                or User.select()
                .where((User.username == "admin") & (User.password_hash == ""))
                .exists()
            ):
                password = secrets.token_hex(16)
                password_hash = hash_password(
                    password, iterations=self.config.auth.hash_iterations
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

                self.config.auth.admin_first_time_login = True

                logger.info("********************************************************")
                logger.info("********************************************************")
                logger.info("***    Auth is enabled, but no users exist.          ***")
                logger.info("***    Created a default user:                       ***")
                logger.info("***    User: admin                                   ***")
                logger.info(f"***    Password: {password}   ***")
                logger.info("********************************************************")
                logger.info("********************************************************")
            elif self.config.auth.reset_admin_password:
                password = secrets.token_hex(16)
                password_hash = hash_password(
                    password, iterations=self.config.auth.hash_iterations
                )
                User.replace(
                    username="admin",
                    role="admin",
                    password_hash=password_hash,
                    password_changed_at=datetime.datetime.now(),
                    notification_tokens=[],
                ).execute()

                logger.info("********************************************************")
                logger.info("********************************************************")
                logger.info("***    Reset admin password set in the config.       ***")
                logger.info(f"***    Password: {password}   ***")
                logger.info("********************************************************")
                logger.info("********************************************************")
        else:
            # Notification registrations store tokens on the admin row. Its
            # empty password hash marks it for a generated password if auth
            # is enabled later.
            if User.select().count() == 0:
                User.insert(
                    {
                        User.username: "admin",
                        User.role: "admin",
                        User.password_hash: "",
                        User.notification_tokens: [],
                    }
                ).execute()

    def start(self) -> None:
        logger.info(f"Starting Frigate ({VERSION})")

        # Ensure global state.
        self.ensure_dirs()
        self.ensure_detector_dependencies()

        # Set soft file limits.
        set_file_limit()

        # Start frigate services.
        self.init_debug_replay_manager()
        self.init_camera_metrics()
        self.init_queues()
        self.init_database()
        self.init_onvif()
        self.init_recording_manager()
        self.init_review_segment_manager()
        self.init_go2rtc()
        self.init_embeddings_manager()
        self.bind_database()
        self.check_db_data_migrations()
        self.cleanup_chat_artifacts()
        self.cleanup_chat_attachments()
        self.start_chat_attachment_maintenance()
        self.install_notice_registry()

        # Clean up any stale replay camera artifacts (filesystem + DB)
        cleanup_replay_cameras()

        # Reap any Export rows still marked in_progress from a previous
        # session (crash, kill, broken migration). Runs synchronously before
        # uvicorn binds so no API request can observe a stale row.
        reap_stale_exports()

        self.init_inter_process_communicator()
        self.start_detectors()
        self.init_dispatcher()
        self.init_profile_manager()

        # workers get a copy of the config and can miss the broadcast below, so
        # apply both layers here. must stay after init_profile_manager(), which
        # snapshots the base config that profile deactivation resets to
        self.profile_manager.restore_persisted_profile_to_config()
        self.dispatcher.reapply_runtime_state_to_config()

        self.init_embeddings_client()
        self.start_video_output_processor()
        self.start_ptz_autotracker()
        self.start_detected_frames_processor()
        self.start_flow_count_writer()
        self.rebuild_local_video_directory_loops()
        self.start_camera_processor()
        self.start_audio_processor()
        self.start_storage_maintainer()
        self.start_stats_emitter()
        self.start_analytics_reporter()
        self.start_timeline_processor()
        self.start_event_processor()
        self.start_event_cleanup()
        self.start_record_cleanup()
        self.start_watchdog()

        # publish for the recording/review/embeddings processes, which start
        # before the config can be corrected, and for the retained MQTT states
        self.profile_manager.restore_persisted_profile()
        self.dispatcher.restore_runtime_state()

        self.init_auth()

        try:
            api_app = create_fastapi_app(
                self.config,
                self.db,
                self.embeddings,
                self.detected_frames_processor,
                self.storage_maintainer,
                self.onvif_controller,
                self.stats_emitter,
                self.event_metadata_updater,
                self.inter_config_updater,
                self.replay_manager,
                self.dispatcher,
                self.profile_manager,
                config_holder=self.config_holder,
                notice_registry=self.notice_registry,
                model_lifecycle=self.model_lifecycle,
                event_bus=self.event_bus,
            )

            # The chat harness reaches the chat tools through this endpoint,
            # which never listens on the internal port.
            start_mcp_endpoint(api_app)

            uvicorn.run(
                api_app,
                host="127.0.0.1",
                port=5001,
                log_level="error",
                # outlive nginx's 60s upstream keepalive so nginx closes idle connections first
                timeout_keep_alive=75,
                timeout_graceful_shutdown=UVICORN_GRACEFUL_SHUTDOWN_SECONDS,
            )
        finally:
            self.stop()

    def stop(self) -> None:
        logger.info("Stopping...")

        # used by the docker healthcheck
        Path("/dev/shm/.frigate-is-stopping").touch()

        # Cancel any running motion search jobs before setting stop_event
        stop_all_motion_search_jobs()

        self.stop_event.set()

        # set an end_time on entries without an end_time before exiting
        Event.update(
            end_time=datetime.datetime.now().timestamp(), has_snapshot=False
        ).where(Event.end_time == None).execute()
        ReviewSegment.update(end_time=datetime.datetime.now().timestamp()).where(
            ReviewSegment.end_time == None
        ).execute()

        # stop the audio process
        if self.audio_process:
            self.audio_process.terminate()
            self.audio_process.join()

        # stop the onvif controller
        if self.onvif_controller:
            self.onvif_controller.close()

        # ensure the detectors are done, sharing one deadline so a slow
        # detector does not multiply the shutdown wait
        detectors = list(self.detectors.values())
        deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
        for detector in detectors:
            detector.local_stop_event.set()
        for detector in detectors:
            detector.stop(deadline)

        for detection_queue in self.detection_queues.values():
            empty_and_close_queue(detection_queue)

        logger.info("Detection queues closed")

        self.detected_frames_processor.join()
        empty_and_close_queue(self.detected_frames_queue)
        self.flow_count_writer.join()
        empty_and_close_queue(self.flow_count_queue)
        logger.info("Detected frames queue closed")

        self.timeline_processor.join()
        self.event_processor.join()
        empty_and_close_queue(self.timeline_queue)
        logger.info("Timeline queue closed")

        self.output_processor.terminate()
        self.output_processor.join()

        self.recording_process.terminate()
        self.recording_process.join()

        self.review_segment_process.terminate()
        self.review_segment_process.join()

        self.dispatcher.stop()
        if self.event_bus is not None:
            self.event_bus.close()
            self.event_bus = None
        self.ptz_autotracker_thread.join()

        self.event_cleanup.join()
        self.record_cleanup.join()
        self.stats_emitter.join()
        # a send in flight can hold the thread for the whole request timeout
        self.analytics_reporter.join(timeout=5)
        self.frigate_watchdog.join()
        self.camera_maintainer.join()
        maintenance = getattr(self, "chat_attachment_maintenance", None)
        if maintenance is not None:
            maintenance.stop(timeout=5)
        self.db.stop()

        # Save embeddings stats to disk
        if self.embeddings:
            self.embeddings.stop()

        # Stop Communicators
        self.inter_process_communicator.stop()
        self.inter_config_updater.stop()
        self.event_metadata_updater.stop()
        stop_review_reset_publisher()
        self.inter_zmq_proxy.stop()
        self.detection_proxy.stop()

        while len(self.detection_shms) > 0:
            shm = self.detection_shms.pop()
            shm.close()
            shm.unlink()

        _stop_logging()
        self.metrics_manager.shutdown()
