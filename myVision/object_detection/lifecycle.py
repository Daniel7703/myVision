"""Runtime start/stop control for configured detection models."""

import hashlib
import json
import logging
import os
import queue
import threading
import time
from datetime import UTC, datetime
from multiprocessing import Queue
from multiprocessing.managers import DictProxy
from typing import Any, Literal

from filelock import FileLock, Timeout

from myVision.config import FrigateConfig
from myVision.config.model_auto_start import ModelAutoStartEnum
from myVision.detectors.detector_config import ModelConfig
from myVision.object_detection.base import ObjectDetectProcess
from myVision.util.config import find_config_file

logger = logging.getLogger(__name__)

ModelRuntimeState = Literal["starting", "running", "stopping", "stopped", "error"]

TRANSITIONAL_STATES = ("starting", "stopping")
START_TIMEOUT_SECONDS = 120
STOP_TIMEOUT_SECONDS = 5


class ModelLifecycleError(Exception):
    """Base error for model lifecycle operations."""

    status_code = 500


class UnknownModelError(ModelLifecycleError):
    """Raised when a lifecycle request targets an unconfigured scene."""

    status_code = 404


class ModelStateConflictError(ModelLifecycleError):
    """Raised when a request conflicts with an in-flight transition."""

    status_code = 409


def model_fingerprint(model: ModelConfig) -> str:
    """Return a stable fingerprint of the model's runtime-relevant settings.

    The scene name is excluded so a model moved to another scene can still be
    matched. File contents are not hashed because that would read large model
    files on every startup.
    """
    payload = model.model_dump(mode="json", exclude={"scene"})
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def drain_queue(target: Queue) -> None:
    """Discard pending items without closing the queue.

    Camera processes hold the same queue and will keep writing to it, so it
    must not be closed here.
    """
    while True:
        try:
            target.get_nowait()
        except queue.Empty:
            return


class ModelRuntimeStatePersistence:
    """Persist intentional model stops across Frigate restarts."""

    def __init__(self, path: str | None = None) -> None:
        self._path = path or os.path.join(
            os.path.dirname(find_config_file()), ".model_runtime_state.json"
        )
        self._lock_path = f"{self._path}.lock"
        self._lock_timeout = 5

    @property
    def path(self) -> str:
        return self._path

    def _empty(self) -> dict[str, dict[str, Any]]:
        return {}

    def _load_unlocked(self) -> dict[str, dict[str, Any]]:
        try:
            with open(self._path) as state_file:
                payload = json.load(state_file)
        except FileNotFoundError:
            return self._empty()
        except (OSError, ValueError):
            logger.exception("Unable to read model runtime state, ignoring it")
            return self._empty()

        if not isinstance(payload, dict):
            logger.warning("Model runtime state is not an object, ignoring it")
            return self._empty()

        models = payload.get("models")
        if not isinstance(models, dict):
            return self._empty()

        return {
            scene: entry
            for scene, entry in models.items()
            if isinstance(scene, str) and isinstance(entry, dict)
        }

    def _write_unlocked(self, models: dict[str, dict[str, Any]]) -> None:
        directory = os.path.dirname(self._path)
        os.makedirs(directory, exist_ok=True)

        temp_path = f"{self._path}.tmp"
        with open(temp_path, "w") as state_file:
            json.dump({"models": models}, state_file, indent=2, sort_keys=True)
            state_file.flush()
            os.fsync(state_file.fileno())

        try:
            os.chmod(temp_path, 0o600)
        except PermissionError:
            logger.debug("Unable to restrict permissions on model runtime state")

        os.replace(temp_path, self._path)

    def load(self) -> dict[str, dict[str, Any]]:
        """Return the persisted entries, or an empty mapping if unreadable."""
        try:
            with FileLock(self._lock_path, timeout=self._lock_timeout):
                return self._load_unlocked()
        except Timeout:
            logger.error("Timed out reading model runtime state")
            return self._empty()

    def load_stopped(self, fingerprints: dict[str, str]) -> set[str]:
        """Return stopped scenes whose fingerprint still matches.

        Entries for scenes that no longer exist or whose configuration has
        changed are removed so they cannot apply to a later model.
        """
        try:
            with FileLock(self._lock_path, timeout=self._lock_timeout):
                models = self._load_unlocked()
                valid = {
                    scene: entry
                    for scene, entry in models.items()
                    if scene in fingerprints
                    and entry.get("state") == "stopped"
                    and entry.get("fingerprint") == fingerprints[scene]
                }

                if valid != models:
                    try:
                        self._write_unlocked(valid)
                    except OSError:
                        logger.exception(
                            "Unable to prune stale model runtime state entries"
                        )

                return set(valid)
        except Timeout:
            logger.error("Timed out reading model runtime state")
            return set()

    def save_stopped(self, scene: str, fingerprint: str) -> None:
        """Record that a scene was intentionally stopped."""
        with FileLock(self._lock_path, timeout=self._lock_timeout):
            models = self._load_unlocked()
            models[scene] = {
                "state": "stopped",
                "fingerprint": fingerprint,
                "updated_at": datetime.now(UTC).isoformat(),
            }
            self._write_unlocked(models)

    def clear(self, scene: str) -> None:
        """Forget a persisted stop for a scene."""
        with FileLock(self._lock_path, timeout=self._lock_timeout):
            models = self._load_unlocked()
            if models.pop(scene, None) is None:
                return
            self._write_unlocked(models)


def scenes_to_start_stopped(
    models: list[ModelConfig],
    fingerprints: dict[str, str],
    persistence: ModelRuntimeStatePersistence,
    auto_start: ModelAutoStartEnum,
) -> set[str]:
    """Return the scenes whose detectors must not start with Frigate.

    A model an administrator stopped stays stopped under every policy, and a
    policy that never auto-starts keeps every model stopped. A stop that comes
    from the policy is not persisted, so it can never be mistaken for an
    administrator's decision.

    Args:
        models: The configured detection models
        fingerprints: The fingerprint of every configured model, by scene
        persistence: The persisted runtime state
        auto_start: The configured auto-start policy

    Returns:
        The scenes that start stopped
    """
    stopped = persistence.load_stopped(fingerprints)

    if auto_start == ModelAutoStartEnum.never:
        return {model.scene for model in models}

    return stopped


class ModelLifecycleManager:
    """Coordinate start/stop transitions for every detector of a scene."""

    def __init__(
        self,
        config: FrigateConfig,
        detectors: dict[str, ObjectDetectProcess],
        detection_queues: dict[str, Queue],
        model_paused: DictProxy,
        persistence: ModelRuntimeStatePersistence | None = None,
        camera_metrics: DictProxy | None = None,
    ) -> None:
        self.config = config
        self.detection_queues = detection_queues
        self.model_paused = model_paused
        self.persistence = persistence or ModelRuntimeStatePersistence()
        self.camera_metrics = camera_metrics
        self._lock = threading.RLock()
        self._states: dict[str, ModelRuntimeState] = {}
        self._generations: dict[str, int] = {model.scene: 0 for model in config.models}
        self._models: dict[str, ModelConfig] = {
            model.scene: model for model in config.models
        }
        self._detectors: dict[str, list[ObjectDetectProcess]] = {
            model.scene: [] for model in config.models
        }

        for detector in detectors.values():
            model = detector.detector_config.model
            if model is None:
                continue
            self._detectors.setdefault(model.scene, []).append(detector)
            self._states[model.scene] = detector.state  # type: ignore[assignment]

        for scene in self._detectors:
            self._states.setdefault(scene, "running")

    @property
    def states(self) -> dict[str, ModelRuntimeState]:
        return dict(self._states)

    def get_state(self, scene: str) -> ModelRuntimeState:
        self._require_scene(scene)
        return self._states[scene]

    def is_paused(self, scene: str) -> bool:
        return bool(self.model_paused.get(scene, False))

    def affected_cameras(self, scene: str) -> list[str]:
        """Return cameras whose detection model resolves to this scene."""
        cameras = []
        for camera_name in self.config.cameras:
            if self.config.model_for_camera(camera_name).scene == scene:
                cameras.append(camera_name)

        return sorted(cameras)

    def _require_scene(self, scene: str) -> ModelConfig:
        model = self._models.get(scene)
        if model is None:
            raise UnknownModelError(f"Unknown detection model scene: {scene}")
        return model

    def _set_state(self, scene: str, state: ModelRuntimeState) -> None:
        previous = self._states.get(scene)
        self._states[scene] = state
        for detector in self._detectors.get(scene, []):
            detector.state = state
        if state != "running":
            self._clear_camera_governance(scene)
        if previous != state:
            logger.debug(
                "Detection model %s state changed from %s to %s",
                scene,
                previous,
                state,
            )

    def _clear_camera_governance(self, scene: str) -> None:
        """Forget the governance drop counts of the cameras bound to a scene.

        A model that is starting, stopping, stopped or failed keeps no
        governance values, so its cameras start counting from zero again once
        the model runs.
        """
        if self.camera_metrics is None:
            return

        for camera_name in self.affected_cameras(scene):
            metrics = self.camera_metrics.get(camera_name)
            dropped = getattr(metrics, "governance_dropped_frames", None)

            if dropped is not None:
                dropped.value = 0

    def _set_paused(self, scene: str, paused: bool) -> None:
        self.model_paused[scene] = paused

    def stop_model(self, scene: str) -> dict[str, Any]:
        """Stop every detector in a scene and persist the intentional stop."""
        cameras = self.affected_cameras(scene)
        with self._lock:
            self._require_scene(scene)
            current = self._states[scene]

            if current == "stopped":
                return self._result(scene, "stopped", cameras, persisted=True)

            if current in TRANSITIONAL_STATES:
                raise ModelStateConflictError(
                    f"Model {scene} is currently {current}, try again shortly"
                )

            logger.info("Stopping detection model %s", scene)
            self._set_state(scene, "stopping")
            self._set_paused(scene, True)

            detectors = self._detectors.get(scene, [])
            deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
            for detector in detectors:
                detector.local_stop_event.set()

            for detector in detectors:
                detector.stop(deadline)

            queue_for_scene = self.detection_queues.get(scene)
            if queue_for_scene is not None:
                drain_queue(queue_for_scene)

            self._set_state(scene, "stopped")
            persisted = True
            try:
                self.persistence.save_stopped(
                    scene, model_fingerprint(self._models[scene])
                )
            except (OSError, Timeout):
                logger.exception("Unable to persist stopped state for model %s", scene)
                persisted = False

            logger.info("Detection model %s stopped", scene)
            return self._result(scene, "stopped", cameras, persisted=persisted)

    def start_model(self, scene: str) -> dict[str, Any]:
        """Start every detector in a scene without blocking the request."""
        cameras = self.affected_cameras(scene)
        with self._lock:
            self._require_scene(scene)
            current = self._states[scene]

            if current == "running":
                return self._result(scene, "running", cameras)

            if current in TRANSITIONAL_STATES:
                raise ModelStateConflictError(
                    f"Model {scene} is currently {current}, try again shortly"
                )

            logger.info("Starting detection model %s", scene)
            self._generations[scene] += 1
            generation = self._generations[scene]
            self._set_state(scene, "starting")
            self._set_paused(scene, True)

            queue_for_scene = self.detection_queues.get(scene)
            if queue_for_scene is not None:
                drain_queue(queue_for_scene)

            try:
                self.persistence.clear(scene)
            except (OSError, Timeout):
                logger.exception("Unable to clear stopped state for model %s", scene)

            detectors = self._detectors.get(scene, [])
            try:
                for detector in detectors:
                    detector.start_or_restart()
            except Exception:
                logger.exception("Failed to spawn detection model %s", scene)
                for detector in detectors:
                    detector.stop()
                self._set_state(scene, "error")
                self._set_paused(scene, True)
                return self._result(scene, "error", cameras)

            monitor = threading.Thread(
                target=self._monitor_start,
                args=(scene, generation),
                name=f"model-start-{scene}",
                daemon=True,
            )
            monitor.start()

        return self._result(scene, "starting", cameras)

    def _monitor_start(self, scene: str, generation: int) -> None:
        deadline = time.monotonic() + START_TIMEOUT_SECONDS

        while time.monotonic() < deadline:
            with self._lock:
                if (
                    self._generations.get(scene) != generation
                    or self._states.get(scene) != "starting"
                ):
                    return

                detectors = self._detectors.get(scene, [])
                if any(
                    detector.detect_process is None
                    or not detector.detect_process.is_alive()
                    for detector in detectors
                ):
                    self._fail_start(scene, generation)
                    return

                if all(detector.ready_event.is_set() for detector in detectors):
                    self._set_state(scene, "running")
                    self._set_paused(scene, False)
                    logger.info("Detection model %s is running", scene)
                    return

            time.sleep(0.1)

        with self._lock:
            if (
                self._generations.get(scene) == generation
                and self._states.get(scene) == "starting"
            ):
                logger.error("Detection model %s did not become ready in time", scene)
                self._fail_start(scene, generation)

    def _fail_start(self, scene: str, generation: int) -> None:
        if (
            self._generations.get(scene) != generation
            or self._states.get(scene) != "starting"
        ):
            return

        detectors = self._detectors.get(scene, [])
        deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
        for detector in detectors:
            detector.local_stop_event.set()

        for detector in detectors:
            detector.stop(deadline)

        self._set_state(scene, "error")
        self._set_paused(scene, True)
        logger.error("Detection model %s failed to start", scene)

    def _result(
        self,
        scene: str,
        state: ModelRuntimeState,
        cameras: list[str],
        persisted: bool | None = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "success": True,
            "scene": scene,
            "state": state,
            "affected_cameras": cameras,
        }

        if persisted is not None:
            result["persisted"] = persisted

        return result
